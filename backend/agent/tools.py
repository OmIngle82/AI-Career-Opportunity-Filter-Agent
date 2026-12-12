from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlparse

from scraper.ats_poller import parse_ats_url


def _format_opp_summary(row: dict) -> dict:
    return {
        "id": row.get("id"),
        "title": row.get("title") or "Untitled Role",
        "company": row.get("company") or "Unknown Company",
        "match_score": int(row.get("match_score") or 0),
        "status": row.get("status") or "INBOX",
        "pipeline_stage": row.get("pipeline_stage"),
        "application_deadline": row.get("application_deadline"),
        "stipend_or_ctc": row.get("stipend_or_ctc"),
        "is_official_source": bool(row.get("is_official_source")),
        "apply_url": row.get("apply_url") or row.get("source_url"),
        "tags": (row.get("tags") or [])[:4],
    }


def _deadline_sort_key(row: dict) -> tuple:
    raw = row.get("application_deadline")
    if not raw:
        return (1, "9999-12-31")
    return (0, str(raw)[:10])


def recommend_apply_first(db, user_id: str) -> dict:
    """Ranks top 5 INBOX/SAVED opportunities by match_score, upcoming deadline, and official portal."""
    rows = (
        db.table("opportunities")
        .select("*")
        .eq("user_id", user_id)
        .in_("status", ["INBOX", "SAVED"])
        .limit(100)
        .execute()
    ).data or []

    ranked = sorted(
        rows,
        key=lambda r: (
            -(int(r.get("match_score") or 0)),
            _deadline_sort_key(r),
            -(1 if r.get("is_official_source") else 0),
        ),
    )[:5]

    summaries = [_format_opp_summary(r) for r in ranked]
    ui_commands = []
    if summaries and summaries[0].get("id"):
        top = summaries[0]
        ui_commands.append({
            "type": "highlight_opportunity",
            "id": top["id"],
            "tab": top.get("status") or "INBOX",
        })
    return {
        "opportunities": summaries,
        "ui_commands": ui_commands,
        "action_badge": f"Ranked top {len(summaries)} to apply first",
    }


def get_top_opportunities(
    db,
    user_id: str,
    status: Optional[str] = None,
    keyword: Optional[str] = None,
    limit: int = 8,
) -> dict:
    """Pre-filters user opportunities in SQL/memory and caps at 8 rows."""
    safe_limit = max(1, min(int(limit or 8), 8))
    q = db.table("opportunities").select("*").eq("user_id", user_id)
    if status and status.upper() in {"INBOX", "SAVED", "APPLIED", "DISMISSED"}:
        q = q.eq("status", status.upper())
    rows = (q.limit(100).execute()).data or []

    kw = (keyword or "").strip().lower()
    if kw:
        rows = [
            r for r in rows
            if kw in (r.get("title") or "").lower()
            or kw in (r.get("company") or "").lower()
            or kw in " ".join(str(t).lower() for t in (r.get("tags") or []))
            or kw in (r.get("description") or "").lower()
        ]

    rows.sort(key=lambda r: int(r.get("match_score") or 0), reverse=True)
    summaries = [_format_opp_summary(r) for r in rows[:safe_limit]]
    ui_commands = []
    if status and status.upper() in {"INBOX", "SAVED", "APPLIED", "DISMISSED"}:
        ui_commands.append({"type": "switch_tab", "tab": status.upper()})
    return {
        "opportunities": summaries,
        "ui_commands": ui_commands,
        "action_badge": f"Found {len(summaries)} matching opportunities",
    }


def get_inbox_stats(db, user_id: str) -> dict:
    rows = db.table("opportunities").select("status, pipeline_stage, match_score").eq("user_id", user_id).execute().data or []
    counts = {"INBOX": 0, "SAVED": 0, "APPLIED": 0, "DISMISSED": 0}
    high_match_inbox = 0
    for r in rows:
        st = (r.get("status") or "INBOX").upper()
        counts[st] = counts.get(st, 0) + 1
        if st == "INBOX" and int(r.get("match_score") or 0) >= 60:
            high_match_inbox += 1
    return {
        "counts": counts,
        "high_match_inbox": high_match_inbox,
        "total": len(rows),
        "action_badge": "Loaded inbox stats",
    }


