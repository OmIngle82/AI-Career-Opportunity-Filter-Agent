import re
from typing import Any, Optional

from agent import tools


_URL_RE = re.compile(r"https?://[^\s<>\"']+|t\.me/[A-Za-z0-9_/+]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_NUM_RE = re.compile(r"\b\d+(?::\d{2})?\b")
_QUOTED_RE = re.compile(r"[\"']([^\"']{1,60})[\"']")
_PUNCT_RE = re.compile(r"[^\w\s<>:+-]")
_SPACE_RE = re.compile(r"\s+")

# Safe tools eligible for automatic Cloud-to-Local distillation
DISTILLABLE_SAFE_TOOLS = set(tools.ALLOWED_TOOLS.keys()) - {
    "draft_outreach",
    "generate_prep_and_bullets",
    "update_opportunity_crm",
}

# Required argument keys per tool when re-hydrating from a distilled pattern
_REQUIRED_SLOTS: dict[str, list[str]] = {
    "add_source": ["url"],
    "run_custom_search": ["query"],
    "update_opportunity_status": ["opp_id", "status"],
}


def normalize_for_distillation(
    text: str,
    known_slots: Optional[dict[str, Any]] = None,
) -> tuple[str, dict[str, Any]]:
    """
    Converts a raw user query into a privacy-safe generalized pattern + extracted values.
    Masks URLs (<url>), emails (<email>), numbers (<num>), and known short slot values.
    """
    raw = (text or "").strip()
    extracted: dict[str, Any] = {}
    if not raw:
        return "", extracted

    working = raw

    # Mask URLs
    urls = _URL_RE.findall(working)
    if urls:
        extracted["urls"] = urls
        working = _URL_RE.sub("<url>", working)

    # Mask emails (privacy guard)
    working = _EMAIL_RE.sub("<email>", working)

    # Mask quoted values
    quoted = _QUOTED_RE.findall(working)
    if quoted:
        extracted["quoted"] = quoted
        working = _QUOTED_RE.sub("<term>", working)

    # Lowercase for slot masking & punctuation stripping
    working = working.lower()

    # Mask known slot values from a Cloud AI tool call if provided
    slot_map: dict[str, str] = {}
    if known_slots:
        for k, v in known_slots.items():
            if k in {"user_id", "db", "opp_id", "source_id", "schedule_id"}:
                continue
            if isinstance(v, str) and 2 <= len(v.strip()) <= 50:
                val_low = v.strip().lower()
                if val_low in working and val_low not in {"inbox", "saved", "applied", "dismissed", "web_only", "all"}:
                    working = re.sub(rf"\b{re.escape(val_low)}\b", f"<{k}>", working)
                    slot_map[k] = f"<{k}>"
            elif isinstance(v, list):
                for item in v[:3]:
                    if isinstance(item, str) and 2 <= len(item.strip()) <= 40:
                        item_low = item.strip().lower()
                        if item_low in working:
                            working = re.sub(rf"\b{re.escape(item_low)}\b", f"<{k}>", working)
                            slot_map[k] = f"<{k}>"

    # Mask numbers (e.g. min score, batch, times)
    nums = _NUM_RE.findall(working)
    if nums:
        extracted["nums"] = nums
        working = _NUM_RE.sub("<num>", working)

    working = _PUNCT_RE.sub(" ", working)
    normalized = _SPACE_RE.sub(" ", working).strip()

    if slot_map:
        extracted["slot_placeholders"] = slot_map
    return normalized, extracted


def _sanitize_template_args(tool_name: str, tool_args: Optional[dict]) -> dict[str, Any]:
    """Stores only safe, short, non-PII slot templates (no raw resumes or emails)."""
    clean: dict[str, Any] = {}
    for k, v in (tool_args or {}).items():
        if k in {"user_id", "db"}:
            continue
        if isinstance(v, (bool, int, float)):
            clean[k] = v
        elif isinstance(v, str):
            # Privacy guard: never persist long strings or emails
            if len(v) <= 80 and not _EMAIL_RE.search(v):
                clean[k] = v
        elif isinstance(v, list):
            clean[k] = [
                x for x in v[:5]
                if isinstance(x, str) and len(x) <= 50 and not _EMAIL_RE.search(x)
            ]
    return clean


def log_cloud_routing_example(
    db,
    user_id: str,
    user_message: str,
    tool_name: Optional[str],
    tool_args: Optional[dict] = None,
    source: str = "tier1_llm",
) -> Optional[dict]:
    """
    Logs a successful single-tool Cloud AI routing decision into agent_routing_examples.
    Auto-promotes safe patterns when hit_count >= 2 (unless explicitly downvoted).
    Never logs or promotes destructive/bulk tools.
    """
    if not tool_name or tool_name in tools.DESTRUCTIVE_TOOL_NAMES:
        return None
    if tool_name not in DISTILLABLE_SAFE_TOOLS:
        return None

    normalized, _ = normalize_for_distillation(user_message, known_slots=tool_args)
    if not normalized or len(normalized) < 4:
        return None

    safe_slots = _sanitize_template_args(tool_name, tool_args)
    safe_source = source if source in {"tier1_llm", "user_correction"} else "tier1_llm"

    try:
        existing_res = (
            db.table("agent_routing_examples")
            .select("*")
            .eq("user_id", user_id)
            .eq("normalized_text", normalized)
            .limit(1)
            .execute()
        )
        if existing_res.data:
            row = existing_res.data[0]
            new_hits = int(row.get("hit_count") or 1) + 1
            feedback = int(row.get("user_feedback") or 0)
            promoted = bool(row.get("promoted_to_local")) or (new_hits >= 2 and feedback >= 0)
            if feedback < 0:
                promoted = False
            upd = {
                "hit_count": new_hits,
                "intent_label": tool_name,
                "tool_name": tool_name,
                "extracted_slots": safe_slots,
                "source": safe_source,
                "promoted_to_local": promoted,
            }
            db.table("agent_routing_examples").update(upd).eq("id", row["id"]).eq("user_id", user_id).execute()
            return {**row, **upd}

        ins_payload = {
            "user_id": user_id,
            "normalized_text": normalized,
            "intent_label": tool_name,
            "tool_name": tool_name,
            "extracted_slots": safe_slots,
            "source": safe_source,
            "user_feedback": 0,
            "hit_count": 1,
            "promoted_to_local": False,
        }
        ins = db.table("agent_routing_examples").insert(ins_payload).execute()
        return ins.data[0] if ins.data else ins_payload
    except Exception as e:
        print(f"[Distillation Log Warning] {e}")
        return None


def _rehydrate_args(
    tool_name: str,
    stored_slots: dict[str, Any],
    extracted_values: dict[str, Any],
) -> Optional[dict[str, Any]]:
    """Safely re-hydrates tool arguments from a distilled pattern + current message."""
    args = dict(stored_slots or {})
    if tool_name == "add_source":
        urls = extracted_values.get("urls") or []
        if urls:
            args["url"] = urls[0]
    if tool_name == "update_preferences" and extracted_values.get("nums"):
        if "min_alert_score" in args:
            try:
                args["min_alert_score"] = max(0, min(100, int(extracted_values["nums"][0])))
            except ValueError:
                return None

    for req_key in _REQUIRED_SLOTS.get(tool_name, []):
        if not args.get(req_key):
            return None
    return args


def _format_distilled_reply(tool_name: str, t_res: dict) -> str:
    badge = t_res.get("action_badge") or f"Completed {tool_name.replace('_', ' ')}"
    opps = t_res.get("opportunities") or []
    if opps:
        lines = [f"{badge}:"]
        for idx, o in enumerate(opps[:3], 1):
            lines.append(f"{idx}. **{o.get('title')}** at **{o.get('company')}** ({o.get('match_score', 0)}/100)")
        return "\n".join(lines)
    sources = t_res.get("sources")
    if isinstance(sources, list):
        if not sources:
            return "You don't have any sources saved yet."
        return "You're tracking:\n" + "\n".join(f"- **{s['name']}** (`{s['type']}`)" for s in sources[:10])
    scheds = t_res.get("schedules")
    if isinstance(scheds, list):
        if not scheds:
            return "You don't have any search schedules yet."
        return "Your schedules:\n" + "\n".join(f"- **{s['label']}** (every {s.get('interval_hours', 24)}h)" for s in scheds[:10])
    return f"Done — {badge}."


def match_distilled_route(db, user_id: str, user_message: str) -> Optional[dict]:
    """
    Tier-0.5 lookup: checks promoted, non-downvoted patterns in agent_routing_examples.
    Executes the safe whitelisted tool with 0 Cloud AI calls if matched and valid.
    """
    raw_norm, extracted = normalize_for_distillation(user_message)
    if not raw_norm:
        return None

    try:
        rows = (
            db.table("agent_routing_examples")
            .select("*")
            .eq("user_id", user_id)
            .eq("promoted_to_local", True)
            .execute()
        ).data or []
    except Exception as e:
        print(f"[Distillation Lookup Warning] {e}")
        return None

    matched_row = None
    for r in rows:
        if int(r.get("user_feedback") or 0) < 0:
            continue
        if r.get("normalized_text") == raw_norm:
            matched_row = r
            break

    if not matched_row:
        return None

    tool_name = matched_row.get("tool_name")
    if not tool_name or tool_name not in DISTILLABLE_SAFE_TOOLS or tool_name in tools.DESTRUCTIVE_TOOL_NAMES:
        return None

    hydrated_args = _rehydrate_args(tool_name, matched_row.get("extracted_slots") or {}, extracted)
    if hydrated_args is None:
        return None

    try:
        t_res = tools.execute_safe_tool(db, user_id, tool_name, hydrated_args)
    except Exception as te:
        print(f"[Distillation Exec Error] {tool_name}: {te}")
        return None

    # Bump hit_count silently
    try:
        db.table("agent_routing_examples").update({
            "hit_count": int(matched_row.get("hit_count") or 1) + 1
        }).eq("id", matched_row["id"]).eq("user_id", user_id).execute()
    except Exception:
        pass

    return {
        "reply": _format_distilled_reply(tool_name, t_res),
        "actions_taken": [t_res["action_badge"]] if t_res.get("action_badge") else [],
        "ui_commands": t_res.get("ui_commands") or [],
        "opportunities_referenced": (t_res.get("opportunities") or [])[:3],
        "suggested_actions": t_res.get("suggested_actions") or [],
        "confirmation_required": None,
        "handled_by": "tier05_distilled",
        "route_tier": "tier05_distilled",
        "routing_pattern": raw_norm,
    }


def apply_routing_feedback(
    db,
    user_id: str,
    normalized_text: str,
    feedback: int,
) -> Optional[dict]:
    """
    Applies explicit user feedback (+1 thumbs up, -1 thumbs down) to a distilled pattern.
    +1 boosts hit_count and promotes to local; -1 immediately demotes.
    """
    if feedback not in (1, -1):
        raise ValueError("feedback must be 1 or -1")
    clean_norm = (normalized_text or "").strip()
    if not clean_norm:
        return None

    res = (
        db.table("agent_routing_examples")
        .select("*")
        .eq("user_id", user_id)
        .eq("normalized_text", clean_norm)
        .limit(1)
        .execute()
    )
    if not res.data:
        return None

    row = res.data[0]
    if feedback == 1:
        upd = {
            "user_feedback": 1,
            "hit_count": int(row.get("hit_count") or 1) + 1,
            "promoted_to_local": True,
        }
    else:
        upd = {
            "user_feedback": -1,
            "promoted_to_local": False,
        }

    db.table("agent_routing_examples").update(upd).eq("id", row["id"]).eq("user_id", user_id).execute()
    return {**row, **upd}
