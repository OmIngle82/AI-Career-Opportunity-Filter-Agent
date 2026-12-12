import json
import time
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from agent import tools
from agent import distillation
from agent.intent_router import route_tier0_intent, build_apply_first_fallback
import services


# In-memory per-user rate limit: 20 LLM-backed turns / hour (Tier-0 unlimited)
_LLM_RATE_WINDOW_S = 3600
_LLM_MAX_TURNS_PER_WINDOW = 20
_USER_LLM_TIMESTAMPS: dict[str, list[float]] = {}
_MAX_TOOL_CALLS_PER_TURN = 2


class AgentToolCall(BaseModel):
    name: str
    args: dict[str, Any] = Field(default_factory=dict)


class AgentEnvelope(BaseModel):
    reply: str = Field(description="Helpful, concise plain-English response to the student.")
    tool_calls: list[AgentToolCall] = Field(default_factory=list, description="Up to 2 safe whitelisted tool calls.")
    confirmation_required: Optional[dict[str, Any]] = Field(default=None)
    ui_commands: list[dict[str, Any]] = Field(default_factory=list)


def check_llm_rate_limit(user_id: str, now_ts: Optional[float] = None) -> bool:
    """Returns True if user is within 20 LLM turns/hour, False if rate-limited."""
    now = now_ts if now_ts is not None else time.time()
    cutoff = now - _LLM_RATE_WINDOW_S
    recent = [t for t in _USER_LLM_TIMESTAMPS.get(user_id, []) if t >= cutoff]
    if len(recent) >= _LLM_MAX_TURNS_PER_WINDOW:
        _USER_LLM_TIMESTAMPS[user_id] = recent
        return False
    recent.append(now)
    _USER_LLM_TIMESTAMPS[user_id] = recent
    return True