def add_source(db, user_id: str, url: str, name: Optional[str] = None) -> dict:
    """Adds a Telegram, Direct ATS, or Web source with auto-detection for current_user_id."""
    clean_url = (url or "").strip()
    if not clean_url:
        raise ValueError("Source URL is required.")

    lower = clean_url.lower()
    if "t.me/" in lower or lower.startswith("@"):
        source_type = "TELEGRAM"
        source_tier = "TIER_1_TRUSTED"
        ident = clean_url.lstrip("@")
        if "t.me/" not in lower:
            clean_url = f"https://t.me/{ident}"
        default_name = clean_url.rstrip("/").split("/")[-1]
    elif parse_ats_url(clean_url):
        parsed = parse_ats_url(clean_url)
        source_type = "ATS"
        source_tier = "TIER_1_TRUSTED"
        default_name = parsed.get("company") or "ATS Board"
    else:
        if not clean_url.startswith(("http://", "https://")):
            clean_url = f"https://{clean_url}"
        source_type = "WEB"
        source_tier = "TIER_2_GENERIC"
        default_name = urlparse(clean_url).netloc.replace("www.", "") or "Career Site"

    final_name = (name or default_name).strip()[:80]

    existing = (
        db.table("sources")
        .select("*")
        .eq("user_id", user_id)
        .eq("url_or_identifier", clean_url)
        .execute()
    ).data or []
    if existing:
        return {
            "source": existing[0],
            "already_exists": True,
            "action_badge": f"Already tracking {final_name}",
            "ui_commands": [],
        }

    ins = db.table("sources").insert({
        "user_id": user_id,
        "name": final_name,
        "url_or_identifier": clean_url,
        "source_type": source_type,
        "source_tier": source_tier,
    }).execute()
    created = ins.data[0] if ins.data else {"name": final_name, "url_or_identifier": clean_url, "source_type": source_type}
    return {
        "source": created,
        "already_exists": False,
        "action_badge": f"Added {source_type}: {final_name}",
        "ui_commands": [{"type": "refresh_feed"}],
    }


def list_sources(db, user_id: str) -> dict:
    """Returns active and paused sources with health status."""
    rows = db.table("sources").select("*").eq("user_id", user_id).execute().data or []
    sources = [
        {
            "id": r.get("id"),
            "name": r.get("name"),
            "url": r.get("url_or_identifier"),
            "type": r.get("source_type"),
            "is_paused": bool(r.get("is_paused")),
            "consecutive_failures": int(r.get("consecutive_failures") or 0),
        }
        for r in rows
    ]
    return {
        "sources": sources,
        "action_badge": f"Listed {len(sources)} sources",
        "ui_commands": [],
    }


def update_muted_keywords(
    db,
    user_id: str,
    add: Optional[list[str]] = None,
    remove: Optional[list[str]] = None,
) -> dict:
    """Adds/removes muted dealbreaker keywords on user_profiles for current_user_id."""
    res = db.table("user_profiles").select("muted_keywords").eq("user_id", user_id).execute()
    current = list((res.data[0].get("muted_keywords") if res.data else None) or [])
    current_lower = [str(k).strip().lower() for k in current if k and str(k).strip()]

    added = []
    removed = []
    for k in (add or []):
        ck = str(k or "").strip().lower()
        if ck and ck not in current_lower:
            current_lower.append(ck)
            added.append(ck)
    for k in (remove or []):
        ck = str(k or "").strip().lower()
        if ck in current_lower:
            current_lower = [x for x in current_lower if x != ck]
            removed.append(ck)

    payload = {"muted_keywords": current_lower, "updated_at": datetime.now(timezone.utc).isoformat()}
    if res.data:
        db.table("user_profiles").update(payload).eq("user_id", user_id).execute()
    else:
        payload["user_id"] = user_id
        db.table("user_profiles").insert(payload).execute()

    parts = []
    if added:
        parts.append(f"Muted {', '.join(repr(x) for x in added)}")
    if removed:
        parts.append(f"Unmuted {', '.join(repr(x) for x in removed)}")
    badge = " · ".join(parts) if parts else "Updated muted keywords"
    return {
        "muted_keywords": current_lower,
        "added": added,
        "removed": removed,
        "action_badge": badge,
        "ui_commands": [],
    }


ALLOWED_TOOLS = {
    "recommend_apply_first": recommend_apply_first,
    "get_top_opportunities": get_top_opportunities,
    "add_source": add_source,
    "update_muted_keywords": update_muted_keywords,
    "list_sources": list_sources,
    "update_preferences": None,
    "set_quiet_hours": None,
    "update_opportunity_status": None,
    "update_opportunity_crm": None,
    "draft_outreach": None,
    "generate_prep_and_bullets": None,
    "run_custom_search": None,
    "create_search_schedule": None,
    "list_search_schedules": None,
    "toggle_search_schedule": None,
}

DESTRUCTIVE_TOOL_NAMES = {
    "set_source_type_paused",
    "remove_source",
    "cleanup_inbox",
    "delete_search_schedule",
}

