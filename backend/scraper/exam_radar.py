import os
import sys
import json
import asyncio
import httpx
import pymupdf as fitz
from lxml import html
from duckduckgo_search import DDGS
from supabase import create_client
from dotenv import load_dotenv

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from services import (
    extract_and_evaluate_opportunities,
    is_fuzzy_duplicate,
    is_expired_deadline,
    sanitize_and_validate_apply_url,
    canonical_exam_family,
)
from notifier import async_notify_new_opportunity
from link_resolver import resolve_opportunity_url

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '.env'))

MAX_PDF_BYTES = 5 * 1024 * 1024  # 5 MB strict cap for Render 512MB RAM
MAX_PDF_PAGES = 6

# Mapping from user_profiles.target_exam_tracks -> (label, DDG site: query)
TRACK_QUERY_MAP = {
    "TCS NQT": [
        ("TCS NQT 2027", '"TCS NQT" 2027 registration notification site:tcs.com'),
        ("TCS CodeVita", '"TCS CodeVita" 2026 2027 registration site:tcs.com'),
    ],
    "GATE": [
        ("GATE 2027 Official", '"GATE 2027" schedule registration date site:ac.in'),
    ],
    "ISRO / DRDO / BARC": [
        ("ISRO ICRB 2027", '"ISRO" "ICRB" 2027 advertisement notification site:isro.gov.in'),
        ("DRDO RAC 2027", '"DRDO" "Scientist" 2027 notification site:rac.gov.in'),
        ("BARC OCES 2027", '"BARC OCES" 2027 registration date site:barc.gov.in'),
    ],
    "NIC / NIELIT": [
        ("NIC / NIELIT 2027", '"NIELIT" OR "NIC" scientist recruitment 2026 2027 site:nielit.gov.in'),
    ],
    "NIC / PSU": [
        ("NIC / NIELIT 2027", '"NIELIT" OR "NIC" scientist recruitment 2026 2027 site:nielit.gov.in'),
    ],
    "Infosys HackWithInfy": [
        ("Infosys HackWithInfy", '"HackWithInfy" registration 2026 2027 site:infosys.com'),
    ],
    "Off-Campus Hackathons": [
        ("Unstop AI/ML Hackathon", '"AI" OR "Machine Learning" hackathon 2026 2027 India site:unstop.com/hackathons'),
        ("Devpost AI Hackathon", '"AI" OR "Machine Learning" hackathon 2027 online site:devpost.com'),
        ("Smart India Hackathon", '"Smart India Hackathon" 2026 2027 registration site:sih.gov.in'),
    ],
}

DEFAULT_EXAM_QUERIES = [
    ("TCS NQT 2027", '"TCS NQT" 2027 registration notification site:tcs.com'),
    ("GATE 2027 Official", '"GATE 2027" schedule registration date site:ac.in'),
    ("ISRO ICRB 2027", '"ISRO" "ICRB" 2027 advertisement notification site:isro.gov.in'),
    ("DRDO RAC 2027", '"DRDO" "Scientist" 2027 notification site:rac.gov.in'),
    ("BARC OCES 2027", '"BARC OCES" 2027 registration date site:barc.gov.in'),
    ("NIC / NIELIT 2027", '"NIELIT" OR "NIC" scientist recruitment 2026 2027 site:nielit.gov.in'),
    ("Unstop AI/ML Hackathon", '"AI" OR "Machine Learning" hackathon 2026 2027 India site:unstop.com/hackathons'),
    ("Devpost AI Hackathon", '"AI" OR "Machine Learning" hackathon 2027 online site:devpost.com'),
]


