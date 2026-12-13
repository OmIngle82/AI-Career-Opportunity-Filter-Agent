import re
from datetime import datetime, timedelta, timezone
from typing import Optional

from agent import tools


_URL_RE = re.compile(r"(https?://[^\s<>\"']+|t\.me/[A-Za-z0-9_/+]+)", re.IGNORECASE)
_QUIET_DISABLE_RE = re.compile(r"\b(disable|turn\s+off|stop|clear|remove)\s+quiet\s+hours\b", re.IGNORECASE)
_QUIET_NIGHT_RE = re.compile(
    r"\b(stop\s+(pinging|notifying|alerting|messaging)\s+(me\s+)?at\s+night|no\s+(alerts|pings|notifications)\s+at\s+night|enable\s+quiet\s+hours)\b",
    re.IGNORECASE,
)
_QUIET_SET_RE = re.compile(
    r"\b(?:quiet\s+hours?|no\s+(?:alerts|pings|notifications)|mute\s+(?:alerts|notifications))\s+(?:from\s+)?(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s*(?:to|-|–|until)\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm)?)",
    re.IGNORECASE,
)

# Mute / Unmute natural phrasings
_UNMUTE_RE = re.compile(
    r"^\s*(?:unmute|unblock|allow|stop\s+filtering|stop\s+hiding|stop\s+muting|stop\s+blocking)\s+(?:jobs?\s+(?:with|matching)\s+)?(.+?)\s*$",
    re.IGNORECASE,
)
_MUTE_RE = re.compile(
    r"^\s*(?:mute|block|ignore|hide|don'?t\s+show(?:\s+me)?|do\s+not\s+show(?:\s+me)?|skip|filter\s+out)\s+(.+?)\s*$",
    re.IGNORECASE,
)

# Preferences
_MIN_SCORE_RE = re.compile(
    r"\b(?:set|change|update)?\s*(?:my\s+)?min(?:imum)?\s+(?:alert\s+|match\s+)?score\s+(?:to|=)\s*(\d{1,3})\b",
    re.IGNORECASE,
)
_BATCH_RE = re.compile(
    r"\b(?:set|change|update)\s+(?:my\s+)?(?:graduation\s+)?batch\s+(?:to|=)\s*(20\d{2})\b",
    re.IGNORECASE,
)

# Custom search
_SEARCH_RE = re.compile(
    r"^\s*(?:search|find(?:\s+latest|\s+new|\s+me)?|look\s+for)\s+(.+?)\s*$",
    re.IGNORECASE,
)

# Schedule management
_SCHEDULE_THIS_RE = re.compile(
    r"^\s*schedule\s+(?:this\s+search|search\s+for\s+(.+?))\s*(daily|every\s+day|weekly|every\s+(\d{1,3})\s*h(?:ours?)?)?\s*$",
    re.IGNORECASE,
)
_SCHEDULE_TOGGLE_RE = re.compile(
    r"^\s*(pause|resume|enable|disable)\s+(?:my\s+)?(.+?)\s+schedule\s*$",
    re.IGNORECASE,
)
_SCHEDULE_DELETE_RE = re.compile(
    r"^\s*(?:delete|remove)\s+(?:my\s+)?(.+?)\s+schedule\s*$",
    re.IGNORECASE,
)

# Company-name actions
_MARK_APPLIED_RE = re.compile(
    r"^\s*(?:mark|set)\s+(.+?)\s+(?:as\s+)?applied\s*$",
    re.IGNORECASE,
)
_SAVE_COMPANY_RE = re.compile(
    r"^\s*(?:save|bookmark)\s+(.+?)\s*$",
    re.IGNORECASE,
)
_DISMISS_COMPANY_RE = re.compile(
    r"^\s*(?:dismiss|archive|reject)\s+(.+?)\s*$",
    re.IGNORECASE,
)
_DRAFT_REFERRAL_RE = re.compile(
    r"^\s*(?:draft|write|generate)\s+(?:a\s+)?(referral|linkedin\s+dm|dm|cold\s+email|email|outreach)\s+(?:for|to)\s+(.+?)\s*$",
    re.IGNORECASE,
)
_CRM_STAGE_RE = re.compile(
    r"^\s*(?:move|update|set|mark)\s+(.+?)\s+(?:to|as)\s+(oa|online\s+assessment|interview|offer|rejected)\s*$",
    re.IGNORECASE,
)
_CRM_NOTE_RE = re.compile(
    r"^\s*(?:add\s+note\s+(?:to|for)|note\s+(?:for|on))\s+([^:]+?)\s*:\s*(.+?)\s*$",
    re.IGNORECASE,
)
_PREP_COMPANY_RE = re.compile(
    r"^\s*(?:prep|prepare|skill\s+gap|tailor\s+bullets?)\s+(?:for|on)\s+(.+?)\s*$",
    re.IGNORECASE,
)
_FILTER_KW_RE = re.compile(
    r"^\s*(?:show|filter|only\s+show|list)\s+(?:me\s+)?(?:only\s+)?([a-z0-9+#.\s]{2,24}?)\s+(?:jobs?|roles?|internships?|openings?|postings?)\s*$",
    re.IGNORECASE,
)
_PROFILE_SUMMARY_RE = re.compile(
    r"\b(show\s+(?:my\s+)?(?:profile|preferences|settings|muted(?:\s+keywords?)?|resume\s+tracks?)|what(?:'s|\s+is)\s+muted|what\s+are\s+my\s+(?:settings|preferences|muted\s+keywords?))\b",
    re.IGNORECASE,
)