_MAX_ACTIVE_SCHEDULES_PER_USER = 5
_MAX_CUSTOM_SEARCH_URLS = 8


def update_preferences(
    db,
    user_id: str,
    graduation_batch: Optional[str] = None,
    degree_branch: Optional[str] = None,
    experience_level: Optional[str] = None,
    target_exam_tracks: Optional[list[str]] = None,
    min_alert_score: Optional[int] = None,
) -> dict:
    """Updates user preference fields strictly scoped to current_user_id."""
    res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
    existing = res.data[0] if res.data else {}
    updates: dict = {"updated_at": datetime.now(timezone.utc).isoformat()}
    changed: list[str] = []

    if graduation_batch is not None and str(graduation_batch).strip():
        updates["graduation_batch"] = str(graduation_batch).strip()[:40]
        changed.append(f"batch={updates['graduation_batch']}")
    if degree_branch is not None and str(degree_branch).strip():
        updates["degree_branch"] = str(degree_branch).strip()[:80]
        changed.append(f"branch={updates['degree_branch']}")
    if experience_level is not None and str(experience_level).strip():
        updates["experience_level"] = str(experience_level).strip()[:40]
        changed.append(f"exp={updates['experience_level']}")
    if target_exam_tracks is not None and isinstance(target_exam_tracks, list):
        clean_tracks = [str(t).strip()[:50] for t in target_exam_tracks if str(t).strip()][:8]
        updates["target_exam_tracks"] = clean_tracks
        changed.append(f"exams={len(clean_tracks)}")
    if min_alert_score is not None:
        score = max(0, min(100, int(min_alert_score)))
        updates["min_alert_score"] = score
        changed.append(f"min_score={score}")

    if not changed:
        return {
            "profile": existing,
            "action_badge": "No preference changes specified",
            "ui_commands": [],
        }

    if existing:
        db.table("user_profiles").update(updates).eq("user_id", user_id).execute()
    else:
        updates["user_id"] = user_id
        db.table("user_profiles").insert(updates).execute()

    return {
        "updated_fields": updates,
        "action_badge": f"Updated preferences ({', '.join(changed)})",
        "ui_commands": [],
    }


def _normalize_hhmm(raw: Optional[str], default: str) -> str:
    if not raw:
        return default
    s = str(raw).strip().lower()
    if ":" in s:
        parts = s.split(":", 1)
        try:
            h, m = int(parts[0]), int(parts[1][:2])
            if 0 <= h <= 23 and 0 <= m <= 59:
                return f"{h:02d}:{m:02d}"
        except ValueError:
            pass
    return default


