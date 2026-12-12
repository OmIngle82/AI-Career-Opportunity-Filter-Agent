import hashlib
import json
import re
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import BaseModel, Field

from agent import tools
from agent import distillation
from agent import local_classifier
from agent.intent_router import route_tier0_intent, build_apply_first_fallback
import services


# In-memory per-user rate limit: 20 LLM-backed turns / hour (Tier-0 unlimited)
_LLM_RATE_WINDOW_S = 3600
_LLM_MAX_TURNS_PER_WINDOW = 20
_USER_LLM_TIMESTAMPS: dict[str, list[float]] = {}
_MAX_TOOL_CALLS_PER_TURN = 2

# Short-TTL bounded read-only response cache (Phase D)
_CACHE_MAX_ENTRIES = 100
_CACHE_TTL_S = 600
_RESPONSE_CACHE: "OrderedDict[tuple[str, str, str], tuple[float, dict]]" = OrderedDict()
_READ_ONLY_TOOLS = {
    "recommend_apply_first",
    "get_top_opportunities",
    "list_sources",
    "list_search_schedules",
}

# Lightweight per-user routing telemetry (Phase D)
_USER_STATS: dict[str, dict[str, int]] = {}
_EST_TOKENS_PER_LOCAL_TURN = 1000

_CONFIG_ONLY_RE = re.compile(
    r"\b(sources?|channels?|feeds?|schedules?|cron|quiet\s+hours?|night|ping|alerts?|preferences?|min\s+score|batch|muted?|dealbreakers?)\b",
    re.IGNORECASE,
)
_JOB_TERMS_RE = re.compile(
    r"\b(jobs?|roles?|intern(?:ship)?s?|compan(?:y|ies)|inbox|saved|applied|apply|compare|deadline|closing|match|resume|outreach|referral|prep|offer|interview)\b",
    re.IGNORECASE,
)

_COMPACT_TOOLS_SPEC = (
    "Safe tools (max 2): recommend_apply_first(), get_top_opportunities(status, keyword, limit), "
    "add_source(url, name), list_sources(), update_muted_keywords(add, remove), "
    "update_preferences(graduation_batch, degree_branch, experience_level, target_exam_tracks, min_alert_score), "
    "set_quiet_hours(enabled, start, end), update_opportunity_status(opp_id, status), "
    "update_opportunity_crm(opp_id, pipeline_stage, next_event_date, user_notes), "
    "draft_outreach(opp_id, tone), generate_prep_and_bullets(opp_id), "
    "run_custom_search(query, location), create_search_schedule(label, query, location, interval_hours, source_mode), "
    "list_search_schedules(), toggle_search_schedule(schedule_id, enabled).\n"
    "Confirm-only tools (put in confirmation_required, never execute): "
    "set_source_type_paused(source_type, paused), remove_source(source_id), "
    "cleanup_inbox(), delete_search_schedule(schedule_id).\n"
    "ui_commands: highlight_opportunity(id, tab), switch_tab(tab), refresh_feed()."
)


def _record_stat(user_id: str, route_tier: str) -> None:
    bucket = _USER_STATS.setdefault(
        user_id,
        {"tier0_local": 0, "tier05_distilled": 0, "tier07_local_ml": 0, "tier0_cache": 0, "tier1_cloud": 0},
    )
    if route_tier in bucket:
        bucket[route_tier] += 1


def get_agent_stats(user_id: str) -> dict:
    bucket = _USER_STATS.get(
        user_id,
        {"tier0_local": 0, "tier05_distilled": 0, "tier07_local_ml": 0, "tier0_cache": 0, "tier1_cloud": 0},
    )
    t0 = bucket["tier0_local"]
    t05 = bucket["tier05_distilled"]
    t07 = bucket["tier07_local_ml"]
    tc = bucket["tier0_cache"]
    t1 = bucket["tier1_cloud"]
    total = t0 + t05 + t07 + tc + t1
    local_total = t0 + t05 + t07 + tc
    hit_rate = round((local_total / total) * 100, 1) if total > 0 else 0.0
    return {
        "tier0_local": t0,
        "tier05_distilled": t05,
        "tier07_local_ml": t07,
        "tier0_cache": tc,
        "tier1_cloud": t1,
        "total_turns": total,
        "local_hit_rate_pct": hit_rate,
        "est_tokens_saved": local_total * _EST_TOKENS_PER_LOCAL_TURN,
    }


