"""
Zero-dependency pure-Python TF-IDF + L2-normalized centroid cosine similarity
intent classifier for Tier-0.7 local agent routing (< 2 MB RAM, < 5 ms inference).

Uses Python stdlib only: math, re, collections, json, time.
"""

from collections import Counter, defaultdict
import json
import math
import re
import time
from typing import Any, Optional

from agent import tools


_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "to", "of", "in", "on", "for",
    "with", "and", "or", "my", "me", "i", "you", "it", "this", "that", "please",
    "can", "could", "would", "should", "do", "does", "did", "have", "has", "be",
}

CONFIDENCE_THRESHOLD = 0.82
_MODEL_CACHE_TTL_S = 900  # 15 minutes
_SOFTMAX_TEMP = 0.05  # sharpens cosine gaps cleanly across 11 classes into calibrated probabilities

# Per-user cached classifier instances: user_id -> (built_at_ts, PurePythonTfidfClassifier)
_USER_MODEL_CACHE: dict[str, tuple[float, "PurePythonTfidfClassifier"]] = {}

# Curated seed dataset (~140 student phrasings across supported intents + open_ended_chat)
SEED_DATASET: list[tuple[str, str]] = [
    # --- recommend_apply_first ---
    ("which opportunity deserves my attention today", "recommend_apply_first"),
    ("what is the strongest opening in my feed", "recommend_apply_first"),
    ("recommend my best job right now", "recommend_apply_first"),
    ("pick the top role for me to submit", "recommend_apply_first"),
    ("where should i send my resume first", "recommend_apply_first"),
    ("tell me the highest priority application", "recommend_apply_first"),
    ("give me the best lead to prioritize", "recommend_apply_first"),
    ("which role fits my profile best today", "recommend_apply_first"),
    ("suggest my number one job match", "recommend_apply_first"),
    ("what single role should i tackle next", "recommend_apply_first"),
    ("highlight the best match on my board", "recommend_apply_first"),
    ("help me pick what to apply next", "recommend_apply_first"),
    ("best opening to focus on right now", "recommend_apply_first"),
    ("which listing has the best odds for me", "recommend_apply_first"),

    # --- run_custom_search ---
    ("discover backend openings in bengaluru", "run_custom_search"),
    ("hunt for python roles in hyderabad", "run_custom_search"),
    ("pull fresh software internships in pune", "run_custom_search"),
    ("browse remote react developer openings", "run_custom_search"),
    ("fetch new java fresher jobs in mumbai", "run_custom_search"),
    ("scout data science internships remote", "run_custom_search"),
    ("scan the web for golang roles in pune", "run_custom_search"),
    ("find me fresh ml internships in bangalore", "run_custom_search"),
    ("grab latest node js openings remote", "run_custom_search"),
    ("get new fullstack jobs in noida", "run_custom_search"),
    ("check online for devops intern roles in pune", "run_custom_search"),
    ("look up fresher sde jobs in chennai", "run_custom_search"),
    ("search the internet for cloud internships", "run_custom_search"),

    # --- update_muted_keywords ---
    ("never show roles with night shift", "update_muted_keywords"),
    ("exclude listings mentioning unpaid", "update_muted_keywords"),
    ("avoid postings that mention bond", "update_muted_keywords"),
    ("keep away service agreement openings", "update_muted_keywords"),
    ("skip jobs requiring relocation", "update_muted_keywords"),
    ("do not include commission only jobs", "update_muted_keywords"),
    ("filter out walk in drive postings", "update_muted_keywords"),
    ("stop showing bpo or sales roles", "update_muted_keywords"),
    ("exclude telecaller vacancies from feed", "update_muted_keywords"),
    ("avoid unpaid internship listings", "update_muted_keywords"),
    ("ban keyword bond from my alerts", "update_muted_keywords"),
    ("ignore listings containing night shift", "update_muted_keywords"),

    # --- set_quiet_hours ---
    ("pause telegram notifications while i sleep", "set_quiet_hours"),
    ("keep alerts silent overnight", "set_quiet_hours"),
    ("do not disturb me during bedtime", "set_quiet_hours"),
    ("silence bot pings late at night", "set_quiet_hours"),
    ("hold overnight alerts until morning", "set_quiet_hours"),
    ("quiet mode for telegram overnight", "set_quiet_hours"),
    ("stop late night job notifications", "set_quiet_hours"),
    ("snooze pings while sleeping", "set_quiet_hours"),
    ("mute telegram alerts during sleep hours", "set_quiet_hours"),
    ("no bedtime notifications please", "set_quiet_hours"),
    ("enable overnight silent window", "set_quiet_hours"),
    ("sleep mode for alerts", "set_quiet_hours"),

    # --- list_sources ---
    ("which career boards am i following", "list_sources"),
    ("what feeds are connected right now", "list_sources"),
    ("show all tracked channels and websites", "list_sources"),
    ("display my active job sources", "list_sources"),
    ("give me a list of monitored boards", "list_sources"),
    ("what telegram channels are hooked up", "list_sources"),
    ("show connected ats boards", "list_sources"),
    ("view my watchlist sources", "list_sources"),
    ("which companies am i tracking", "list_sources"),
    ("list all monitored career pages", "list_sources"),
    ("are any of my sources paused", "list_sources"),
    ("check health of my job feeds", "list_sources"),

    # --- list_search_schedules ---
    ("what automated searches are running", "list_search_schedules"),
    ("show my recurring web hunts", "list_search_schedules"),
    ("view active cron job searches", "list_search_schedules"),
    ("display my daily search tasks", "list_search_schedules"),
    ("which searches are scheduled right now", "list_search_schedules"),
    ("list all periodic web searches", "list_search_schedules"),
    ("show scheduled autonomous searches", "list_search_schedules"),
    ("check my saved search timers", "list_search_schedules"),
    ("am i running any daily searches", "list_search_schedules"),
    ("view my scheduled job scans", "list_search_schedules"),

    # --- update_preferences ---
    ("update my graduation year preference", "update_preferences"),
    ("raise my alert threshold score", "update_preferences"),
    ("lower the minimum match percentage", "update_preferences"),
    ("adjust my minimum score setting", "update_preferences"),
    ("modify my passing batch year", "update_preferences"),
    ("change minimum alert score threshold", "update_preferences"),
    ("only ping me for higher match scores", "update_preferences"),
    ("tune my alert score cutoff", "update_preferences"),
    ("set higher match score filter", "update_preferences"),
    ("update target batch setting", "update_preferences"),

    # --- get_inbox_stats ---
    ("how many leads are sitting in my dashboard", "get_inbox_stats"),
    ("give me a summary count of my applications", "get_inbox_stats"),
    ("breakdown of inbox saved and applied", "get_inbox_stats"),
    ("show my job hunt numbers", "get_inbox_stats"),
    ("how is my application pipeline looking", "get_inbox_stats"),
    ("quick count of active opportunities", "get_inbox_stats"),
    ("how many high match leads do i have", "get_inbox_stats"),
    ("dashboard counts summary please", "get_inbox_stats"),
    ("pipeline status counts", "get_inbox_stats"),
    ("stats for my job tracker", "get_inbox_stats"),
    ("how many jobs saved vs applied", "get_inbox_stats"),
    ("give me tracker overview numbers", "get_inbox_stats"),

    # --- cleanup_inbox (confirmation-gated!) ---
    ("declutter expired listings from my feed", "cleanup_inbox"),
    ("sweep out old low score roles", "cleanup_inbox"),
    ("tidy up stale inbox entries", "cleanup_inbox"),
    ("purge weak matches and expired jobs", "cleanup_inbox"),
    ("remove outdated low match postings", "cleanup_inbox"),
    ("clear out junk leads from inbox", "cleanup_inbox"),
    ("archive all low scoring old leads", "cleanup_inbox"),
    ("clean old irrelevant roles out", "cleanup_inbox"),
    ("tidy my inbox by archiving expired", "cleanup_inbox"),
    ("get rid of expired opportunities", "cleanup_inbox"),

    # --- set_source_type_paused (confirmation-gated!) ---
    ("stop monitoring telegram channels for now", "set_source_type_paused"),
    ("halt all telegram scraping temporarily", "set_source_type_paused"),
    ("turn off telegram feeds completely", "set_source_type_paused"),
    ("disable all ats board polling", "set_source_type_paused"),
    ("suspend telegram source ingestion", "set_source_type_paused"),
    ("stop polling ats career boards", "set_source_type_paused"),
    ("temporarily pause every telegram channel", "set_source_type_paused"),
    ("freeze all telegram sources", "set_source_type_paused"),
    ("pause every ats feed", "set_source_type_paused"),
    ("shut off web scraping sources", "set_source_type_paused"),

    # --- open_ended_chat (negative class — escalate to Cloud AI!) ---
    ("compare razorpay vs phonepe for my backend resume", "open_ended_chat"),
    ("why is my match score low for this role", "open_ended_chat"),
    ("help me prepare for system design interviews", "open_ended_chat"),
    ("how should i answer tell me about yourself", "open_ended_chat"),
    ("explain microservices vs monolith simply", "open_ended_chat"),
    ("review my career roadmap for the next 6 months", "open_ended_chat"),
    ("what projects should i build to stand out", "open_ended_chat"),
    ("is fintech or saas better for a fresher", "open_ended_chat"),
    ("how do i negotiate a higher stipend", "open_ended_chat"),
    ("what dsa topics matter most for product companies", "open_ended_chat"),
    ("compare these two companies culture and growth", "open_ended_chat"),
    ("why did i get rejected after the online assessment", "open_ended_chat"),
    ("give me feedback on my interview preparation plan", "open_ended_chat"),
    ("should i focus on java backend or python ml", "open_ended_chat"),
    ("write a study schedule for gate and placements", "open_ended_chat"),
    ("what questions should i ask the hiring manager", "open_ended_chat"),
    ("explain time complexity of quicksort vs mergesort", "open_ended_chat"),
    ("how can i improve my cold email response rate", "open_ended_chat"),
]