def set_quiet_hours(
    db,
    user_id: str,
    enabled: bool = True,
    start: str = "23:00",
    end: str = "07:00",
) -> dict:
    """Configures IST quiet hours for Telegram alerts on user_profiles."""
    clean_start = _normalize_hhmm(start, "23:00")
    clean_end = _normalize_hhmm(end, "07:00")
    is_enabled = bool(enabled)

    payload = {
        "quiet_hours_enabled": is_enabled,
        "quiet_hours_start": clean_start,
        "quiet_hours_end": clean_end,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    res = db.table("user_profiles").select("user_id").eq("user_id", user_id).execute()
    if res.data:
        db.table("user_profiles").update(payload).eq("user_id", user_id).execute()
    else:
        payload["user_id"] = user_id
        db.table("user_profiles").insert(payload).execute()

    badge = f"Quiet hours {clean_start}–{clean_end} IST" if is_enabled else "Disabled quiet hours"
    return {
        "quiet_hours_enabled": is_enabled,
        "quiet_hours_start": clean_start,
        "quiet_hours_end": clean_end,
        "action_badge": badge,
        "ui_commands": [],
    }


def update_opportunity_status(db, user_id: str, opp_id: str, status: str) -> dict:
    """Updates an opportunity status (SAVED, APPLIED, DISMISSED) strictly for current_user_id."""
    st = str(status or "").strip().upper()
    if st not in {"SAVED", "APPLIED", "DISMISSED", "INBOX"}:
        raise ValueError(f"Invalid status '{status}'.")
    if not opp_id:
        raise ValueError("opp_id is required.")

    existing_res = (
        db.table("opportunities")
        .select("*")
        .eq("id", opp_id)
        .eq("user_id", user_id)
        .execute()
    )
    if not existing_res.data:
        raise ValueError("Opportunity not found.")
    existing = existing_res.data[0]

    updates: dict = {"status": st}
    if st == "APPLIED":
        if not existing.get("applied_at"):
            updates["applied_at"] = datetime.now(timezone.utc).isoformat()
        if not existing.get("pipeline_stage"):
            updates["pipeline_stage"] = "APPLIED"

    db.table("opportunities").update(updates).eq("id", opp_id).eq("user_id", user_id).execute()
    company = existing.get("company") or "role"
    return {
        "opportunity_id": opp_id,
        "status": st,
        "action_badge": f"Marked {company} as {st}",
        "ui_commands": [
            {"type": "refresh_feed"},
            {"type": "switch_tab", "tab": st} if st in {"SAVED", "APPLIED", "INBOX"} else {"type": "refresh_feed"},
        ],
    }


def update_opportunity_crm(
    db,
    user_id: str,
    opp_id: str,
    pipeline_stage: Optional[str] = None,
    next_event_date: Optional[str] = None,
    user_notes: Optional[str] = None,
) -> dict:
    """Updates CRM stage, OA/Interview date, and notes for current_user_id."""
    if not opp_id:
        raise ValueError("opp_id is required.")
    existing_res = (
        db.table("opportunities")
        .select("*")
        .eq("id", opp_id)
        .eq("user_id", user_id)
        .execute()
    )
    if not existing_res.data:
        raise ValueError("Opportunity not found.")
    existing = existing_res.data[0]

    updates: dict = {}
    if pipeline_stage:
        stage = str(pipeline_stage).strip().upper()
        if stage in {"APPLIED", "OA", "INTERVIEW", "OFFER", "REJECTED"}:
            updates["pipeline_stage"] = stage
    if next_event_date is not None:
        updates["next_event_date"] = next_event_date
        if next_event_date:
            try:
                parsed_dt = datetime.fromisoformat(str(next_event_date).replace("Z", "+00:00"))
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                if parsed_dt > datetime.now(timezone.utc):
                    updates["event_reminded"] = False
            except Exception:
                pass
    if user_notes is not None:
        updates["user_notes"] = str(user_notes)[:1000]

    if not updates:
        return {"opportunity_id": opp_id, "action_badge": "No CRM changes specified", "ui_commands": []}

    db.table("opportunities").update(updates).eq("id", opp_id).eq("user_id", user_id).execute()
    company = existing.get("company") or "role"
    stage_label = updates.get("pipeline_stage") or existing.get("pipeline_stage") or "APPLIED"
    return {
        "opportunity_id": opp_id,
        "updates": updates,
        "action_badge": f"Updated CRM for {company} ({stage_label})",
        "ui_commands": [{"type": "refresh_feed"}],
    }


def draft_outreach(db, user_id: str, opp_id: str, tone: str = "linkedin_dm") -> dict:
    """Reuses services.generate_cold_outreach and caches draft on the opportunity."""
    import services
    valid_tone = tone if tone in {"linkedin_dm", "referral_request", "cold_email"} else "linkedin_dm"
    opp_res = db.table("opportunities").select("*").eq("id", opp_id).eq("user_id", user_id).execute()
    if not opp_res.data:
        raise ValueError("Opportunity not found.")
    opp = opp_res.data[0]
    prof_res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}

    draft = services.generate_cold_outreach(opp, profile, tone=valid_tone)
    db.table("opportunities").update({"cold_outreach_draft": draft}).eq("id", opp_id).eq("user_id", user_id).execute()
    return {
        "opportunity_id": opp_id,
        "tone": valid_tone,
        "draft": draft,
        "action_badge": f"Drafted {valid_tone.replace('_', ' ')} for {opp.get('company') or 'role'}",
        "ui_commands": [{"type": "highlight_opportunity", "id": opp_id, "tab": opp.get("status") or "INBOX"}],
    }


def generate_prep_and_bullets(db, user_id: str, opp_id: str) -> dict:
    """Reuses cached prep_analysis or generates prep breakdown + 2 tailored resume bullets."""
    import services
    opp_res = db.table("opportunities").select("*").eq("id", opp_id).eq("user_id", user_id).execute()
    if not opp_res.data:
        raise ValueError("Opportunity not found.")
    opp = opp_res.data[0]
    prof_res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}

    prep = opp.get("prep_analysis") if isinstance(opp.get("prep_analysis"), dict) else None
    if not prep:
        prep = services.generate_prep_analysis(opp, profile)
    bullets = prep.get("tailored_bullets") if isinstance(prep, dict) else None
    if not bullets:
        opp_with_prep = dict(opp)
        opp_with_prep["prep_analysis"] = prep
        bullets = services.generate_tailored_bullets(opp_with_prep, profile)
        if isinstance(prep, dict):
            prep["tailored_bullets"] = bullets

    db.table("opportunities").update({"prep_analysis": prep}).eq("id", opp_id).eq("user_id", user_id).execute()
    return {
        "opportunity_id": opp_id,
        "prep_analysis": prep,
        "tailored_bullets": bullets or [],
        "action_badge": f"Generated prep & bullets for {opp.get('company') or 'role'}",
        "ui_commands": [{"type": "highlight_opportunity", "id": opp_id, "tab": opp.get("status") or "INBOX"}],
    }


