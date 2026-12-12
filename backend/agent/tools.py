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
}


def execute_safe_tool(db, user_id: str, name: str, args: Optional[dict] = None) -> dict:
    """Executes only whitelisted Phase 1 safe tools with server-injected user_id."""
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
    raise ValueError(f"Tool '{name}' is not handled.")