_DESTRUCTIVE_LABELS = {
    "cleanup_inbox",
    "set_source_type_paused",
    "remove_source",
    "delete_search_schedule",
}

_CITY_WORDS = {
    "pune", "mumbai", "bengaluru", "bangalore", "hyderabad", "chennai",
    "delhi", "noida", "gurgaon", "gurugram", "kolkata", "remote", "wfh", "india",
}

_COMMON_MUTE_TERMS = (
    "service agreement",
    "night shift",
    "commission only",
    "walk in",
    "telecaller",
    "bond",
    "unpaid",
    "relocation",
    "bpo",
    "sales",
)


def _tokenize(text: str) -> list[str]:
    """Unigram + bigram tokenizer (lowercased, lightweight stopword removal)."""
    raw_tokens = [t for t in _TOKEN_RE.findall((text or "").lower()) if len(t) > 1 and t not in _STOPWORDS]
    if not raw_tokens:
        raw_tokens = _TOKEN_RE.findall((text or "").lower())
    bigrams = [f"{raw_tokens[i]}_{raw_tokens[i + 1]}" for i in range(len(raw_tokens) - 1)]
    return raw_tokens + bigrams


class PurePythonTfidfClassifier:
    """Tiny TF-IDF + L2-normalized centroid cosine classifier with softmax calibration."""

    def __init__(self) -> None:
        self.idf: dict[str, float] = {}
        self.centroids: dict[str, dict[str, float]] = {}
        self.doc_count: int = 0

    def fit(self, samples: list[tuple[str, str]]) -> "PurePythonTfidfClassifier":
        if not samples:
            return self
        self.doc_count = len(samples)
        df: Counter[str] = Counter()
        tokenized_docs: list[tuple[list[str], str]] = []

        for text, label in samples:
            toks = _tokenize(text)
            if not toks:
                continue
            tokenized_docs.append((toks, label))
            for tok in set(toks):
                df[tok] += 1

        n = max(1, len(tokenized_docs))
        self.idf = {tok: math.log((n + 1.0) / (freq + 1.0)) + 1.0 for tok, freq in df.items()}

        # Accumulate normalized TF-IDF vectors per class, then L2-normalize centroids
        class_sums: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        for toks, label in tokenized_docs:
            vec = self._vectorize_tokens(toks)
            cs = class_sums[label]
            for tok, w in vec.items():
                cs[tok] += w

        self.centroids = {}
        for label, sums in class_sums.items():
            norm = math.sqrt(sum(v * v for v in sums.values())) or 1.0
            self.centroids[label] = {tok: round(v / norm, 6) for tok, v in sums.items()}
        return self

    def _vectorize_tokens(self, toks: list[str]) -> dict[str, float]:
        tf = Counter(toks)
        vec: dict[str, float] = {}
        for tok, cnt in tf.items():
            idf_w = self.idf.get(tok)
            if idf_w is None:
                continue
            vec[tok] = (1.0 + math.log(cnt)) * idf_w
        norm = math.sqrt(sum(v * v for v in vec.values()))
        if norm > 0:
            for tok in vec:
                vec[tok] /= norm
        return vec

    def predict(self, text: str) -> tuple[str, float]:
        if not self.centroids or not text:
            return "open_ended_chat", 0.0
        vec = self._vectorize_tokens(_tokenize(text))
        if not vec:
            return "open_ended_chat", 0.0

        scores: dict[str, float] = {}
        for label, centroid in self.centroids.items():
            sim = sum(w * centroid.get(tok, 0.0) for tok, w in vec.items())
            scores[label] = sim

        # Temperature-scaled softmax across class cosine similarities
        max_sim = max(scores.values())
        exps = {lbl: math.exp((s - max_sim) / _SOFTMAX_TEMP) for lbl, s in scores.items()}
        denom = sum(exps.values()) or 1.0
        best_label = max(scores, key=lambda k: scores[k])
        confidence = round(exps[best_label] / denom, 4)

        # Extra safety: if top cosine similarity is very weak, treat as uncertain
        if max_sim < 0.16:
            return "open_ended_chat", min(confidence, 0.4)
        return best_label, confidence

    def to_json(self) -> str:
        return json.dumps({
            "doc_count": self.doc_count,
            "idf": {k: round(v, 6) for k, v in self.idf.items()},
            "centroids": self.centroids,
        })

    @classmethod
    def from_json(cls, payload: str) -> "PurePythonTfidfClassifier":
        data = json.loads(payload)
        obj = cls()
        obj.doc_count = int(data.get("doc_count") or 0)
        obj.idf = {str(k): float(v) for k, v in (data.get("idf") or {}).items()}
        obj.centroids = {
            str(lbl): {str(tok): float(w) for tok, w in vec.items()}
            for lbl, vec in (data.get("centroids") or {}).items()
        }
        return obj