def set_source_type_paused(db, user_id: str, source_type: str, paused: bool = True) -> dict:
    """Confirmation-gated bulk tool: pauses or resumes all sources of a given type for current_user_id."""
    st = str(source_type or "").strip().upper()
    if st not in {"TELEGRAM", "ATS", "WEB"}:
        raise ValueError(f"Unsupported source_type '{source_type}'.")
    rows = (
        db.table("sources")
        .select("id")
        .eq("user_id", user_id)
        .eq("source_type", st)
        .execute()
    ).data or []
    db.table("sources").update({"is_paused": bool(paused)}).eq("user_id", user_id).eq("source_type", st).execute()
    verb = "Paused" if paused else "Resumed"
    return {
        "source_type": st,
        "paused": bool(paused),
        "affected_count": len(rows),
        "action_badge": f"{verb} {len(rows)} {st} source(s)",
        "ui_commands": [{"type": "refresh_feed"}],
    }


def remove_source(db, user_id: str, source_id: str) -> dict:
    """Confirmation-gated destructive tool: removes a single source scoped to current_user_id."""
    if not source_id:
        raise ValueError("source_id is required.")
    res = db.table("sources").select("id, name").eq("id", source_id).eq("user_id", user_id).execute()
    if not res.data:
        raise ValueError("Source not found.")
    name = res.data[0].get("name") or "source"
    db.table("sources").delete().eq("id", source_id).eq("user_id", user_id).execute()
    return {
        "removed_id": source_id,
        "action_badge": f"Removed source: {name}",
        "ui_commands": [{"type": "refresh_feed"}],
    }


def cleanup_inbox(db, user_id: str) -> dict:
    """Confirmation-gated bulk tool: archives expired or < min_alert_score INBOX opportunities."""
    prof_res = db.table("user_profiles").select("min_alert_score").eq("user_id", user_id).execute()
    min_score = int((prof_res.data[0].get("min_alert_score") if prof_res.data else None) or 60)
    rows = (
        db.table("opportunities")
        .select("id, match_score, application_deadline")
        .eq("user_id", user_id)
        .eq("status", "INBOX")
        .execute()
    ).data or []

    now_iso = datetime.now(timezone.utc).date().isoformat()
    to_archive: list[str] = []
    for r in rows:
        score = int(r.get("match_score") or 0)
        dl = r.get("application_deadline")
        is_expired = bool(dl and str(dl)[:10] < now_iso)
        if is_expired or score < min_score:
            to_archive.append(r["id"])

    for oid in to_archive:
        db.table("opportunities").update({"status": "DISMISSED"}).eq("id", oid).eq("user_id", user_id).execute()

    return {
        "cleaned_count": len(to_archive),
        "min_alert_score": min_score,
        "action_badge": f"Archived {len(to_archive)} expired/low-match lead(s)",
        "ui_commands": [{"type": "refresh_feed"}],
    }


def _fetch_ddg_candidates(search_query: str, max_results: int = _MAX_CUSTOM_SEARCH_URLS) -> list[dict]:
    """Lightweight DuckDuckGo search wrapper (no browser, capped at 8 results)."""
    from duckduckgo_search import DDGS
    results = []
    with DDGS() as ddgs:
        for r in ddgs.text(search_query, max_results=max_results):
            url = (r.get("href") or r.get("url") or "").strip()
            if not url:
                continue
            results.append({
                "title": (r.get("title") or "").strip(),
                "url": url,
                "snippet": (r.get("body") or r.get("snippet") or "").strip(),
            })
    return results[:max_results]


