import asyncio
import time
import httpx

from services import (
    is_expired_deadline,
    normalize_company_title,
    extract_compact_resume_summary,
)
from telegram_listener import is_career_relevant, is_promo_spam, is_duplicate_forward
from ats_poller import (
    is_non_tech_or_senior,
    is_region_locked_mismatch,
    fetch_workday_jobs,
    fetch_greenhouse_jobs,
)


def test_promo_spam_and_forward_hash_dedup():
    assert is_promo_spam("Join our Free Masterclass on Python Jobs! Use code SAVE50 for 50% discount, enroll now!") is True
    assert is_career_relevant("Join our Free Masterclass on Python Jobs! Use code SAVE50 for 50% discount, enroll now!") is False
    assert is_career_relevant("Google is hiring Software Engineer Intern 2027 batch, apply now!") is True

    msg = "Amazon is hiring SDE Interns for 2027 Batch! Apply before Dec 20."
    links = {"Apply": "https://amazon.jobs/en/jobs/12345"}
    t0 = time.time()
    assert is_duplicate_forward(msg, links, now_ts=t0) is False
    assert is_duplicate_forward(msg, links, now_ts=t0 + 60) is True
    assert is_duplicate_forward("Different text", {"Link": "https://amazon.jobs/en/jobs/12345"}, now_ts=t0 + 120) is True


def test_expired_deadline_and_fuzzy_normalization():
    assert is_expired_deadline("2020-01-01T00:00:00+00:00") is True
    assert is_expired_deadline("2099-12-31T23:59:59+00:00") is False
    assert is_expired_deadline(None) is False

    assert normalize_company_title("Amazon India Pvt. Ltd.") == normalize_company_title("Amazon")
    assert normalize_company_title("SDE Intern - 2027 Batch") == normalize_company_title("SDE Intern")


def test_compact_resume_summary():
    long_resume = ("Python React FastAPI ML Project " * 80).strip()
    summary = extract_compact_resume_summary({"user_id": "test", "raw_resume_text": long_resume})
    assert len(summary.split()) <= 150 and len(summary) <= 900


def test_ats_prefilters_and_workday_429_retry():
    assert is_non_tech_or_senior("Account Executive, Enterprise Sales") is True
    assert is_non_tech_or_senior("HR Recruiter") is True
    assert is_non_tech_or_senior("Senior Software Engineer") is True
    assert is_non_tech_or_senior("Software Engineer Intern") is False

    prof_india = {"form_preferences": {"locations": "Pune, Mumbai, Remote"}}
    assert is_region_locked_mismatch("San Francisco, CA (US Only)", prof_india) is True
    assert is_region_locked_mismatch("London, UK", prof_india) is True
    assert is_region_locked_mismatch("Pune, India", prof_india) is False
    assert is_region_locked_mismatch("Remote", prof_india) is False

    async def _run():
        gh_transport = httpx.MockTransport(lambda req: httpx.Response(200, json={
            "jobs": [
                {"title": "Account Executive", "absolute_url": "https://boards.greenhouse.io/x/1", "location": {"name": "Remote"}, "content": "Sales"},
                {"title": "Backend Intern", "absolute_url": "https://boards.greenhouse.io/x/2", "location": {"name": "San Francisco, CA"}, "content": "US"},
                {"title": "Software Engineer Intern", "absolute_url": "https://boards.greenhouse.io/x/3", "location": {"name": "Bengaluru, India"}, "content": "<p>Python</p>"},
            ]
        }))
        async with httpx.AsyncClient(transport=gh_transport, timeout=10.0) as client:
            gh_jobs = await fetch_greenhouse_jobs({"platform": "greenhouse", "slug": "x", "company": "X"}, client=client, profile=prof_india)
            assert len(gh_jobs) == 1 and gh_jobs[0]["title"] == "Software Engineer Intern"

        attempts = {"post": 0}

        def wd_handler(req: httpx.Request) -> httpx.Response:
            if req.method == "GET" and not req.url.path.endswith("/jobs"):
                return httpx.Response(200, text="ok")
            if req.method == "POST":
                attempts["post"] += 1
                if attempts["post"] == 1:
                    return httpx.Response(429)
                return httpx.Response(200, json={"jobPostings": []})
            return httpx.Response(404)

        wd_transport = httpx.MockTransport(wd_handler)
        parsed_wd = {"platform": "workday", "tenant": "t", "wd": "wd1", "site": "S", "host": "t.wd1.myworkdayjobs.com", "company": "T"}
        async with httpx.AsyncClient(transport=wd_transport, timeout=10.0) as client:
            res = await fetch_workday_jobs(parsed_wd, queries=["Software"], client=client, profile=prof_india)
            assert res == [] and attempts["post"] == 2

    asyncio.run(_run())