def get_or_create_conversation(db, user_id: str) -> dict:
    res = (
        db.table("agent_conversations")
        .select("*")
        .eq("user_id", user_id)
        .order("updated_at", desc=True)
        .limit(1)
        .execute()
    )
    if res.data:
        return res.data[0]
    ins = db.table("agent_conversations").insert({
        "user_id": user_id,
        "title": "Career Co-Pilot",
        "memory_summary": "",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    return ins.data[0] if ins.data else {"id": None, "user_id": user_id, "memory_summary": ""}


def get_agent_history(db, user_id: str, limit: int = 30) -> dict:
    conv = get_or_create_conversation(db, user_id)
    conv_id = conv.get("id")
    if not conv_id:
        return {"conversation": conv, "messages": []}
    msgs = (
        db.table("agent_messages")
        .select("*")
        .eq("conversation_id", conv_id)
        .eq("user_id", user_id)
        .order("created_at", desc=False)
        .limit(limit)
        .execute()
    ).data or []
    cleaned_msgs = []
    for m in msgs:
        row = dict(m)
        raw_actions = list(row.get("actions_taken") or [])
        visible_actions = []
        for item in raw_actions:
            if isinstance(item, str) and item.startswith("__meta__:"):
                try:
                    meta = json.loads(item[len("__meta__:"):])
                    if meta.get("route_tier"):
                        row["route_tier"] = meta["route_tier"]
                    if meta.get("routing_pattern"):
                        row["routing_pattern"] = meta["routing_pattern"]
                except Exception:
                    pass
            else:
                visible_actions.append(item)
        row["actions_taken"] = visible_actions
        cleaned_msgs.append(row)
    return {"conversation": conv, "messages": cleaned_msgs}


def reset_agent_conversation(db, user_id: str) -> dict:
    ins = db.table("agent_conversations").insert({
        "user_id": user_id,
        "title": "Career Co-Pilot",
        "memory_summary": "",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }).execute()
    return {"conversation": ins.data[0] if ins.data else {"user_id": user_id, "memory_summary": ""}, "messages": []}


def _invoke_agent_llm(prompt: str) -> AgentEnvelope:
    """Unified JSON envelope across Gemini -> Groq json_mode -> OpenRouter."""
    schema_json = json.dumps(AgentEnvelope.model_json_schema())
    full_prompt = (
        f"{prompt}\n\n"
        f"Return ONLY a valid JSON object matching this schema:\n{schema_json}"
    )

    gemini_err = None
    try:
        llm = services._get_gemini_llm(temperature=0.2)
        res = llm.with_structured_output(AgentEnvelope).invoke(full_prompt)
        return res if isinstance(res, AgentEnvelope) else AgentEnvelope.model_validate(res)
    except Exception as e:
        gemini_err = e
        services._handle_gemini_error(e)

    if services.os.getenv("GROQ_API_KEY"):
        try:
            res = services._call_groq_structured(prompt, AgentEnvelope, temperature=0.2)
            return res if isinstance(res, AgentEnvelope) else AgentEnvelope.model_validate(res)
        except Exception as ge:
            print(f"[Agent LLM] Groq failed ({ge}), trying OpenRouter...")

    if services.os.getenv("OPENROUTER_API_KEY"):
        res = services._call_openrouter_structured(prompt, AgentEnvelope, temperature=0.2)
        return res if isinstance(res, AgentEnvelope) else AgentEnvelope.model_validate(res)

    raise gemini_err or RuntimeError("All LLM providers unavailable")


def _update_memory_summary(old_summary: str, user_msg: str, assistant_reply: str) -> str:
    """Maintains a compact <= 120-word rolling memory summary without extra LLM calls."""
    addition = f"User asked: {user_msg[:120]}. Assistant: {assistant_reply[:120]}."
    combined = f"{old_summary} {addition}".strip() if old_summary else addition
    words = combined.split()
    if len(words) > 120:
        words = words[-120:]
    return " ".join(words)


def _persist_turn(db, conv: dict, user_id: str, user_msg: str, result: dict) -> Optional[str]:
    conv_id = conv.get("id")
    if not conv_id:
        return None
    assistant_id = None
    try:
        db.table("agent_messages").insert({
            "conversation_id": conv_id,
            "user_id": user_id,
            "role": "user",
            "content": user_msg,
            "actions_taken": [],
            "ui_commands": [],
        }).execute()
        stored_actions = list(result.get("actions_taken") or [])
        meta = {}
        if result.get("route_tier"):
            meta["route_tier"] = result["route_tier"]
        if result.get("routing_pattern"):
            meta["routing_pattern"] = result["routing_pattern"]
        if meta:
            stored_actions.append("__meta__:" + json.dumps(meta))
        ins = db.table("agent_messages").insert({
            "conversation_id": conv_id,
            "user_id": user_id,
            "role": "assistant",
            "content": result.get("reply", ""),
            "actions_taken": stored_actions,
            "ui_commands": result.get("ui_commands") or [],
        }).execute()
        if ins.data:
            assistant_id = ins.data[0].get("id")
        new_summary = _update_memory_summary(conv.get("memory_summary") or "", user_msg, result.get("reply", ""))
        db.table("agent_conversations").update({
            "memory_summary": new_summary,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }).eq("id", conv_id).eq("user_id", user_id).execute()
    except Exception as e:
        print(f"[Agent Persist Warning] {e}")
    return assistant_id


def run_agent_chat(db, user_id: str, message: str, force_cloud: bool = False) -> dict:
    """
    Runs Tier-0 Deterministic Router -> Tier-0.5 Distilled Memory -> Rate Limit -> Tier-1 LLM -> Safe Whitelisted Tools.
    When force_cloud=True, bypasses Tier-0 & Tier-0.5 and logs any single safe tool call as user_correction.
    """
    conv = get_or_create_conversation(db, user_id)
    clean_msg = (message or "").strip()

    if not force_cloud:
        # 1. Tier-0 Deterministic Router (0 LLM calls, unlimited)
        tier0_res = route_tier0_intent(db, user_id, clean_msg)
        if tier0_res is not None:
            tier0_res["conversation_id"] = conv.get("id")
            if not tier0_res.get("routing_pattern"):
                norm_p, _ = distillation.normalize_for_distillation(clean_msg)
                tier0_res["routing_pattern"] = norm_p
            tier0_res["message_id"] = _persist_turn(db, conv, user_id, clean_msg, tier0_res)
            return tier0_res

        # 1b. Tier-0.5 Distilled Cloud-to-Local Pattern Cache (0 LLM calls)
        tier05_res = distillation.match_distilled_route(db, user_id, clean_msg)
        if tier05_res is not None:
            tier05_res["conversation_id"] = conv.get("id")
            tier05_res["message_id"] = _persist_turn(db, conv, user_id, clean_msg, tier05_res)
            return tier05_res

    # 2. Per-user LLM rate limit (20 LLM turns/hour)
    if not check_llm_rate_limit(user_id):
        fallback = build_apply_first_fallback(db, user_id, note="Hourly AI chat limit reached — here's a quick SQL recommendation")
        fallback["conversation_id"] = conv.get("id")
        fallback["message_id"] = _persist_turn(db, conv, user_id, clean_msg, fallback)
        return fallback

    # 3. Build compact context (last 6 messages + <= 120w memory_summary + top 8 opps + compact profile)
    prof_res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}
    resume_summary = services.extract_compact_resume_summary(profile)
    prefs = profile.get("form_preferences") or {}

    top_opps_res = tools.get_top_opportunities(db, user_id, status="INBOX", limit=8)
    context_opps = top_opps_res["opportunities"]
    if not context_opps:
        context_opps = tools.get_top_opportunities(db, user_id, limit=8)["opportunities"]

    recent_msgs = []
    if conv.get("id"):
        m_res = (
            db.table("agent_messages")
            .select("role, content")
            .eq("conversation_id", conv["id"])
            .eq("user_id", user_id)
            .order("created_at", desc=True)
            .limit(6)
            .execute()
        )
        recent_msgs = list(reversed(m_res.data or []))

    history_str = "\n".join(f"{m['role'].upper()}: {str(m['content'])[:260]}" for m in recent_msgs) or "No prior messages."
    memory_summary = (conv.get("memory_summary") or "").strip() or "No prior summary."

    system_prompt = (
        "You are Career Co-Pilot, an intelligent in-app career assistant.\n"
        "You help a student navigate their job hunt, pick what to apply to first, manage sources, and mute dealbreakers.\n"
        "Be concise, warm, and reference ONLY the actual opportunities provided below.\n\n"
        f"Student Profile: Batch={profile.get('graduation_batch') or 'Unspecified'} | "
        f"Roles={prefs.get('roles') or 'Unspecified'} | Locations={prefs.get('locations') or 'Unspecified'} | "
        f"Muted={profile.get('muted_keywords') or []}\n"
        f"Resume Summary: {resume_summary[:600]}\n\n"
        f"Conversation Memory: {memory_summary}\n"
        f"Recent Turns:\n{history_str}\n\n"
        f"Top Opportunities (pre-filtered from user's DB, max 8):\n{json.dumps(context_opps)}\n\n"
        "Whitelisted safe tools you may request in tool_calls (MAX 2 per turn):\n"
        "- recommend_apply_first {} : ranks top 5 INBOX/SAVED and highlights #1 on the board\n"
        "- get_top_opportunities {\"status\": \"INBOX\"|\"SAVED\"|\"APPLIED\"|null, \"keyword\": str|null, \"limit\": 1..8}\n"
        "- add_source {\"url\": str, \"name\": str|null}\n"
        "- update_muted_keywords {\"add\": [str], \"remove\": [str]}\n"
        "- list_sources {}\n"
        "- update_preferences {\"graduation_batch\": str|null, \"degree_branch\": str|null, \"experience_level\": str|null, \"target_exam_tracks\": [str]|null, \"min_alert_score\": int|null}\n"
        "- set_quiet_hours {\"enabled\": bool, \"start\": \"HH:MM\", \"end\": \"HH:MM\"}\n"
        "- update_opportunity_status {\"opp_id\": str, \"status\": \"SAVED\"|\"APPLIED\"|\"DISMISSED\"}\n"
        "- update_opportunity_crm {\"opp_id\": str, \"pipeline_stage\": \"APPLIED\"|\"OA\"|\"INTERVIEW\"|\"OFFER\"|\"REJECTED\", \"next_event_date\": str|null, \"user_notes\": str|null}\n"
        "- draft_outreach {\"opp_id\": str, \"tone\": \"linkedin_dm\"|\"referral_request\"|\"cold_email\"}\n"
        "- generate_prep_and_bullets {\"opp_id\": str}\n"
        "- run_custom_search {\"query\": str, \"location\": str} : autonomous web search independent of Telegram\n"
        "- create_search_schedule {\"label\": str, \"query\": str, \"location\": str, \"interval_hours\": 24, \"source_mode\": \"web_only\"|\"all\"}\n"
        "- list_search_schedules {}\n"
        "- toggle_search_schedule {\"schedule_id\": str, \"enabled\": bool}\n\n"
        "Destructive/bulk actions (NEVER execute directly; return in confirmation_required):\n"
        "- set_source_type_paused {\"source_type\": \"TELEGRAM\"|\"ATS\"|\"WEB\", \"paused\": bool}\n"
        "- remove_source {\"source_id\": str}\n"
        "- cleanup_inbox {}\n"
        "- delete_search_schedule {\"schedule_id\": str}\n"
        "Format: confirmation_required = {\"action\": \"...\", \"params\": {...}, \"title\": \"...\", \"description\": \"...\"}\n\n"
        "Optional ui_commands you may emit:\n"
        "- {\"type\": \"highlight_opportunity\", \"id\": \"<opp_id>\", \"tab\": \"INBOX\"|\"SAVED\"|\"APPLIED\"}\n"
        "- {\"type\": \"switch_tab\", \"tab\": \"INBOX\"|\"SAVED\"|\"APPLIED\"}\n"
        "- {\"type\": \"refresh_feed\"}\n\n"
        f"User Message: {clean_msg}"
    )

    try:
        envelope = _invoke_agent_llm(system_prompt)
    except Exception as e:
        print(f"[Agent LLM Fallback] All LLMs failed ({e}); using SQL fallback.")
        fallback = build_apply_first_fallback(db, user_id, note="AI models are temporarily rate-limited — showing your top SQL match")
        fallback["conversation_id"] = conv.get("id")
        _persist_turn(db, conv, user_id, clean_msg, fallback)
        return fallback

    # 4. Execute whitelisted tool calls (max 2 per turn); gate destructive tools behind confirmation
    actions_taken: list[str] = []
    ui_commands: list[dict] = list(envelope.ui_commands or [])
    opps_referenced: list[dict] = []
    suggested_actions: list[dict] = []
    executed_safe_calls: list[tuple[str, dict]] = []
    confirmation_required = envelope.confirmation_required

    for call in (envelope.tool_calls or [])[:_MAX_TOOL_CALLS_PER_TURN]:
        if call.name in tools.DESTRUCTIVE_TOOL_NAMES:
            if not confirmation_required:
                confirmation_required = {
                    "action": call.name,
                    "params": dict(call.args or {}),
                    "title": f"Confirm {call.name.replace('_', ' ')}?",
                    "description": "This action modifies or archives multiple items. Please confirm to proceed.",
                }
            continue
        if call.name not in tools.ALLOWED_TOOLS:
            print(f"[Agent Security] Rejected unknown tool call: {call.name}")
            continue
        try:
            t_res = tools.execute_safe_tool(db, user_id, call.name, call.args)
            executed_safe_calls.append((call.name, dict(call.args or {})))
            if t_res.get("action_badge"):
                actions_taken.append(t_res["action_badge"])
            if t_res.get("ui_commands"):
                ui_commands.extend(t_res["ui_commands"])
            if t_res.get("opportunities"):
                opps_referenced.extend(t_res["opportunities"][:3])
            if t_res.get("suggested_actions"):
                suggested_actions.extend(t_res["suggested_actions"])
        except Exception as te:
            print(f"[Agent Tool Error] {call.name}: {te}")

    # Distill single successful safe tool call for Cloud-to-Local learning
    routing_pattern = None
    if len(executed_safe_calls) == 1 and not confirmation_required:
        t_name, t_args = executed_safe_calls[0]
        logged = distillation.log_cloud_routing_example(
            db,
            user_id,
            clean_msg,
            tool_name=t_name,
            tool_args=t_args,
            source="user_correction" if force_cloud else "tier1_llm",
        )
        if logged:
            routing_pattern = logged.get("normalized_text")

    # Normalize confirmation_required to drop any non-whitelisted action
    if isinstance(confirmation_required, dict):
        c_action = confirmation_required.get("action")
        if c_action not in tools.DESTRUCTIVE_TOOL_NAMES:
            confirmation_required = None

    # If the LLM didn't call a tool, still surface top matched opps referenced in the reply
    if not opps_referenced:
        reply_lower = (envelope.reply or "").lower()
        for opp in context_opps:
            if (opp.get("company") and opp["company"].lower() in reply_lower) or (
                opp.get("title") and opp["title"].lower() in reply_lower
            ):
                opps_referenced.append(opp)
                if len(opps_referenced) >= 3:
                    break

    result = {
        "reply": envelope.reply or "I'm ready to help with your job hunt!",
        "actions_taken": actions_taken,
        "ui_commands": ui_commands,
        "opportunities_referenced": opps_referenced[:3],
        "suggested_actions": suggested_actions[:4],
        "confirmation_required": confirmation_required,
        "conversation_id": conv.get("id"),
        "handled_by": "tier1_llm",
        "route_tier": "tier1_cloud",
        "routing_pattern": routing_pattern,
    }
    result["message_id"] = _persist_turn(db, conv, user_id, clean_msg, result)
    return result


def confirm_agent_action(
    db,
    user_id: str,
    conversation_id: Optional[str],
    action: str,
    params: Optional[dict],
    approved: bool,
) -> dict:
    """Executes or cancels a whitelisted destructive/bulk action confirmed by the user."""
    if action not in tools.DESTRUCTIVE_TOOL_NAMES:
        raise ValueError(f"Action '{action}' is not allowed.")

    conv = None
    if conversation_id:
        c_res = (
            db.table("agent_conversations")
            .select("*")
            .eq("id", conversation_id)
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
        if c_res.data:
            conv = c_res.data[0]
    if not conv:
        conv = get_or_create_conversation(db, user_id)

    if not approved:
        result = {
            "reply": "Cancelled — no changes made.",
            "actions_taken": [],
            "ui_commands": [],
            "opportunities_referenced": [],
            "confirmation_required": None,
            "conversation_id": conv.get("id"),
            "handled_by": "confirmation",
            "approved": False,
        }
    else:
        exec_res = tools.execute_destructive_tool(db, user_id, action, params or {})
        badge = exec_res.get("action_badge") or f"Completed {action}"
        ui_cmds = exec_res.get("ui_commands") or [{"type": "refresh_feed"}]
        result = {
            "reply": f"Done — {badge}.",
            "actions_taken": [badge],
            "ui_commands": ui_cmds,
            "opportunities_referenced": [],
            "confirmation_required": None,
            "conversation_id": conv.get("id"),
            "handled_by": "confirmation",
            "approved": True,
        }

    try:
        if conv.get("id"):
            db.table("agent_messages").insert({
                "conversation_id": conv["id"],
                "user_id": user_id,
                "role": "assistant",
                "content": result["reply"],
                "actions_taken": result["actions_taken"],
                "ui_commands": result["ui_commands"],
            }).execute()
    except Exception as e:
        print(f"[Agent Confirm Persist Warning] {e}")
    return result