def invalidate_user_classifier(user_id: str) -> None:
    """Invalidates cached classifier for a user (called on POST /agent/feedback)."""
    _USER_MODEL_CACHE.pop(user_id, None)


def get_user_classifier(db, user_id: str, now_ts: Optional[float] = None) -> PurePythonTfidfClassifier:
    """Returns a cached per-user classifier augmented with promoted agent_routing_examples."""
    now = now_ts if now_ts is not None else time.time()
    cached = _USER_MODEL_CACHE.get(user_id)
    if cached and (now - cached[0]) <= _MODEL_CACHE_TTL_S:
        return cached[1]

    samples = list(SEED_DATASET)
    try:
        rows = (
            db.table("agent_routing_examples")
            .select("normalized_text, intent_label, user_feedback")
            .eq("user_id", user_id)
            .eq("promoted_to_local", True)
            .execute()
        ).data or []
        for r in rows:
            if int(r.get("user_feedback") or 0) < 0:
                continue
            txt = (r.get("normalized_text") or "").strip()
            lbl = (r.get("intent_label") or "").strip()
            if txt and lbl:
                # Give user-promoted patterns slightly higher representation
                samples.append((txt, lbl))
                samples.append((txt, lbl))
    except Exception as e:
        print(f"[Local Classifier Load Warning] {e}")

    clf = PurePythonTfidfClassifier().fit(samples)
    _USER_MODEL_CACHE[user_id] = (now, clf)
    return clf