def _compute_inbox_signature(db, user_id: str) -> str:
    try:
        rows = (
            db.table("opportunities")
            .select("id, status, created_at")
            .eq("user_id", user_id)
            .limit(100)
            .execute()
        ).data or []
        parts = sorted(f"{r.get('id')}:{r.get('status')}:{r.get('created_at') or ''}" for r in rows)
        raw = f"{len(rows)}|" + "|".join(parts)
        return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()[:16]
    except Exception:
        return "0"


def _cache_get(cache_key: tuple[str, str, str], now_ts: Optional[float] = None) -> Optional[dict]:
    now = now_ts if now_ts is not None else time.time()
    entry = _RESPONSE_CACHE.get(cache_key)
    if not entry:
        return None
    ts, val = entry
    if now - ts > _CACHE_TTL_S:
        _RESPONSE_CACHE.pop(cache_key, None)
        return None
    _RESPONSE_CACHE.move_to_end(cache_key)
    return dict(val)


def _cache_set(cache_key: tuple[str, str, str], value: dict, now_ts: Optional[float] = None) -> None:
    now = now_ts if now_ts is not None else time.time()
    _RESPONSE_CACHE[cache_key] = (now, dict(value))
    _RESPONSE_CACHE.move_to_end(cache_key)
    while len(_RESPONSE_CACHE) > _CACHE_MAX_ENTRIES:
        _RESPONSE_CACHE.popitem(last=False)