# Non-source keywords that shouldn't be treated as company names
_RESERVED_TAB_WORDS = {"inbox", "saved", "applied", "all", "my saved", "my applied", "my inbox"}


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


def _clean_muted_term(raw: str) -> str:
    term = raw.strip().strip("\"'`.,!?")
    # Preserve company:<name> prefix intact
    if term.lower().startswith("company:"):
        return term.lower()
    # Strip trailing filler like "jobs", "roles", "opportunities", "postings"
    term = re.sub(r"\s+(?:jobs?|roles?|postings?|opportunities?)\s*$", "", term, flags=re.IGNORECASE).strip()
    return term


def _extract_query_and_location(raw: str) -> tuple[str, str]:
    text = raw.strip().rstrip(".!?")
    loc = ""
    # Check "in <city>" at end
    m_in = re.search(r"\s+in\s+([A-Za-z][A-Za-z\s]{1,28})$", text, flags=re.IGNORECASE)
    if m_in:
        loc = m_in.group(1).strip()
        text = text[: m_in.start()].strip()
    else:
        # Check trailing "remote"
        m_rem = re.search(r"\s+(remote|wfh|hybrid)$", text, flags=re.IGNORECASE)
        if m_rem:
            loc = m_rem.group(1).strip().title()
            text = text[: m_rem.start()].strip()
    # Clean filler words like trailing "jobs" / "openings" only if other terms remain
    cleaned_q = re.sub(r"^(?:latest|new|fresh|some|me)\s+", "", text, flags=re.IGNORECASE).strip()
    return (cleaned_q or text), loc


def _lookup_company_opportunities(db, user_id: str, company_query: str) -> list[dict]:
    q_low = company_query.strip().lower()
    if not q_low:
        return []
    rows = (
        db.table("opportunities")
        .select("*")
        .eq("user_id", user_id)
        .in_("status", ["INBOX", "SAVED", "APPLIED"])
        .limit(100)
        .execute()
    ).data or []
    exact = [r for r in rows if (r.get("company") or "").strip().lower() == q_low]
    if exact:
        return exact
    return [
        r for r in rows
        if q_low in (r.get("company") or "").lower() or q_low in (r.get("title") or "").lower()
    ]


def _find_last_search_query(db, user_id: str) -> Optional[tuple[str, str]]:
    """Checks recent user messages in the active conversation for the latest search query."""
    try:
        conv_res = (
            db.table("agent_conversations")
            .select("id")
            .eq("user_id", user_id)
            .order("updated_at", desc=True)
            .limit(1)
            .execute()
        )
        if not conv_res.data:
            return None
        conv_id = conv_res.data[0].get("id")
        if not conv_id:
            return None
        msgs = (
            db.table("agent_messages")
            .select("content")
            .eq("conversation_id", conv_id)
            .eq("user_id", user_id)
            .eq("role", "user")
            .order("created_at", desc=True)
            .limit(6)
            .execute()
        ).data or []
        for m in msgs:
            content = (m.get("content") or "").strip()
            ms = _SEARCH_RE.match(content)
            if ms:
                return _extract_query_and_location(ms.group(1))
    except Exception:
        return None
    return None


def _base_response(
    reply: str,
    actions_taken: Optional[list[str]] = None,
    ui_commands: Optional[list[dict]] = None,
    opportunities_referenced: Optional[list[dict]] = None,
    suggested_actions: Optional[list[dict]] = None,
    confirmation_required: Optional[dict] = None,
    handled_by: str = "tier0",
) -> dict:
    return {
        "reply": reply,
        "actions_taken": actions_taken or [],
        "ui_commands": ui_commands or [],
        "opportunities_referenced": opportunities_referenced or [],
        "suggested_actions": suggested_actions or [],
        "confirmation_required": confirmation_required,
        "handled_by": handled_by,
        "route_tier": "tier0_local",
    }


