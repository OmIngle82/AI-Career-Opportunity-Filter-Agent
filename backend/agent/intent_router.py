import re
from typing import Optional

from agent import tools


_URL_RE = re.compile(r"(https?://[^\s<>\"']+|t\.me/[A-Za-z0-9_/+]+)", re.IGNORECASE)
_MUTE_RE = re.compile(r"^\s*(mute|block|ignore)\s+(.+?)\s*$", re.IGNORECASE)
_UNMUTE_RE = re.compile(r"^\s*(unmute|unblock|allow)\s+(.+?)\s*$", re.IGNORECASE)
_QUIET_DISABLE_RE = re.compile(r"\b(disable|turn\s+off|stop|clear)\s+quiet\s+hours\b", re.IGNORECASE)
_QUIET_SET_RE = re.compile(
    r"\bquiet\s+hours?\s+(?:from\s+)?(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s*(?:to|-|–|until)\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)",
    re.IGNORECASE,
)


def _parse_time_to_hhmm(raw: str) -> Optional[str]:
    s = (raw or "").strip().lower().replace(" ", "")
    m = re.match(r"^(\d{1,2})(?::(\d{2}))?(am|pm)?$", s)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    mer = m.group(3)
    if mer == "pm" and hour != 12:
        hour += 12
    elif mer == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


def _is_known_source_url(url: str) -> bool:
    u = url.lower()
    return any(d in u for d in ("t.me/", "myworkdayjobs.com", "greenhouse.io", "lever.co", "ashbyhq.com"))