def _select_pruned_opportunities(db, user_id: str, clean_msg: str) -> tuple[list[dict], str]:
    """
    Intent-aware context pruning:
    - Config-only queries (sources/schedules/quiet hours/prefs): omit opportunities JSON entirely.
    - Single-company queries: include only matching company row(s) with fuller detail.
    - General queries: top 8 SQL-filtered summaries.
    """
    if _CONFIG_ONLY_RE.search(clean_msg) and not _JOB_TERMS_RE.search(clean_msg):
        return [], ""

    msg_low = clean_msg.lower()
    active_rows = (
        db.table("opportunities")
        .select("*")
        .eq("user_id", user_id)
        .in_("status", ["INBOX", "SAVED", "APPLIED"])
        .limit(100)
        .execute()
    ).data or []

    # Detect specific company mentions in the user's message
    company_matches = []
    for r in active_rows:
        comp = (r.get("company") or "").strip()
        if len(comp) >= 3 and re.search(rf"\b{re.escape(comp.lower())}\b", msg_low):
            company_matches.append({
                "id": r.get("id"),
                "title": r.get("title"),
                "company": comp,
                "match_score": int(r.get("match_score") or 0),
                "status": r.get("status") or "INBOX",
                "application_deadline": r.get("application_deadline"),
                "stipend_or_ctc": r.get("stipend_or_ctc"),
                "pros": r.get("pros"),
                "cons": r.get("cons"),
            })
    if company_matches:
        return company_matches[:3], f"Matched Opportunities:\n{json.dumps(company_matches[:3])}\n\n"

    # Default: top 8 SQL-filtered summaries
    top_opps_res = tools.get_top_opportunities(db, user_id, status="INBOX", limit=8)
    context_opps = top_opps_res["opportunities"]
    if not context_opps:
        context_opps = tools.get_top_opportunities(db, user_id, limit=8)["opportunities"]
    return context_opps, f"Top Opportunities (max 8):\n{json.dumps(context_opps)}\n\n"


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
            _record_stat(user_id, "tier0_local")
            tier0_res["message_id"] = _persist_turn(db, conv, user_id, clean_msg, tier0_res)
            return tier0_res

        # 1b. Tier-0.5 Distilled Cloud-to-Local Pattern Cache (0 LLM calls)
        tier05_res = distillation.match_distilled_route(db, user_id, clean_msg)
        if tier05_res is not None:
            tier05_res["conversation_id"] = conv.get("id")
            _record_stat(user_id, "tier05_distilled")
            tier05_res["message_id"] = _persist_turn(db, conv, user_id, clean_msg, tier05_res)
            return tier05_res

        # 1b2. Tier-0.7 Pure-Python TF-IDF Local Classifier (0 LLM calls, strict >= 0.82 gate)
        tier07_res = local_classifier.route_tier07_local_ml(db, user_id, clean_msg)
        if tier07_res is not None:
            tier07_res["conversation_id"] = conv.get("id")
            _record_stat(user_id, "tier07_local_ml")
            tier07_res["message_id"] = _persist_turn(db, conv, user_id, clean_msg, tier07_res)
            return tier07_res

        # 1c. Short-TTL Read-Only Response Cache (0 LLM calls, busts on inbox change)
        norm_cache_msg, _ = distillation.normalize_for_distillation(clean_msg)
        inbox_sig = _compute_inbox_signature(db, user_id)
        cache_key = (user_id, norm_cache_msg, inbox_sig)
        cached_reply = _cache_get(cache_key)
        if cached_reply is not None:
            cached_reply["conversation_id"] = conv.get("id")
            cached_reply["route_tier"] = "tier0_cache"
            cached_reply["handled_by"] = "tier0_cache"
            _record_stat(user_id, "tier0_cache")
            cached_reply["message_id"] = _persist_turn(db, conv, user_id, clean_msg, cached_reply)
            return cached_reply
    else:
        norm_cache_msg, _ = distillation.normalize_for_distillation(clean_msg)
        inbox_sig = _compute_inbox_signature(db, user_id)
        cache_key = (user_id, norm_cache_msg, inbox_sig)

    # 2. Per-user LLM rate limit (20 LLM turns/hour)
    if not check_llm_rate_limit(user_id):
        fallback = build_apply_first_fallback(db, user_id, note="Hourly AI chat limit reached — here's a quick SQL recommendation")
        fallback["conversation_id"] = conv.get("id")
        _record_stat(user_id, "tier0_local")
        fallback["message_id"] = _persist_turn(db, conv, user_id, clean_msg, fallback)
        return fallback

    # 3. Build compact, intent-pruned context
    prof_res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}
    resume_summary = services.extract_compact_resume_summary(profile)
    prefs = profile.get("form_preferences") or {}

    context_opps, opps_block = _select_pruned_opportunities(db, user_id, clean_msg)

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

    history_str = "\n".join(f"{m['role'].upper()}: {str(m['content'])[:260]}" for m in recent_msgs) or "None."
    memory_summary = (conv.get("memory_summary") or "").strip() or "None."

    system_prompt = (
        "You are Career Co-Pilot. Be concise, warm, and reference ONLY provided opportunities.\n"
        f"Profile: Batch={profile.get('graduation_batch') or '-'} | Roles={prefs.get('roles') or '-'} | "
        f"Loc={prefs.get('locations') or '-'} | Muted={profile.get('muted_keywords') or []}\n"
        f"Resume: {resume_summary[:500]}\n"
        f"Memory: {memory_summary}\n"
        f"Recent:\n{history_str}\n\n"
        f"{opps_block}"
        f"{_COMPACT_TOOLS_SPEC}\n\n"
        f"User: {clean_msg}"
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
    _record_stat(user_id, "tier1_cloud")

    # Cache only read-only, non-confirmation turns
    is_read_only = (
        not confirmation_required
        and all(t_name in _READ_ONLY_TOOLS for t_name, _ in executed_safe_calls)
    )
    if is_read_only:
        _cache_set(cache_key, result)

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