def _extract_slots_for_intent(intent: str, text: str) -> Optional[dict[str, Any]]:
    """Extracts required slots for the predicted intent; returns None if missing."""
    low = (text or "").lower().strip()

    if intent == "update_muted_keywords":
        for term in _COMMON_MUTE_TERMS:
            if term in low:
                return {"add": [term]}
        m_kw = re.search(r"\b(?:mentioning|containing|with|keyword|word)\s+([a-z0-9:_-]{2,30})\b", low)
        if m_kw:
            return {"add": [m_kw.group(1)]}
        return None

    if intent == "run_custom_search":
        cleaned = re.sub(
            r"^\s*(?:discover|hunt\s+for|pull|browse|fetch|scout|scan\s+the\s+web\s+for|find\s+me|grab|get|check\s+online\s+for|look\s+up|search\s+the\s+internet\s+for)\s+",
            "",
            low,
        ).strip()
        loc = ""
        m_in = re.search(r"\s+in\s+([a-z][a-z\s]{1,24})$", cleaned)
        if m_in:
            loc = m_in.group(1).strip()
            cleaned = cleaned[: m_in.start()].strip()
        else:
            words = cleaned.split()
            if words and words[-1] in _CITY_WORDS:
                loc = words[-1]
                cleaned = " ".join(words[:-1]).strip()
        cleaned = re.sub(r"^(?:fresh|new|latest|some)\s+", "", cleaned).strip()
        if len(cleaned) < 3:
            return None
        return {"query": cleaned, "location": loc}

    if intent == "update_preferences":
        m_score = re.search(r"\b(\d{2,3})\b", low)
        m_batch = re.search(r"\b(20\d{2})\b", low)
        slots: dict[str, Any] = {}
        if m_batch:
            slots["graduation_batch"] = m_batch.group(1)
        elif m_score:
            val = int(m_score.group(1))
            if 0 <= val <= 100:
                slots["min_alert_score"] = val
        return slots if slots else None

    if intent == "set_quiet_hours":
        if any(w in low for w in ("disable", "off", "turn off", "stop quiet")):
            return {"enabled": False, "start": "23:00", "end": "07:00"}
        return {"enabled": True, "start": "23:00", "end": "07:00"}

    if intent == "set_source_type_paused":
        src_type = "TELEGRAM"
        if "ats" in low:
            src_type = "ATS"
        elif "web" in low:
            src_type = "WEB"
        return {"source_type": src_type, "paused": True}

    return {}