def _route_single_tier0(db, user_id: str, text: str) -> Optional[dict]:
    """Evaluates a single command clause against deterministic Tier-0 NLU rules."""
    clean = (text or "").strip()
    if not clean:
        return None
    lower = clean.lower()

    # 0. Quiet Hours (disable / night preset / explicit range)
    if _QUIET_DISABLE_RE.search(clean):
        res = tools.set_quiet_hours(db, user_id, enabled=False)
        return _base_response(
            "Done — disabled IST quiet hours. Telegram alerts will arrive immediately.",
            actions_taken=[res["action_badge"]],
        )

    m_quiet = _QUIET_SET_RE.search(clean)
    if m_quiet:
        start_hhmm = _parse_time_to_hhmm(m_quiet.group(1))
        end_hhmm = _parse_time_to_hhmm(m_quiet.group(2))
        if start_hhmm and end_hhmm:
            res = tools.set_quiet_hours(db, user_id, enabled=True, start=start_hhmm, end=end_hhmm)
            return _base_response(
                f"Done — IST quiet hours set from **{start_hhmm}** to **{end_hhmm}**. Alerts during this window will be queued automatically.",
                actions_taken=[res["action_badge"]],
            )

    if _QUIET_NIGHT_RE.search(clean):
        res = tools.set_quiet_hours(db, user_id, enabled=True, start="23:00", end="07:00")
        return _base_response(
            "Done — enabled IST quiet hours from **23:00** to **07:00** so you won't get pinged overnight.",
            actions_taken=[res["action_badge"]],
        )

    # 0b. Destructive / Bulk Actions (always gated behind inline Confirm/Cancel)
    m_pause_src = re.search(r"\b(pause|stop|mute)\s+(all\s+)?(telegram|ats|web)(?:\s+sources?|\s+channels?)?\b", lower)
    if m_pause_src:
        src_type = m_pause_src.group(3).upper()
        return _base_response(
            f"Please confirm if you want me to pause all **{src_type}** sources.",
            confirmation_required={
                "action": "set_source_type_paused",
                "params": {"source_type": src_type, "paused": True},
                "title": f"Pause all {src_type} sources?",
                "description": f"I will stop syncing every {src_type} source in your watchlist until you resume them.",
            },
        )

    if re.search(r"\b(clean|cleanup|clean\s+up|archive)\s+(my\s+)?(inbox|expired|low[- ]match)\b", lower):
        return _base_response(
            "Please confirm before I archive expired and low-match leads from your Inbox.",
            confirmation_required={
                "action": "cleanup_inbox",
                "params": {},
                "title": "Clean up your Inbox?",
                "description": "Archives Inbox items that are past their deadline or below your minimum match score.",
            },
        )

    m_del_sched = _SCHEDULE_DELETE_RE.match(clean)
    if m_del_sched:
        target = m_del_sched.group(1).strip().lower()
        scheds = tools.list_search_schedules(db, user_id)["schedules"]
        matches = [s for s in scheds if target in (s.get("label") or "").lower() or target in (s.get("query") or "").lower()]
        if not matches:
            return _base_response(f"I couldn't find a schedule matching **{m_del_sched.group(1).strip()}**.")
        chosen = matches[0]
        return _base_response(
            f"Please confirm before I delete the **{chosen.get('label')}** schedule.",
            confirmation_required={
                "action": "delete_search_schedule",
                "params": {"schedule_id": chosen["id"]},
                "title": f"Delete schedule '{chosen.get('label')}'?",
                "description": "This permanently removes the recurring search schedule.",
            },
        )

    # 0c. Preferences (min score, graduation batch)
    m_score = _MIN_SCORE_RE.search(clean)
    if m_score:
        val = max(0, min(100, int(m_score.group(1))))
        res = tools.update_preferences(db, user_id, min_alert_score=val)
        return _base_response(
            f"Done — updated your minimum alert score to **{val}**.",
            actions_taken=[res["action_badge"]],
        )

    m_batch = _BATCH_RE.search(clean)
    if m_batch:
        batch = m_batch.group(1)
        res = tools.update_preferences(db, user_id, graduation_batch=batch)
        return _base_response(
            f"Done — updated your graduation batch to **{batch}**.",
            actions_taken=[res["action_badge"]],
        )

    # 1. Mute / Unmute natural phrasings
    m_unmute = _UNMUTE_RE.match(clean)
    if m_unmute:
        term = _clean_muted_term(m_unmute.group(1))
        if term:
            res = tools.update_muted_keywords(db, user_id, remove=[term])
            return _base_response(
                f"Done — removed **{term}** from your muted dealbreaker keywords.",
                actions_taken=[res["action_badge"]],
            )

    m_mute = _MUTE_RE.match(clean)
    if m_mute:
        term = _clean_muted_term(m_mute.group(1))
        if term:
            res = tools.update_muted_keywords(db, user_id, add=[term])
            return _base_response(
                f"Done — I'll skip jobs matching **{term}** before AI scoring.",
                actions_taken=[res["action_badge"]],
            )

    # 2. Add Source URL (explicit add/track intent, or standalone t.me / ATS URL)
    url_match = _URL_RE.search(clean)
    if url_match:
        raw_url = url_match.group(1).rstrip(".,);")
        has_add_intent = any(w in lower for w in ("add", "track", "follow", "subscribe", "monitor", "watch"))
        if has_add_intent or _is_known_source_url(raw_url):
            res = tools.add_source(db, user_id, url=raw_url)
            src = res["source"]
            reply = (
                f"You're already tracking **{src.get('name')}** (`{src.get('source_type')}`)."
                if res.get("already_exists")
                else f"Added **{src.get('name')}** (`{src.get('source_type')}`) to your sources!"
            )
            return _base_response(reply, actions_taken=[res["action_badge"]], ui_commands=res.get("ui_commands", []))

    # 3. Schedules: list, create, toggle
    if any(p in lower for p in ("show my schedules", "my schedules", "my scheduled searches", "list schedules", "show schedules")):
        res = tools.list_search_schedules(db, user_id)
        scheds = res["schedules"]
        if not scheds:
            return _base_response(
                "You don't have any recurring search schedules yet. Try **\"Search latest Pune Python internships\"** and tap **Schedule this search daily**!",
                actions_taken=[res["action_badge"]],
            )
        lines = [f"You have **{len(scheds)}** search schedule(s):"]
        for s in scheds[:10]:
            status = "Active" if s.get("enabled", True) else "Paused"
            loc_str = f" · {s.get('location')}" if s.get("location") else ""
            lines.append(f"- **{s.get('label')}**{loc_str} (every {s.get('interval_hours', 24)}h) — {status}")
        return _base_response("\n".join(lines), actions_taken=[res["action_badge"]])

    m_sched_toggle = _SCHEDULE_TOGGLE_RE.match(clean)
    if m_sched_toggle:
        action_word = m_sched_toggle.group(1).lower()
        enable_flag = action_word in {"resume", "enable"}
        target = m_sched_toggle.group(2).strip().lower()
        scheds = tools.list_search_schedules(db, user_id)["schedules"]
        matches = [s for s in scheds if target in (s.get("label") or "").lower() or target in (s.get("query") or "").lower() or target in (s.get("location") or "").lower()]
        if not matches:
            return _base_response(f"I couldn't find a schedule matching **{m_sched_toggle.group(2).strip()}**.")
        chosen = matches[0]
        res = tools.toggle_search_schedule(db, user_id, chosen["id"], enabled=enable_flag)
        verb = "Resumed" if enable_flag else "Paused"
        return _base_response(f"Done — {verb.lower()} your **{chosen.get('label')}** schedule.", actions_taken=[res["action_badge"]])

    m_sched_create = _SCHEDULE_THIS_RE.match(clean)
    if m_sched_create:
        inline_q = m_sched_create.group(1)
        interval_h = 168 if (m_sched_create.group(2) or "").lower() == "weekly" else int(m_sched_create.group(3) or 24)
        if inline_q:
            q_str, loc_str = _extract_query_and_location(inline_q)
        else:
            last_q = _find_last_search_query(db, user_id)
            if not last_q:
                return _base_response("Which search would you like to schedule? Try: *\"Schedule search for Python internships in Pune daily\"*.")
            q_str, loc_str = last_q
        label = f"{q_str}" + (f" ({loc_str})" if loc_str else "")
        try:
            res = tools.create_search_schedule(db, user_id, label=label, query=q_str, location=loc_str, interval_hours=interval_h)
            return _base_response(
                f"Done — scheduled **{label}** every **{interval_h}h**. New matches will arrive automatically.",
                actions_taken=[res["action_badge"]],
            )
        except ValueError as ve:
            return _base_response(str(ve))

    # 3b. Show / List Sources
    if any(p in lower for p in ("show my sources", "list sources", "my sources", "show sources", "what sources")):
        res = tools.list_sources(db, user_id)
        sources = res["sources"]
        if not sources:
            return _base_response(
                "You don't have any sources saved yet. Paste a Telegram channel (`t.me/...`) or ATS link (Greenhouse, Lever, Workday, Ashby) and I'll add it!",
                actions_taken=[res["action_badge"]],
            )
        lines = [f"You're tracking **{len(sources)}** source(s):"]
        for s in sources[:12]:
            status = "Paused" if s["is_paused"] else "Active"
            lines.append(f"- **{s['name']}** (`{s['type']}`) — {status}")
        return _base_response("\n".join(lines), actions_taken=[res["action_badge"]])

    # 4. Quick Tab Views
    if re.search(r"\b(show|open|view|go to)\s+(my\s+)?saved\b", lower):
        res = tools.get_top_opportunities(db, user_id, status="SAVED", limit=5)
        opps = res["opportunities"]
        reply = (
            f"Switched to **Saved** — you have **{len(opps)}** top saved item(s) highlighted here."
            if opps
            else "Switched to **Saved** — no saved opportunities yet."
        )
        return _base_response(
            reply,
            actions_taken=["Switched to Saved tab"],
            ui_commands=[{"type": "switch_tab", "tab": "SAVED"}],
            opportunities_referenced=opps,
        )

    if re.search(r"\b(show|open|view|go to)\s+(my\s+)?applied\b", lower):
        res = tools.get_top_opportunities(db, user_id, status="APPLIED", limit=5)
        opps = res["opportunities"]
        return _base_response(
            f"Switched to **Applied** — showing your active application pipeline ({len(opps)} shown).",
            actions_taken=["Switched to Applied tab"],
            ui_commands=[{"type": "switch_tab", "tab": "APPLIED"}],
            opportunities_referenced=opps,
        )

    if re.search(r"\b(show|open|view|go to)\s+(my\s+)?inbox\b", lower):
        res = tools.get_top_opportunities(db, user_id, status="INBOX", limit=5)
        opps = res["opportunities"]
        return _base_response(
            f"Switched to **Inbox** — showing your top {len(opps)} leads.",
            actions_taken=["Switched to Inbox tab"],
            ui_commands=[{"type": "switch_tab", "tab": "INBOX"}],
            opportunities_referenced=opps,
        )

    if "inbox stats" in lower or "pipeline stats" in lower:
        st = tools.get_inbox_stats(db, user_id)
        c = st["counts"]
        return _base_response(
            f"Here's your live pipeline snapshot:\n"
            f"- **Inbox:** {c['INBOX']} ({st['high_match_inbox']} with 60+ match)\n"
            f"- **Saved:** {c['SAVED']}\n"
            f"- **Applied:** {c['APPLIED']}\n"
            f"- **Archived:** {c['DISMISSED']}",
            actions_taken=[st["action_badge"]],
        )

    # 4a. Weekly Top 5 Action Briefing (0 LLM calls)
    if re.search(r"\b(briefing|weekly\s+digest|top\s+5\s+plan|action\s+plan)\b", lower):
        import services
        b = services.generate_weekly_briefing(db, user_id)
        lines = ["Here's your **Top 5 Action Briefing**:"]
        if b.get("urgent_exams"):
            lines.append("\n**Official Exams:**")
            for ex in b["urgent_exams"][:3]:
                st_lbl = str(ex.get("status_label") or "").replace("_", " ").title()
                dl = f" · closes {ex['application_deadline']}" if ex.get("application_deadline") else ""
                lines.append(f"- **{ex['title']}** ({st_lbl}{dl}) — {ex['official_url']}")
        if b.get("top_jobs"):
            lines.append("\n**Top Merit-Ranked Jobs:**")
            for j in b["top_jobs"]:
                lines.append(f"- **{j['title']}** @ **{j['company']}** ({j['match_score']}/100) — *{j['resume_hook']}*")
        if b.get("top_hackathon"):
            h = b["top_hackathon"]
            lines.append(f"\n**Best Hackathon:** **{h['title']}** ({h['match_score']}/100)")
        if b.get("optional_career_tip"):
            lines.append(f"\n_{b['optional_career_tip']}_")
        refs = [
            {"id": j["id"], "title": j["title"], "company": j["company"], "match_score": j["match_score"], "status": "INBOX"}
            for j in (b.get("top_jobs") or [])
            if j.get("id")
        ]
        return _base_response("\n".join(lines), actions_taken=["Generated Top 5 briefing"], opportunities_referenced=refs)

    # 4b. Profile / Preferences / Muted Keywords Snapshot (0 LLM calls)
    if _PROFILE_SUMMARY_RE.search(clean):
        prof_res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
        prof = prof_res.data[0] if prof_res.data else {}
        muted = prof.get("muted_keywords") or []
        tracks = [t.get("name") for t in (prof.get("resume_tracks") or []) if isinstance(t, dict) and t.get("name")]
        qh = (
            f"{prof.get('quiet_hours_start', '23:00')}–{prof.get('quiet_hours_end', '07:00')} IST (On)"
            if prof.get("quiet_hours_enabled")
            else "Off"
        )
        lines = [
            "Here's your current profile & filter snapshot:",
            f"- **Batch:** {prof.get('graduation_batch') or 'Not set'}",
            f"- **Min Alert Score:** {prof.get('min_alert_score') or 60}",
            f"- **Quiet Hours:** {qh}",
            f"- **Muted Keywords:** {', '.join(muted) if muted else 'None'}",
            f"- **Resume Tracks:** {', '.join(tracks) if tracks else 'Primary resume only'}",
        ]
        return _base_response("\n".join(lines), actions_taken=["Loaded profile snapshot"])

    # 4c. CRM Stage & Notes Shortcuts by Company Name (with Disambiguation Guard)
    m_crm_stage = _CRM_STAGE_RE.match(clean)
    if m_crm_stage:
        company_name = m_crm_stage.group(1).strip().rstrip(".!?")
        raw_stage = m_crm_stage.group(2).strip().upper()
        stage = "OA" if "ONLINE" in raw_stage or raw_stage == "OA" else raw_stage
        matches = _lookup_company_opportunities(db, user_id, company_name)
        if not matches:
            return _base_response(f"I couldn't find any active opportunity matching **{company_name}**.")
        if len(matches) > 1:
            summaries = [tools._format_opp_summary(r) for r in matches[:5]]
            return _base_response(
                f"I found **{len(matches)}** opportunities matching **{company_name}**. Which one should I move to **{stage}**?",
                opportunities_referenced=summaries,
            )
        chosen = matches[0]
        res = tools.update_opportunity_crm(db, user_id, chosen["id"], pipeline_stage=stage)
        return _base_response(
            f"Done — moved **{chosen.get('title')}** at **{chosen.get('company')}** to **{stage}**.",
            actions_taken=[res["action_badge"]],
            ui_commands=res.get("ui_commands", []),
            opportunities_referenced=[tools._format_opp_summary(chosen)],
        )

    m_crm_note = _CRM_NOTE_RE.match(clean)
    if m_crm_note:
        company_name = m_crm_note.group(1).strip()
        note_text = m_crm_note.group(2).strip()
        matches = _lookup_company_opportunities(db, user_id, company_name)
        if not matches:
            return _base_response(f"I couldn't find any active opportunity matching **{company_name}**.")
        if len(matches) > 1:
            summaries = [tools._format_opp_summary(r) for r in matches[:5]]
            return _base_response(
                f"I found **{len(matches)}** opportunities matching **{company_name}**. Which one should I add the note to?",
                opportunities_referenced=summaries,
            )
        chosen = matches[0]
        res = tools.update_opportunity_crm(db, user_id, chosen["id"], user_notes=note_text)
        return _base_response(
            f"Saved note on **{chosen.get('company')}**: *\"{note_text[:120]}\"*.",
            actions_taken=[res["action_badge"]],
            ui_commands=res.get("ui_commands", []),
            opportunities_referenced=[tools._format_opp_summary(chosen)],
        )

    # 4d. Prep & Tailored Resume Bullets Shortcut (reuses cached prep_analysis)
    m_prep = _PREP_COMPANY_RE.match(clean)
    if m_prep:
        company_name = m_prep.group(1).strip().rstrip(".!?")
        matches = _lookup_company_opportunities(db, user_id, company_name)
        if not matches:
            return _base_response(f"I couldn't find any active opportunity matching **{company_name}**.")
        if len(matches) > 1:
            summaries = [tools._format_opp_summary(r) for r in matches[:5]]
            return _base_response(
                f"I found **{len(matches)}** opportunities matching **{company_name}**. Which one should I prep for?",
                opportunities_referenced=summaries,
            )
        chosen = matches[0]
        res = tools.generate_prep_and_bullets(db, user_id, chosen["id"])
        bullets = res.get("tailored_bullets") or []
        bullet_lines = "\n".join(f"- {b}" for b in bullets[:2]) if bullets else "Open the Prep drawer on the card to view full details."
        return _base_response(
            f"Prepared skill-gap & tailored bullets for **{chosen.get('title')}** at **{chosen.get('company')}**:\n\n{bullet_lines}",
            actions_taken=[res["action_badge"]],
            ui_commands=res.get("ui_commands", []),
            opportunities_referenced=[tools._format_opp_summary(chosen)],
        )

    # 4e. Local Filter by Skill / Location / Mode (0 LLM calls)
    m_filter = _FILTER_KW_RE.match(clean)
    if m_filter:
        kw = m_filter.group(1).strip()
        if kw.lower() not in {"my", "all", "top", "saved", "applied", "inbox"}:
            res = tools.get_top_opportunities(db, user_id, keyword=kw, limit=5)
            opps = res["opportunities"]
            if not opps:
                return _base_response(
                    f"No active opportunities matched **{kw}** right now. Want me to search the web for it?",
                    suggested_actions=[{"label": f"Search {kw} jobs", "message": f"search {kw} internships"}],
                )
            lines = [f"Found **{len(opps)}** active match(es) for **{kw}**:"]
            for idx, o in enumerate(opps, 1):
                lines.append(f"{idx}. **{o['title']}** at **{o['company']}** ({o['match_score']}/100)")
            ui_cmds = [{"type": "highlight_opportunity", "id": opps[0]["id"], "tab": opps[0].get("status") or "INBOX"}] if opps[0].get("id") else []
            return _base_response("\n".join(lines), actions_taken=[res["action_badge"]], ui_commands=ui_cmds, opportunities_referenced=opps)

    # 5. Recommendations & Upcoming Deadlines (0 LLM calls)
    if re.search(r"\b(which\s+job\s+should\s+i\s+apply(?:\s+to)?\s+first|what\s+should\s+i\s+apply(?:\s+to)?\s+first|best\s+job\s+to\s+apply|apply\s+first)\b", lower):
        return {**build_apply_first_fallback(db, user_id), "handled_by": "tier0", "route_tier": "tier0_local"}

    m_top = re.search(r"\btop\s+(\d)\s+(?:matches?|jobs?|roles?|opportunities?)\b", lower)
    if m_top:
        lim = max(1, min(8, int(m_top.group(1))))
        res = tools.get_top_opportunities(db, user_id, status="INBOX", limit=lim)
        opps = res["opportunities"]
        if not opps:
            return _base_response("Your Inbox is empty right now. Try running a custom search!", actions_taken=[res["action_badge"]])
        lines = [f"Here are your top **{len(opps)}** match(es):"]
        for idx, o in enumerate(opps, 1):
            lines.append(f"{idx}. **{o['title']}** at **{o['company']}** ({o['match_score']}/100)")
        ui_cmds = [{"type": "highlight_opportunity", "id": opps[0]["id"], "tab": opps[0].get("status") or "INBOX"}] if opps[0].get("id") else []
        return _base_response("\n".join(lines), actions_taken=[res["action_badge"]], ui_commands=ui_cmds, opportunities_referenced=opps)

    if re.search(r"\b(closing\s+soon(?:est)?|expiring\s+soon|deadlines?\s+this\s+week|upcoming\s+deadlines?)\b", lower):
        rows = (
            db.table("opportunities")
            .select("*")
            .eq("user_id", user_id)
            .in_("status", ["INBOX", "SAVED"])
            .limit(100)
            .execute()
        ).data or []
        today = datetime.now(timezone.utc).date()
        week_end = (today + timedelta(days=7)).isoformat()
        today_iso = today.isoformat()
        dated = [
            r for r in rows
            if r.get("application_deadline") and str(r["application_deadline"])[:10] >= today_iso
        ]
        if "this week" in lower:
            dated = [r for r in dated if str(r["application_deadline"])[:10] <= week_end]
        dated.sort(key=lambda r: (str(r["application_deadline"])[:10], -int(r.get("match_score") or 0)))
        summaries = [tools._format_opp_summary(r) for r in dated[:5]]
        if not summaries:
            return _base_response("No upcoming dated deadlines found in your Inbox or Saved tabs right now.")
        lines = [f"Here are **{len(summaries)}** role(s) closing soonest:"]
        for o in summaries:
            lines.append(f"- **{o['title']}** at **{o['company']}** — due **{str(o['application_deadline'])[:10]}** ({o['match_score']}/100)")
        ui_cmds = [{"type": "highlight_opportunity", "id": summaries[0]["id"], "tab": summaries[0].get("status") or "INBOX"}] if summaries[0].get("id") else []
        return _base_response("\n".join(lines), actions_taken=[f"Sorted {len(summaries)} closing soonest"], ui_commands=ui_cmds, opportunities_referenced=summaries)

    # 6. Company-name Opportunity Actions (with Disambiguation Guard)
    m_applied = _MARK_APPLIED_RE.match(clean)
    if m_applied:
        return _handle_company_status_action(db, user_id, m_applied.group(1), "APPLIED")

    m_save = _SAVE_COMPANY_RE.match(clean)
    if m_save and m_save.group(1).strip().lower() not in _RESERVED_TAB_WORDS:
        return _handle_company_status_action(db, user_id, m_save.group(1), "SAVED")

    m_dismiss = _DISMISS_COMPANY_RE.match(clean)
    if m_dismiss and m_dismiss.group(1).strip().lower() not in _RESERVED_TAB_WORDS:
        return _handle_company_status_action(db, user_id, m_dismiss.group(1), "DISMISSED")

    m_draft = _DRAFT_REFERRAL_RE.match(clean)
    if m_draft:
        kind = m_draft.group(1).lower()
        company_name = m_draft.group(2).strip().rstrip(".!?")
        tone = "referral_request" if "referral" in kind else ("cold_email" if "email" in kind else "linkedin_dm")
        matches = _lookup_company_opportunities(db, user_id, company_name)
        if not matches:
            return _base_response(f"I couldn't find any active opportunity matching **{company_name}** in your dashboard.")
        if len(matches) > 1:
            summaries = [tools._format_opp_summary(r) for r in matches[:5]]
            return _base_response(
                f"I found **{len(matches)}** opportunities matching **{company_name}**. Which one should I draft for?",
                opportunities_referenced=summaries,
            )
        chosen = matches[0]
        res = tools.draft_outreach(db, user_id, chosen["id"], tone=tone)
        return _base_response(
            f"Here's your **{tone.replace('_', ' ')}** draft for **{chosen.get('title')}** at **{chosen.get('company')}**:\n\n{res['draft']}",
            actions_taken=[res["action_badge"]],
            ui_commands=res.get("ui_commands", []),
            opportunities_referenced=[tools._format_opp_summary(chosen)],
        )

    # 7. Custom Web Search (must come AFTER more specific commands like "find my sources")
    m_search = _SEARCH_RE.match(clean)
    if m_search:
        raw_search = m_search.group(1).strip()
        if raw_search.lower() not in {"my sources", "sources", "my schedules", "schedules"}:
            q_str, loc_str = _extract_query_and_location(raw_search)
            res = tools.run_custom_search(db, user_id, query=q_str, location=loc_str)
            opps = res.get("opportunities") or []
            if res.get("error"):
                return _base_response(f"Web search hit a temporary error: {res['error']}", actions_taken=[res["action_badge"]])
            if not opps:
                return _base_response(
                    f"Searched the web for **{q_str}**" + (f" in **{loc_str}**" if loc_str else "") + " — no new unseen matches found right now.",
                    actions_taken=[res["action_badge"]],
                    suggested_actions=res.get("suggested_actions", []),
                )
            lines = [f"Found and saved **{res['saved_count']}** new lead(s) for **{q_str}**" + (f" in **{loc_str}**" if loc_str else "") + ":"]
            for o in opps[:3]:
                lines.append(f"- **{o['title']}** at **{o['company']}** ({o['match_score']}/100)")
            return _base_response(
                "\n".join(lines),
                actions_taken=[res["action_badge"]],
                ui_commands=res.get("ui_commands", []),
                opportunities_referenced=opps[:3],
                suggested_actions=res.get("suggested_actions", []),
            )

    return None