def run_custom_search(
    db,
    user_id: str,
    query: str,
    location: str = "",
    notify_telegram: bool = False,
) -> dict:
    """
    Autonomous lightweight web search independent of Telegram.
    Uses DuckDuckGo + httpx (10s timeout, max 8 URLs, no Playwright) and existing
    mute/canonical-URL/fuzzy-dedup/LLM evaluation pipeline.
    """
    import httpx
    import services

    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("Search query cannot be empty.")
    clean_loc = (location or "").strip()

    prof_res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {"user_id": user_id}
    min_alert_score = int(profile.get("min_alert_score") or 60)

    loc_part = f" {clean_loc}" if clean_loc else ""
    ddg_query = (
        f'{clean_query}{loc_part} '
        '(site:myworkdayjobs.com OR site:greenhouse.io OR site:lever.co '
        'OR site:ashbyhq.com OR site:naukri.com OR "careers")'
    )

    try:
        candidates = _fetch_ddg_candidates(ddg_query, max_results=_MAX_CUSTOM_SEARCH_URLS)
    except Exception as e:
        return {
            "opportunities": [],
            "saved_count": 0,
            "query": clean_query,
            "location": clean_loc,
            "action_badge": "Web search unavailable",
            "ui_commands": [],
            "suggested_actions": [],
            "error": str(e),
        }

    saved_opps: list[dict] = []
    seen_urls: set[str] = set()

    with httpx.Client(timeout=10.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
        for cand in candidates[:_MAX_CUSTOM_SEARCH_URLS]:
            raw_url = cand.get("url") or ""
            norm_url = services.normalize_canonical_url(raw_url)
            if not norm_url or norm_url in seen_urls:
                continue
            seen_urls.add(norm_url)

            title = cand.get("title") or ""
            snippet = cand.get("snippet") or ""

            # Pre-LLM mute keyword guard
            if services.matches_muted_keywords(profile, f"{title} {snippet}", "", norm_url):
                continue

            # Pre-LLM fuzzy/URL dedup
            if services.is_fuzzy_duplicate(db, user_id, title, "", apply_url=norm_url):
                continue

            page_text = f"{title}\n{snippet}"
            try:
                resp = client.get(raw_url)
                if resp.status_code == 200 and resp.text:
                    # Lightweight tag stripping without heavy DOM allocation
                    import re as _re
                    cleaned = _re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", resp.text[:40000])
                    cleaned = _re.sub(r"(?s)<[^>]+>", " ", cleaned)
                    cleaned = _re.sub(r"\s+", " ", cleaned).strip()
                    if len(cleaned) > 120:
                        page_text = f"{title}\n{snippet}\n{cleaned[:3500]}"
            except Exception:
                # Fallback cleanly to DDG snippet on timeout/403
                pass

            try:
                evals = services.extract_and_evaluate_opportunities(
                    raw_text=page_text,
                    link_dict=f"Apply URL: {norm_url}",
                    profile=profile,
                    schedule=[],
                    source_url=norm_url,
                    source_name="Agent Web Search",
                )
            except Exception as ee:
                print(f"[Agent Search Eval Error] {norm_url}: {ee}")
                continue

            for ev in evals or []:
                ev_data = ev.model_dump() if hasattr(ev, "model_dump") else dict(ev)
                ev_title = ev_data.get("title") or title or "Untitled Role"
                ev_company = ev_data.get("company") or "Unknown Company"
                ev_url = services.normalize_canonical_url(ev_data.get("apply_url") or norm_url)

                if services.is_fuzzy_duplicate(db, user_id, ev_title, ev_company, apply_url=ev_url):
                    continue

                insert_row = {
                    "user_id": user_id,
                    "title": ev_title,
                    "company": ev_company,
                    "match_score": int(ev_data.get("match_score") or 0),
                    "status": "INBOX",
                    "apply_url": ev_url,
                    "source_url": norm_url,
                    "description": ev_data.get("summary") or snippet,
                    "stipend_or_ctc": ev_data.get("stipend_or_ctc"),
                    "application_deadline": ev_data.get("application_deadline"),
                    "tags": (ev_data.get("tags") or [])[:6],
                    "is_official_source": any(
                        d in ev_url.lower()
                        for d in ("myworkdayjobs.com", "greenhouse.io", "lever.co", "ashbyhq.com")
                    ),
                }
                if ev_data.get("matched_resume_track"):
                    insert_row["matched_resume_track"] = ev_data["matched_resume_track"]

                ins = db.table("opportunities").insert(insert_row).execute()
                row = ins.data[0] if ins.data else insert_row
                saved_opps.append(row)

                if notify_telegram and int(row.get("match_score") or 0) >= min_alert_score:
                    try:
                        import notifier
                        notifier.async_send_telegram_bot_alert(row, profile)
                    except Exception as ne:
                        print(f"[Agent Search Notify Warning] {ne}")

    saved_opps.sort(key=lambda r: int(r.get("match_score") or 0), reverse=True)
    summaries = [_format_opp_summary(r) for r in saved_opps[:5]]

    ui_commands: list[dict] = []
    if summaries:
        ui_commands.append({"type": "refresh_feed"})
        if summaries[0].get("id"):
            ui_commands.append({
                "type": "highlight_opportunity",
                "id": summaries[0]["id"],
                "tab": "INBOX",
            })

    schedule_cmd = f"Schedule search for {clean_query}" + (f" in {clean_loc}" if clean_loc else "") + " daily"
    suggested_actions = [
        {"label": "Schedule this search daily", "message": schedule_cmd},
        {"label": "Pause Telegram channels", "message": "Pause all Telegram sources"},
    ]

    return {
        "opportunities": summaries,
        "saved_count": len(saved_opps),
        "query": clean_query,
        "location": clean_loc,
        "action_badge": f"Web search saved {len(saved_opps)} new lead(s)",
        "ui_commands": ui_commands,
        "suggested_actions": suggested_actions,
    }


def create_search_schedule(
    db,
    user_id: str,
    label: str,
    query: str,
    location: str = "",
    interval_hours: int = 24,
    source_mode: str = "web_only",
) -> dict:
    """Creates a recurring agent search schedule (capped at 5 active schedules per user)."""
    clean_query = (query or "").strip()
    if not clean_query:
        raise ValueError("Schedule query is required.")
    clean_label = (label or clean_query).strip()[:80]
    clean_loc = (location or "").strip()[:60]
    safe_interval = max(6, min(168, int(interval_hours or 24)))
    safe_mode = source_mode if source_mode in {"web_only", "all"} else "web_only"

    existing = (
        db.table("agent_search_schedules")
        .select("id, enabled")
        .eq("user_id", user_id)
        .execute()
    ).data or []
    active_count = sum(1 for s in existing if s.get("enabled", True))
    if active_count >= _MAX_ACTIVE_SCHEDULES_PER_USER:
        raise ValueError(f"You already have {_MAX_ACTIVE_SCHEDULES_PER_USER} active schedules (max limit). Pause or delete one first.")

    ins = db.table("agent_search_schedules").insert({
        "user_id": user_id,
        "label": clean_label,
        "query": clean_query,
        "location": clean_loc,
        "source_mode": safe_mode,
        "interval_hours": safe_interval,
        "enabled": True,
    }).execute()
    sched = ins.data[0] if ins.data else {
        "label": clean_label,
        "query": clean_query,
        "location": clean_loc,
        "interval_hours": safe_interval,
        "enabled": True,
    }
    return {
        "schedule": sched,
        "action_badge": f"Scheduled '{clean_label}' every {safe_interval}h",
        "ui_commands": [],
    }


def list_search_schedules(db, user_id: str) -> dict:
    """Lists all recurring search schedules for current_user_id."""
    rows = (
        db.table("agent_search_schedules")
        .select("*")
        .eq("user_id", user_id)
        .execute()
    ).data or []
    return {
        "schedules": rows,
        "action_badge": f"Listed {len(rows)} schedule(s)",
        "ui_commands": [],
    }


def toggle_search_schedule(db, user_id: str, schedule_id: str, enabled: bool) -> dict:
    """Enables or pauses a user-owned search schedule."""
    if not schedule_id:
        raise ValueError("schedule_id is required.")
    res = (
        db.table("agent_search_schedules")
        .select("id, label")
        .eq("id", schedule_id)
        .eq("user_id", user_id)
        .execute()
    )
    if not res.data:
        raise ValueError("Schedule not found.")
    label = res.data[0].get("label") or "schedule"
    db.table("agent_search_schedules").update({"enabled": bool(enabled)}).eq("id", schedule_id).eq("user_id", user_id).execute()
    verb = "Resumed" if enabled else "Paused"
    return {
        "schedule_id": schedule_id,
        "enabled": bool(enabled),
        "action_badge": f"{verb} schedule: {label}",
        "ui_commands": [],
    }


def delete_search_schedule(db, user_id: str, schedule_id: str) -> dict:
    """Confirmation-gated destructive tool: deletes a recurring search schedule."""
    if not schedule_id:
        raise ValueError("schedule_id is required.")
    res = (
        db.table("agent_search_schedules")
        .select("id, label")
        .eq("id", schedule_id)
        .eq("user_id", user_id)
        .execute()
    )
    if not res.data:
        raise ValueError("Schedule not found.")
    label = res.data[0].get("label") or "schedule"
    db.table("agent_search_schedules").delete().eq("id", schedule_id).eq("user_id", user_id).execute()
    return {
        "deleted_id": schedule_id,
        "action_badge": f"Deleted schedule: {label}",
        "ui_commands": [],
    }


def execute_destructive_tool(db, user_id: str, action: str, params: Optional[dict] = None) -> dict:
    """Executes only whitelisted confirmation-gated destructive/bulk tools."""
    if action not in DESTRUCTIVE_TOOL_NAMES:
        raise ValueError(f"Action '{action}' is not in the destructive-tool whitelist.")
    safe_params = dict(params or {})
    safe_params.pop("user_id", None)
    safe_params.pop("db", None)

    if action == "set_source_type_paused":
        return set_source_type_paused(
            db,
            user_id,
            source_type=safe_params.get("source_type", "TELEGRAM"),
            paused=bool(safe_params.get("paused", True)),
        )
    if action == "remove_source":
        return remove_source(db, user_id, source_id=str(safe_params.get("source_id") or ""))
    if action == "cleanup_inbox":
        return cleanup_inbox(db, user_id)
    if action == "delete_search_schedule":
        return delete_search_schedule(db, user_id, schedule_id=str(safe_params.get("schedule_id") or ""))
    raise ValueError(f"Destructive tool '{action}' is not handled.")


def execute_safe_tool(db, user_id: str, name: str, args: Optional[dict] = None) -> dict:
    """Executes only whitelisted safe tools with server-injected user_id."""
    if name not in ALLOWED_TOOLS:
        raise ValueError(f"Tool '{name}' is not allowed.")
    safe_args = dict(args or {})
    # Never allow LLM output to override user_id
    safe_args.pop("user_id", None)
    safe_args.pop("db", None)

    if name == "recommend_apply_first":
        return recommend_apply_first(db, user_id)
    if name == "get_top_opportunities":
        return get_top_opportunities(
            db,
            user_id,
            status=safe_args.get("status"),
            keyword=safe_args.get("keyword"),
            limit=safe_args.get("limit", 8),
        )
    if name == "add_source":
        return add_source(db, user_id, url=safe_args.get("url", ""), name=safe_args.get("name"))
    if name == "update_muted_keywords":
        return update_muted_keywords(
            db,
            user_id,
            add=safe_args.get("add") or [],
            remove=safe_args.get("remove") or [],
        )
    if name == "list_sources":
        return list_sources(db, user_id)
    if name == "update_preferences":
        return update_preferences(
            db,
            user_id,
            graduation_batch=safe_args.get("graduation_batch"),
            degree_branch=safe_args.get("degree_branch"),
            experience_level=safe_args.get("experience_level"),
            target_exam_tracks=safe_args.get("target_exam_tracks"),
            min_alert_score=safe_args.get("min_alert_score"),
        )
    if name == "set_quiet_hours":
        return set_quiet_hours(
            db,
            user_id,
            enabled=bool(safe_args.get("enabled", True)),
            start=safe_args.get("start", "23:00"),
            end=safe_args.get("end", "07:00"),
        )
    if name == "update_opportunity_status":
        return update_opportunity_status(
            db,
            user_id,
            opp_id=str(safe_args.get("opp_id") or ""),
            status=str(safe_args.get("status") or ""),
        )
    if name == "update_opportunity_crm":
        return update_opportunity_crm(
            db,
            user_id,
            opp_id=str(safe_args.get("opp_id") or ""),
            pipeline_stage=safe_args.get("pipeline_stage"),
            next_event_date=safe_args.get("next_event_date"),
            user_notes=safe_args.get("user_notes"),
        )
    if name == "draft_outreach":
        return draft_outreach(
            db,
            user_id,
            opp_id=str(safe_args.get("opp_id") or ""),
            tone=str(safe_args.get("tone") or "linkedin_dm"),
        )
    if name == "generate_prep_and_bullets":
        return generate_prep_and_bullets(
            db,
            user_id,
            opp_id=str(safe_args.get("opp_id") or ""),
        )
    if name == "run_custom_search":
        return run_custom_search(
            db,
            user_id,
            query=str(safe_args.get("query") or ""),
            location=str(safe_args.get("location") or ""),
        )
    if name == "create_search_schedule":
        return create_search_schedule(
            db,
            user_id,
            label=str(safe_args.get("label") or safe_args.get("query") or "Custom Search"),
            query=str(safe_args.get("query") or ""),
            location=str(safe_args.get("location") or ""),
            interval_hours=int(safe_args.get("interval_hours") or 24),
            source_mode=str(safe_args.get("source_mode") or "web_only"),
        )
    if name == "list_search_schedules":
        return list_search_schedules(db, user_id)
    if name == "toggle_search_schedule":
        return toggle_search_schedule(
            db,
            user_id,
            schedule_id=str(safe_args.get("schedule_id") or ""),
            enabled=bool(safe_args.get("enabled", True)),
        )
    raise ValueError(f"Tool '{name}' is not handled.")