def route_tier0_intent(db, user_id: str, message: str) -> Optional[dict]:
    """
    Fast, zero-RAM, 0-LLM deterministic router for routine commands.
    Returns an agent response dict if handled, or None to escalate to Tier-1 LLM.
    """
    text = (message or "").strip()
    if not text:
        return None
    lower = text.lower()

    # 0. Quiet Hours (0 LLM calls)
    if _QUIET_DISABLE_RE.search(text):
        res = tools.set_quiet_hours(db, user_id, enabled=False)
        return {
            "reply": "Done — disabled IST quiet hours. Telegram alerts will arrive immediately.",
            "actions_taken": [res["action_badge"]],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": None,
            "handled_by": "tier0",
        }

    m_quiet = _QUIET_SET_RE.search(text)
    if m_quiet:
        start_hhmm = _parse_time_to_hhmm(m_quiet.group(1))
        end_hhmm = _parse_time_to_hhmm(m_quiet.group(2))
        if start_hhmm and end_hhmm:
            res = tools.set_quiet_hours(db, user_id, enabled=True, start=start_hhmm, end=end_hhmm)
            return {
                "reply": f"Done — IST quiet hours set from **{start_hhmm}** to **{end_hhmm}**. Alerts during this window will be queued automatically.",
                "actions_taken": [res["action_badge"]],
                "ui_commands": [],
                "opportunities_referenced": [],
                "confirmation_required": None,
                "handled_by": "tier0",
            }

    # 0b. Destructive / Bulk Actions (always require inline Confirm/Cancel)
    m_pause_src = re.search(r"\b(pause|stop|mute)\s+(all\s+)?(telegram|ats|web)\b", lower)
    if m_pause_src:
        src_type = m_pause_src.group(3).upper()
        return {
            "reply": f"Please confirm if you want me to pause all **{src_type}** sources.",
            "actions_taken": [],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": {
                "action": "set_source_type_paused",
                "params": {"source_type": src_type, "paused": True},
                "title": f"Pause all {src_type} sources?",
                "description": f"I will stop syncing every {src_type} source in your watchlist until you resume them.",
            },
            "handled_by": "tier0",
        }

    if re.search(r"\b(clean|cleanup|clean\s+up|archive)\s+(my\s+)?(inbox|expired|low[- ]match)\b", lower):
        return {
            "reply": "Please confirm before I archive expired and low-match leads from your Inbox.",
            "actions_taken": [],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": {
                "action": "cleanup_inbox",
                "params": {},
                "title": "Clean up your Inbox?",
                "description": "Archives Inbox items that are past their deadline or below your minimum match score.",
            },
            "handled_by": "tier0",
        }

    # 1. Mute / Unmute keyword
    m_unmute = _UNMUTE_RE.match(text)
    if m_unmute:
        term = m_unmute.group(2).strip().strip("\"'`")
        if term:
            res = tools.update_muted_keywords(db, user_id, remove=[term])
            return {
                "reply": f"Done — removed **{term}** from your muted dealbreaker keywords.",
                "actions_taken": [res["action_badge"]],
                "ui_commands": [],
                "opportunities_referenced": [],
                "confirmation_required": None,
                "handled_by": "tier0",
            }

    m_mute = _MUTE_RE.match(text)
    if m_mute:
        term = m_mute.group(2).strip().strip("\"'`")
        if term:
            res = tools.update_muted_keywords(db, user_id, add=[term])
            return {
                "reply": f"Done — I'll skip jobs matching **{term}** before AI scoring.",
                "actions_taken": [res["action_badge"]],
                "ui_commands": [],
                "opportunities_referenced": [],
                "confirmation_required": None,
                "handled_by": "tier0",
            }

    # 2. Add Source URL (explicit add/track intent, or standalone t.me / ATS URL)
    url_match = _URL_RE.search(text)
    if url_match:
        raw_url = url_match.group(1).rstrip(".,);")
        has_add_intent = any(w in lower for w in ("add", "track", "follow", "subscribe", "monitor", "watch"))
        if has_add_intent or _is_known_source_url(raw_url):
            res = tools.add_source(db, user_id, url=raw_url)
            src = res["source"]
            if res.get("already_exists"):
                reply = f"You're already tracking **{src.get('name')}** (`{src.get('source_type')}`)."
            else:
                reply = f"Added **{src.get('name')}** (`{src.get('source_type')}`) to your sources!"
            return {
                "reply": reply,
                "actions_taken": [res["action_badge"]],
                "ui_commands": res.get("ui_commands", []),
                "opportunities_referenced": [],
                "confirmation_required": None,
                "handled_by": "tier0",
            }

    # 3b. Show / List Scheduled Searches (0 LLM calls)
    if any(p in lower for p in ("show my schedules", "my schedules", "my scheduled searches", "list schedules", "show schedules")):
        res = tools.list_search_schedules(db, user_id)
        scheds = res["schedules"]
        if not scheds:
            return {
                "reply": "You don't have any recurring search schedules yet. Try **\"Search latest Pune Python internships\"** and tap **Schedule this search daily**!",
                "actions_taken": [res["action_badge"]],
                "ui_commands": [],
                "opportunities_referenced": [],
                "confirmation_required": None,
                "suggested_actions": [],
                "handled_by": "tier0",
            }
        lines = [f"You have **{len(scheds)}** search schedule(s):"]
        for s in scheds[:10]:
            status = "🟢 Active" if s.get("enabled", True) else "⏸ Paused"
            loc_str = f" · {s.get('location')}" if s.get("location") else ""
            lines.append(f"- **{s.get('label')}**{loc_str} (every {s.get('interval_hours', 24)}h) — {status}")
        return {
            "reply": "\n".join(lines),
            "actions_taken": [res["action_badge"]],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": None,
            "suggested_actions": [],
            "handled_by": "tier0",
        }

    # 3. Show / List Sources
    if any(p in lower for p in ("show my sources", "list sources", "my sources", "show sources", "what sources")):
        res = tools.list_sources(db, user_id)
        sources = res["sources"]
        if not sources:
            return {
                "reply": "You don't have any sources saved yet. Paste a Telegram channel (`t.me/...`) or ATS link (Greenhouse, Lever, Workday, Ashby) and I'll add it!",
                "actions_taken": [res["action_badge"]],
                "ui_commands": [],
                "opportunities_referenced": [],
                "confirmation_required": None,
                "handled_by": "tier0",
            }
        lines = [f"You're tracking **{len(sources)}** source(s):"]
        for s in sources[:12]:
            status = "⏸ Paused" if s["is_paused"] else "🟢 Active"
            lines.append(f"- **{s['name']}** (`{s['type']}`) — {status}")
        return {
            "reply": "\n".join(lines),
            "actions_taken": [res["action_badge"]],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": None,
            "handled_by": "tier0",
        }

    # 4. Quick Tab Views
    if re.search(r"\b(show|open|view|go to)\s+(my\s+)?saved\b", lower):
        res = tools.get_top_opportunities(db, user_id, status="SAVED", limit=5)
        opps = res["opportunities"]
        reply = (
            f"Switched to **Saved** — you have **{len(opps)}** top saved item(s) highlighted here."
            if opps
            else "Switched to **Saved** — no saved opportunities yet."
        )
        return {
            "reply": reply,
            "actions_taken": ["Switched to Saved tab"],
            "ui_commands": [{"type": "switch_tab", "tab": "SAVED"}],
            "opportunities_referenced": opps,
            "confirmation_required": None,
            "handled_by": "tier0",
        }

    if re.search(r"\b(show|open|view|go to)\s+(my\s+)?applied\b", lower):
        res = tools.get_top_opportunities(db, user_id, status="APPLIED", limit=5)
        opps = res["opportunities"]
        return {
            "reply": f"Switched to **Applied** — showing your active application pipeline ({len(opps)} shown).",
            "actions_taken": ["Switched to Applied tab"],
            "ui_commands": [{"type": "switch_tab", "tab": "APPLIED"}],
            "opportunities_referenced": opps,
            "confirmation_required": None,
            "handled_by": "tier0",
        }

    if re.search(r"\b(show|open|view|go to)\s+(my\s+)?inbox\b", lower):
        res = tools.get_top_opportunities(db, user_id, status="INBOX", limit=5)
        opps = res["opportunities"]
        return {
            "reply": f"Switched to **Inbox** — showing your top {len(opps)} leads.",
            "actions_taken": ["Switched to Inbox tab"],
            "ui_commands": [{"type": "switch_tab", "tab": "INBOX"}],
            "opportunities_referenced": opps,
            "confirmation_required": None,
            "handled_by": "tier0",
        }

    if "inbox stats" in lower or "pipeline stats" in lower:
        st = tools.get_inbox_stats(db, user_id)
        c = st["counts"]
        return {
            "reply": (
                f"Here's your live pipeline snapshot:\n"
                f"- **Inbox:** {c['INBOX']} ({st['high_match_inbox']} with 60+ match)\n"
                f"- **Saved:** {c['SAVED']}\n"
                f"- **Applied:** {c['APPLIED']}\n"
                f"- **Archived:** {c['DISMISSED']}"
            ),
            "actions_taken": [st["action_badge"]],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": None,
            "handled_by": "tier0",
        }

    return None


def build_apply_first_fallback(db, user_id: str, note: Optional[str] = None) -> dict:
    """SQL-only fallback for 'which job should I apply to first?' when all LLMs are unavailable."""
    res = tools.recommend_apply_first(db, user_id)
    opps = res["opportunities"]
    if not opps:
        return {
            "reply": "Your Inbox and Saved tabs are currently empty. Try adding a source or using **+ Add Job**!",
            "actions_taken": [],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": None,
            "handled_by": "sql_fallback",
        }
    top = opps[0]
    reasons = [f"{top['match_score']}/100 match"]
    if top.get("is_official_source"):
        reasons.append("official portal")
    if top.get("application_deadline"):
        reasons.append(f"deadline {str(top['application_deadline'])[:10]}")
    prefix = f"({note})\n\n" if note else ""
    reply = (
        f"{prefix}Start with **{top['title']}** at **{top['company']}** ({', '.join(reasons)}). "
        f"I've highlighted it on your board!"
    )
    return {
        "reply": reply,
        "actions_taken": [res["action_badge"]],
        "ui_commands": res["ui_commands"],
        "opportunities_referenced": opps[:3],
        "confirmation_required": None,
        "handled_by": "sql_fallback",
    }