def get_db():
    return create_client(os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_KEY"))


def select_exam_queries_for_profile(profile: dict) -> list[tuple[str, str]]:
    """
    Prioritizes and tailors Exam Radar queries based on the user's target_exam_tracks.
    Falls back to DEFAULT_EXAM_QUERIES if no tracks are configured.
    """
    tracks = profile.get("target_exam_tracks") or (profile.get("form_preferences") or {}).get("target_exam_tracks") or []
    if not tracks:
        return list(DEFAULT_EXAM_QUERIES)

    selected = []
    seen_queries = set()
    for track in tracks:
        for pair in TRACK_QUERY_MAP.get(track, []):
            if pair[1] not in seen_queries:
                seen_queries.add(pair[1])
                selected.append(pair)

    if not selected:
        return list(DEFAULT_EXAM_QUERIES)
    return selected


def _extract_pdf_bytes_safe(pdf_bytes: bytes, max_pages: int = MAX_PDF_PAGES) -> str:
    """Extracts text from up to max_pages of a PDF buffer and always closes the PyMuPDF document."""
    if not pdf_bytes or len(pdf_bytes) > MAX_PDF_BYTES:
        return ""
    doc = None
    try:
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        pages_to_read = min(len(doc), max_pages)
        chunks = []
        for i in range(pages_to_read):
            chunks.append(doc[i].get_text())
        return " ".join(" ".join(chunks).split())[:15000]
    except Exception:
        return ""
    finally:
        if doc is not None:
            try:
                doc.close()
            except Exception:
                pass


def _fetch_pdf_text_safe(
    url: str,
    timeout: float = 10.0,
    max_bytes: int = MAX_PDF_BYTES,
    max_pages: int = MAX_PDF_PAGES,
    client: httpx.Client | None = None,
) -> str:
    """
    RAM-safe PDF circular fetcher: enforces 10s timeout, checks Content-Length & streamed byte count,
    aborts if > 5 MB, and extracts up to 6 pages via PyMuPDF.
    """
    owns_client = client is None
    if owns_client:
        client = httpx.Client(follow_redirects=True, timeout=timeout, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with client.stream("GET", url) as resp:
            if resp.status_code != 200:
                return ""
            cl_header = resp.headers.get("content-length")
            if cl_header and cl_header.isdigit() and int(cl_header) > max_bytes:
                print(f"[Exam Radar] Skipping oversized PDF ({cl_header} bytes > {max_bytes}): {url}")
                return ""

            buf = bytearray()
            for chunk in resp.iter_bytes(chunk_size=65536):
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    print(f"[Exam Radar] Aborting PDF stream (> {max_bytes} bytes): {url}")
                    return ""
            return _extract_pdf_bytes_safe(bytes(buf), max_pages=max_pages)
    except Exception as e:
        print(f"[Exam Radar] PDF fetch failed for {url}: {e}")
        return ""
    finally:
        if owns_client:
            client.close()


def _is_pdf_url(url: str, content_type: str = "") -> bool:
    return url.lower().split("?")[0].endswith(".pdf") or "application/pdf" in content_type.lower()


def _fetch_page_lightweight(url: str, timeout: float = 10.0) -> tuple[str, dict]:
    """Lightweight httpx + lxml + RAM-safe PDF fetcher (zero Playwright RAM overhead)."""
    headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
    try:
        if _is_pdf_url(url):
            pdf_text = _fetch_pdf_text_safe(url, timeout=timeout)
            return pdf_text, { "Official PDF": url } if pdf_text else {}

        with httpx.Client(follow_redirects=True, timeout=timeout, headers=headers) as client:
            resp = client.get(url)
            if resp.status_code != 200:
                return "", {}
            ctype = resp.headers.get('content-type', '')
            if _is_pdf_url(str(resp.url), ctype):
                pdf_text = _extract_pdf_bytes_safe(resp.content[:MAX_PDF_BYTES + 1]) if len(resp.content) <= MAX_PDF_BYTES else ""
                return pdf_text, {"Official PDF": str(resp.url)} if pdf_text else {}

            tree = html.fromstring(resp.text[:200000])
            for bad in tree.xpath('//script|//style|//nav|//footer'):
                bad.drop_tree()
            text = " ".join(tree.text_content().split())
            links = {}
            pdf_links = []
            for a_el in tree.xpath('//a[@href]'):
                href = a_el.get('href', '').strip()
                label = " ".join((a_el.text_content() or '').split())
                if href.startswith(('http://', 'https://')) and len(label) > 2:
                    links[label[:60]] = href
                    if _is_pdf_url(href) and any(k in label.lower() for k in ('notification', 'advt', 'advertisement', 'brochure', 'apply', 'detail', 'circular')):
                        pdf_links.append(href)

            # Parse first official PDF circular linked on the bulletin page
            if pdf_links:
                pdf_text = _fetch_pdf_text_safe(pdf_links[0], timeout=timeout, client=client)
                if pdf_text:
                    text = f"{text[:6000]}\n\n[Official PDF Circular Extract]:\n{pdf_text[:9000]}"

            return text[:15000], links
    except Exception:
        return "", {}


async def run_exam_radar():
    """
    Lightweight Official Exam & PSU Radar using profile-driven DuckDuckGo site: queries,
    httpx + lxml, and RAM-safe PyMuPDF PDF circular parsing.
    """
    print("[Exam Radar] Starting profile-driven official exam & PSU bulletin scan...")
    db = get_db()

    users_res = db.table('users').select('id').execute()
    users = users_res.data or []
    if not users:
        print("[Exam Radar] No users found.")
        return

    # Cache DDG search results per query string so shared tracks don't hit DDG redundantly
    query_cache: dict[str, list[tuple[str, str, str]]] = {}

    for user in users:
        user_id = user['id']
        prof_res = db.table('user_profiles').select('*').eq('user_id', user_id).execute()
        if not prof_res.data:
            continue
        profile = prof_res.data[0]
        if not profile.get('ai_filter_directive'):
            continue

        sched_res = db.table('user_schedules').select('*').eq('user_id', user_id).execute()
        schedule = sched_res.data or []
        user_queries = select_exam_queries_for_profile(profile)

        discovered_pages = []
        for label, query in user_queries:
            if query not in query_cache:
                try:
                    results = await asyncio.to_thread(lambda q=query: list(DDGS().text(q, max_results=2)))
                    query_cache[query] = [
                        (r.get('title', label), r.get('href', ''), r.get('body', ''))
                        for r in results if r.get('href')
                    ]
                except Exception as e:
                    print(f"[Exam Radar] Search failed for '{label}': {e}")
                    query_cache[query] = []
                    await asyncio.sleep(1)
            for hit_title, href, snippet in query_cache[query]:
                discovered_pages.append((label, hit_title, href, snippet))

        for label, hit_title, url, snippet in discovered_pages:
            try:
                is_hack = "hackathon" in label.lower()
                url_cat = "Hackathon" if is_hack else "Exam"
                safe_source_url = sanitize_and_validate_apply_url(url, category=url_cat)
                if not safe_source_url:
                    print(f"[Exam Radar] Skipping non-official or invalid URL: {url}")
                    continue
                if "2024" in hit_title or "2023" in hit_title:
                    continue

                page_text, link_dict = await asyncio.to_thread(_fetch_page_lightweight, safe_source_url)
                raw_text = f"Official Exam Notice ({label}): {hit_title}\nSnippet: {snippet}\n\n{page_text}"
                if len(raw_text.strip()) < 60:
                    continue
                link_dict[hit_title[:60]] = safe_source_url

                evaluated = await asyncio.to_thread(
                    extract_and_evaluate_opportunities,
                    raw_text,
                    json.dumps(link_dict),
                    profile,
                    schedule,
                    safe_source_url,
                    f"Exam Radar: {label}"
                )

                # Pre-load user's existing Exam families for strict canonical dedup
                existing_exams = (
                    db.table('opportunities')
                    .select('title')
                    .eq('user_id', user_id)
                    .eq('category', 'Exam')
                    .execute()
                ).data or []
                existing_families = {
                    fam for row in existing_exams
                    if (fam := canonical_exam_family(row.get('title') or ''))
                }

                for eval_job in evaluated:
                    if is_expired_deadline(eval_job.application_deadline):
                        continue
                    if "2024" in (eval_job.title or "") or "2023" in (eval_job.title or ""):
                        continue
                    raw_apply = eval_job.apply_url or safe_source_url
                    resolved_apply, is_official = await asyncio.to_thread(resolve_opportunity_url, raw_apply)
                    clean_apply = sanitize_and_validate_apply_url(resolved_apply, category=url_cat)
                    if not clean_apply:
                        continue
                    resolved_apply = clean_apply

                    fam = canonical_exam_family(eval_job.title or "")
                    if fam and fam in existing_families:
                        continue
                    if is_fuzzy_duplicate(db, user_id, eval_job.title, eval_job.company, resolved_apply):
                        continue
                    if fam:
                        existing_families.add(fam)

                    tags = list(eval_job.tags or [])
                    if "Official Exam Radar" not in tags:
                        tags.append("Official Exam Radar")

                    record = {
                        'user_id': user_id,
                        'title': eval_job.title,
                        'company': eval_job.company,
                        'description': eval_job.description,
                        'source_url': url,
                        'apply_url': resolved_apply,
                        'match_score': eval_job.match_score,
                        'schedule_conflict': eval_job.schedule_conflict,
                        'schedule_conflict_reason': eval_job.schedule_conflict_reason,
                        'legitimacy_score': eval_job.legitimacy_score,
                        'fraud_risk_score': eval_job.fraud_risk_score,
                        'credibility_flags': eval_job.credibility_flags,
                        'pros': eval_job.pros,
                        'cons': eval_job.cons,
                        'raw_text': raw_text[:4000],
                        'source_name': f"Exam Radar: {label}",
                        'source_tier': 'TIER_1_TRUSTED',
                        'category': eval_job.category,
                        'tags': tags,
                        'status': 'INBOX',
                        'eligible_batches': eval_job.eligible_batches,
                        'stipend_or_ctc': eval_job.stipend_or_ctc,
                        'application_deadline': eval_job.application_deadline,
                        'exam_date': eval_job.exam_date,
                        'is_official_source': bool(eval_job.is_official_source or is_official),
                        'telegram_notified': False,
                    }

                    ins = db.table('opportunities').insert(record).execute()
                    if ins.data:
                        record['id'] = ins.data[0]['id']
                        await async_notify_new_opportunity(db, record, profile)

            except Exception as e:
                print(f"[Exam Radar] Error processing {url}: {e}")

    print("[Exam Radar] Scan complete.")


if __name__ == "__main__":
    asyncio.run(run_exam_radar())