def _handle_company_status_action(db, user_id: str, raw_company: str, status: str) -> dict:
    company_name = raw_company.strip().rstrip(".!?")
    matches = _lookup_company_opportunities(db, user_id, company_name)
    if not matches:
        return _base_response(f"I couldn't find any active opportunity matching **{company_name}** in your dashboard.")
    if len(matches) > 1:
        summaries = [tools._format_opp_summary(r) for r in matches[:5]]
        return _base_response(
            f"I found **{len(matches)}** opportunities matching **{company_name}**. Which one did you mean?",
            opportunities_referenced=summaries,
        )
    chosen = matches[0]
    res = tools.update_opportunity_status(db, user_id, chosen["id"], status=status)
    return _base_response(
        f"Done — marked **{chosen.get('title')}** at **{chosen.get('company')}** as **{status}**.",
        actions_taken=[res["action_badge"]],
        ui_commands=res.get("ui_commands", []),
        opportunities_referenced=[tools._format_opp_summary(chosen)],
    )


def _try_compound_tier0(db, user_id: str, text: str) -> Optional[dict]:
    """
    Splits simple 2-part chained commands on ' and ' or ',' ONLY when both halves
    independently match safe (non-destructive) Tier-0 intents.
    """
    parts = re.split(r"\s+(?:and|&)\s+|,\s+", text, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) != 2:
        return None
    left, right = parts[0].strip(), parts[1].strip()
    if not left or not right:
        return None
    # Guard: never split a single search query like "search java and python internships in pune"
    if _SEARCH_RE.match(text):
        return None

    # Only probe when both halves look like distinct commands (avoid side-effects if right fails)
    def _looks_like_safe_tier0(clause: str) -> bool:
        cl = clause.lower()
        return bool(
            _MUTE_RE.match(clause)
            or _UNMUTE_RE.match(clause)
            or _MIN_SCORE_RE.search(clause)
            or _BATCH_RE.search(clause)
            or _QUIET_DISABLE_RE.search(clause)
            or _QUIET_NIGHT_RE.search(clause)
            or _QUIET_SET_RE.search(clause)
            or re.search(r"\b(show|open|view|go to)\s+(my\s+)?(saved|applied|inbox)\b", cl)
            or any(p in cl for p in ("show my sources", "list sources", "my sources", "show my schedules", "my schedules", "inbox stats", "pipeline stats"))
        )

    if not (_looks_like_safe_tier0(left) and _looks_like_safe_tier0(right)):
        return None

    r1 = _route_single_tier0(db, user_id, left)
    r2 = _route_single_tier0(db, user_id, right)
    if not r1 or not r2:
        return None
    if r1.get("confirmation_required") or r2.get("confirmation_required"):
        return r1 if r1.get("confirmation_required") else r2

    return _base_response(
        reply=f"{r1['reply']}\n\n{r2['reply']}",
        actions_taken=list(r1.get("actions_taken") or []) + list(r2.get("actions_taken") or []),
        ui_commands=list(r1.get("ui_commands") or []) + list(r2.get("ui_commands") or []),
        opportunities_referenced=(list(r1.get("opportunities_referenced") or []) + list(r2.get("opportunities_referenced") or []))[:5],
        suggested_actions=(list(r1.get("suggested_actions") or []) + list(r2.get("suggested_actions") or []))[:4],
    )


def route_tier0_intent(db, user_id: str, message: str) -> Optional[dict]:
    """
    Fast, zero-RAM, 0-LLM deterministic router for routine commands.
    Returns an agent response dict if handled, or None to escalate to Tier-1 LLM.
    """
    text = (message or "").strip()
    if not text:
        return None

    # Try safe 2-part compound command first (guards against splitting search queries)
    compound = _try_compound_tier0(db, user_id, text)
    if compound is not None:
        return compound

    return _route_single_tier0(db, user_id, text)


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
            "suggested_actions": [],
            "confirmation_required": None,
            "handled_by": "sql_fallback",
            "route_tier": "tier0_local",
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
        "suggested_actions": [],
        "confirmation_required": None,
        "handled_by": "sql_fallback",
        "route_tier": "tier0_local",
    }