def route_tier07_local_ml(
    db,
    user_id: str,
    message: str,
    threshold: float = CONFIDENCE_THRESHOLD,
) -> Optional[dict]:
    """
    Tier-0.7 Pure-Python TF-IDF Classifier router.
    Executes locally ONLY if confidence >= threshold, label != 'open_ended_chat',
    and all required slots are cleanly extracted.
    Destructive intents ALWAYS return confirmation_required.
    """
    clean = (message or "").strip()
    if not clean:
        return None

    clf = get_user_classifier(db, user_id)
    label, confidence = clf.predict(clean)

    if label == "open_ended_chat" or confidence < threshold:
        return None

    slots = _extract_slots_for_intent(label, clean)
    if slots is None:
        return None

    # Destructive safety guard: never execute silently!
    if label in _DESTRUCTIVE_LABELS:
        if label == "cleanup_inbox":
            return {
                "reply": "Please confirm before I archive expired and low-match leads from your Inbox.",
                "actions_taken": [],
                "ui_commands": [],
                "opportunities_referenced": [],
                "suggested_actions": [],
                "confirmation_required": {
                    "action": "cleanup_inbox",
                    "params": {},
                    "title": "Clean up your Inbox?",
                    "description": "Archives Inbox items past their deadline or below your minimum match score.",
                },
                "handled_by": "tier07_local_ml",
                "route_tier": "tier07_local_ml",
                "ml_confidence": confidence,
            }
        if label == "set_source_type_paused":
            st = slots.get("source_type", "TELEGRAM")
            return {
                "reply": f"Please confirm if you want me to pause all **{st}** sources.",
                "actions_taken": [],
                "ui_commands": [],
                "opportunities_referenced": [],
                "suggested_actions": [],
                "confirmation_required": {
                    "action": "set_source_type_paused",
                    "params": {"source_type": st, "paused": True},
                    "title": f"Pause all {st} sources?",
                    "description": f"Stops syncing every {st} source until you resume them.",
                },
                "handled_by": "tier07_local_ml",
                "route_tier": "tier07_local_ml",
                "ml_confidence": confidence,
            }
        return None

    if label == "get_inbox_stats":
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
            "suggested_actions": [],
            "confirmation_required": None,
            "handled_by": "tier07_local_ml",
            "route_tier": "tier07_local_ml",
            "ml_confidence": confidence,
        }

    if label not in tools.ALLOWED_TOOLS:
        return None

    try:
        t_res = tools.execute_safe_tool(db, user_id, label, slots)
    except Exception as e:
        print(f"[Tier-0.7 Exec Error] {label}: {e}")
        return None

    badge = t_res.get("action_badge") or f"Completed {label.replace('_', ' ')}"
    opps = t_res.get("opportunities") or []
    sources = t_res.get("sources")
    scheds = t_res.get("schedules")

    if opps:
        lines = [f"{badge}:"]
        for idx, o in enumerate(opps[:3], 1):
            lines.append(f"{idx}. **{o.get('title')}** at **{o.get('company')}** ({o.get('match_score', 0)}/100)")
        reply = "\n".join(lines)
    elif isinstance(sources, list):
        reply = (
            "You're tracking:\n" + "\n".join(f"- **{s['name']}** (`{s['type']}`)" for s in sources[:10])
            if sources
            else "You don't have any sources saved yet."
        )
    elif isinstance(scheds, list):
        reply = (
            "Your schedules:\n" + "\n".join(f"- **{s['label']}** (every {s.get('interval_hours', 24)}h)" for s in scheds[:10])
            if scheds
            else "You don't have any search schedules yet."
        )
    else:
        reply = f"Done — {badge}."

    return {
        "reply": reply,
        "actions_taken": [badge],
        "ui_commands": t_res.get("ui_commands") or [],
        "opportunities_referenced": opps[:3],
        "suggested_actions": t_res.get("suggested_actions") or [],
        "confirmation_required": None,
        "handled_by": "tier07_local_ml",
        "route_tier": "tier07_local_ml",
        "ml_confidence": confidence,
    }
