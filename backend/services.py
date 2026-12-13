import os
import re
import json
import time
import html
import hashlib
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
import httpx
from datetime import datetime, timezone
from typing import Optional
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.prompts import PromptTemplate
from pydantic import BaseModel, Field
from models import OpportunityEvaluation, ProfileSynthesis, OpportunityEvaluations, PrepAnalysis
from tenacity import retry, stop_after_attempt, wait_fixed, retry_if_exception
from google.api_core.exceptions import ResourceExhausted, ServiceUnavailable
from langchain_google_genai.chat_models import GoogleAPIError
from langchain_groq import ChatGroq
import groq
from groq import Groq

_GEMINI_COOLDOWN_UNTIL: float = 0.0


def _get_gemini_llm(temperature: float = 0.1) -> ChatGoogleGenerativeAI:
    """Returns ChatGoogleGenerativeAI(max_retries=0, timeout=10) or raises immediately if in cooldown."""
    if time.time() < _GEMINI_COOLDOWN_UNTIL:
        raise RuntimeError("Gemini in cooldown — routing directly to Groq/OpenRouter")
    return ChatGoogleGenerativeAI(
        model="gemini-3.6-flash",
        google_api_key=os.environ.get("GEMINI_API_KEY"),
        temperature=temperature,
        timeout=10.0,
        max_retries=0,
    )


def _handle_gemini_error(err: Exception) -> None:
    """Trips a 30-minute Gemini circuit breaker on 429/504/quota/deadline errors so fallbacks are instant."""
    global _GEMINI_COOLDOWN_UNTIL
    msg = str(err).lower()
    if any(k in msg for k in ("429", "resource_exhausted", "quota", "rate", "504", "deadline_exceeded", "503", "unavailable", "timed out")):
        _GEMINI_COOLDOWN_UNTIL = time.time() + 1800
        print(f"[Circuit Breaker] Gemini error ({type(err).__name__}) — routing directly to Groq/OpenRouter for 30m.")


def _call_groq_structured(prompt_text: str, schema_cls: type[BaseModel], temperature: float = 0.2):
    """Calls Groq using json_mode (avoids tool_use_failed 400s on openai/gpt-oss-120b)."""
    groq_key = os.getenv("GROQ_API_KEY")
    if not groq_key:
        raise RuntimeError("GROQ_API_KEY not configured")
    schema_json = json.dumps(schema_cls.model_json_schema())
    json_prompt = (
        f"{prompt_text}\n\n"
        f"Respond with a valid JSON object matching this schema:\n{schema_json}"
    )
    groq_llm = ChatGroq(
        model="openai/gpt-oss-120b",
        api_key=groq_key,
        temperature=temperature,
        max_tokens=2048,
        timeout=15.0,
        max_retries=0,
    )
    return groq_llm.with_structured_output(schema_cls, method="json_mode").invoke(json_prompt)


def should_retry_exception(exception):
    return isinstance(exception, (ResourceExhausted, ServiceUnavailable, GoogleAPIError))

def synthesize_directive(preferences: dict, resume: str) -> dict:
    prompt = PromptTemplate.from_template("""
    You are an AI Persona Compiler. Synthesize the following user preferences and resume into a concise summary and a strict AI Filter Directive.
    
    User Preferences:
    {preferences}
    
    Resume Text:
    {resume}
    
    Output a structured object with two fields, formatted explicitly with Markdown and clean newlines (\\n\\n):
    
    1. 'summary': A JSON array of exactly 3 strings representing the user's career profile paragraphs (e.g., ["**Professional Overview**\\n<text>", "**Target Roles & Locations**\\n<text>", "**Proactive Exam & Public Sector Tracking**\\n<text>"]).
    
    2. 'directive': A strict, robust filtering directive outlining exactly how another AI should score and flag opportunities for this user. You MUST generate exactly 6 explicit numbered rules separated by double newlines (\\n\\n):
       1. **Role Alignment:** (Hard rejection of non-software/DevOps/user-targeted roles)
       2. **Geographic & Work Mode Constraints:** (Location boundaries based on user preferences)
       3. **Tech Stack Requirements:** (Specific language & framework scoring)
       4. **Availability & Schedule Fit:** (Study blocks & education balance)
       5. **Career Stage:** (Strictly 0-2 years / Intern / Entry-level; reject Senior roles unless requested)
       6. **Proactive Exam & Government Tracking:** (Actively detect, score, and flag official notifications, registration windows, and application deadlines for target exams. Strongly boost technical vacancies, IT officer posts, and engineering roles from government, PSU, and public sector portals that align with the user's technical background.)
    """)
    
    msgs = prompt.format_prompt(preferences=str(preferences), resume=resume).to_messages()
    try:
        llm = _get_gemini_llm(temperature=0.2)
        structured_llm = llm.with_structured_output(ProfileSynthesis)
        result = structured_llm.invoke(msgs)
        return result.model_dump()
    except Exception as gemini_err:
        _handle_gemini_error(gemini_err)
        formatted_prompt = prompt.format(preferences=str(preferences), resume=resume)
        if os.getenv("GROQ_API_KEY"):
            try:
                return _call_groq_structured(formatted_prompt, ProfileSynthesis, temperature=0.2).model_dump()
            except Exception as ge:
                print(f"[Synthesize] Groq failed: {ge}")
        if os.getenv("OPENROUTER_API_KEY"):
            return _call_openrouter_structured(formatted_prompt, ProfileSynthesis, temperature=0.2).model_dump()
        raise gemini_err

def refine_directive(current_summary: list, current_directive: str, feedback: str) -> dict:
    prompt = PromptTemplate.from_template("""
    You are an AI Persona Compiler. Based on the user's new feedback, refine their current profile summary and AI filter directive.
    
    Current Summary: {summary}
    Current Directive: {directive}
    
    User Feedback/Adjustment: {feedback}
    
    Update both the summary and the directive to incorporate the user's feedback. Make sure the directive remains strict.
    CRITICAL: Preserve and adapt any proactive exam and government tracking instructions from the current directive when generating the new one.
    
    FORMATTING RULES (Strictly enforce Markdown and clean newlines \\n\\n):
    - Summary MUST be a JSON array of exactly 3 strings (e.g., ["**Professional Overview**\\n...", "**Target Roles...**\\n...", "**Proactive Exam...**\\n..."]).
    - Directive MUST be exactly 6 numbered rules separated by double newlines (\\n\\n):
      1. **Role Alignment:**
      2. **Geographic & Work Mode Constraints:**
      3. **Tech Stack Requirements:**
      4. **Availability & Schedule Fit:**
      5. **Career Stage:**
      6. **Proactive Exam & Government Tracking:**
    """)
    
    msgs = prompt.format_prompt(summary=current_summary, directive=current_directive, feedback=feedback).to_messages()
    try:
        llm = _get_gemini_llm(temperature=0.2)
        structured_llm = llm.with_structured_output(ProfileSynthesis)
        result = structured_llm.invoke(msgs)
        return result.model_dump()
    except Exception as gemini_err:
        _handle_gemini_error(gemini_err)
        formatted_prompt = prompt.format(summary=current_summary, directive=current_directive, feedback=feedback)
        if os.getenv("GROQ_API_KEY"):
            try:
                return _call_groq_structured(formatted_prompt, ProfileSynthesis, temperature=0.2).model_dump()
            except Exception as ge:
                print(f"[Refine] Groq failed: {ge}")
        if os.getenv("OPENROUTER_API_KEY"):
            return _call_openrouter_structured(formatted_prompt, ProfileSynthesis, temperature=0.2).model_dump()
        raise gemini_err

SCAM_FEE_PATTERNS = [
    r'registration\s+fee\s+for\s+(job|internship|interview|offer)',
    r'training\s*-?\s*cum\s*-?\s*internship',
    r'training\s+fee',
    r'security\s+deposit',
    r'refundable\s+deposit',
    r'buy\s+certificate',
    r'guaranteed\s+placement\s+for',
    r'pay\s+(?:rs\.?|inr|₹)\s*\d+',
]
SCAM_FEE_REGEX = re.compile('|'.join(SCAM_FEE_PATTERNS), re.IGNORECASE)

OFFICIAL_EXAM_DOMAINS = (
    '.gov.in', '.nic.in', '.ac.in', '.edu.in', 'tcs.com', 'gate20', 'iit',
    'isro.gov.in', 'drdo.gov.in', 'barc.gov.in', 'nielit.gov.in', 'sih.gov.in'
)

def parse_iso_date_safe(val: Optional[str]) -> Optional[str]:
    """Safely parses LLM-extracted date strings into UTC ISO timestamps, returning None on invalid inputs."""
    if not val or not isinstance(val, str):
        return None
    cleaned = val.strip()
    if not cleaned or cleaned.lower() in ('null', 'none', 'n/a', 'na', 'tbd', 'unknown'):
        return None
    try:
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', cleaned):
            dt = datetime.strptime(cleaned, '%Y-%m-%d').replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
            return dt.isoformat()
        dt = datetime.fromisoformat(cleaned.replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except Exception:
        pass
    for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%d %b %Y', '%d %B %Y', '%b %d, %Y', '%B %d, %Y'):
        try:
            dt = datetime.strptime(cleaned, fmt).replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
            return dt.isoformat()
        except Exception:
            continue
    return None


def is_expired_deadline(deadline_iso: Optional[str], now_utc: Optional[datetime] = None) -> bool:
    """Returns True if application_deadline is strictly in the past (< today UTC)."""
    if not deadline_iso:
        return False
    try:
        dt = datetime.fromisoformat(str(deadline_iso).replace('Z', '+00:00'))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref = now_utc or datetime.now(timezone.utc)
        return dt < ref
    except Exception:
        return False


_NOISE_WORDS_REGEX = re.compile(
    r'\b(india|pvt\.?|ltd\.?|limited|inc\.?|llc|corp\.?|technologies|solutions|services|'
    r'202[4-9]|batch|off-?campus|drive|recruitment|hiring)\b',
    re.IGNORECASE,
)


def normalize_company_title(text: str) -> str:
    """Normalizes company or title strings for cross-source fuzzy deduplication."""
    if not text:
        return ""
    cleaned = _NOISE_WORDS_REGEX.sub(' ', text.lower())
    cleaned = re.sub(r'[^a-z0-9]+', ' ', cleaned)
    return " ".join(cleaned.split())


_TRACKING_PARAM_EXACT = {"ref", "fbclid", "gclid", "source", "trk", "gh_src", "lever-source"}

_BLOCKED_APPLY_DOMAINS = {
    "chatgpt.com",
    "chat.openai.com",
    "mail.google.com",
    "en.wikipedia.org",
    "wikipedia.org",
    "instagram.com",
    "www.instagram.com",
    "barc.com",
    "www.barc.com",
    "mybarc.ucsb.edu",
    "udemy.com",
    "www.udemy.com",
    "youtube.com",
    "www.youtube.com",
}

_OFFICIAL_EXAM_HOST_SUFFIXES = (
    ".gov.in",
    ".nic.in",
    ".ac.in",
    "barcocesexam.in",
    "nielit.in",
    "tcs.com",
    "tcsion.com",
    "iitm.ac.in",
)


def sanitize_and_validate_apply_url(url: Optional[str], category: Optional[str] = None) -> Optional[str]:
    """
    Repairs common truncated URL prefixes (ttps://, tps://, ps://) and rejects
    garbage strings, non-http schemes, and hallucinated/non-job domains.
    For Exam category, enforces Indian official domain allowlist & rejects jp-ja.
    """
    raw = (url or "").strip().strip(".,;\"'")
    if not raw or " " in raw or "\n" in raw or "\r" in raw:
        return None

    low = raw.lower()
    # Auto-repair truncated scheme prefixes caused by regex slicing in Telegram posts
    if low.startswith("ttps://"):
        raw = "h" + raw
    elif low.startswith("tps://"):
        raw = "ht" + raw
    elif low.startswith("ps://"):
        raw = "htt" + raw
    elif low.startswith("s://"):
        raw = "http" + raw
    elif low.startswith(("bit.ly/", "tinyurl.com/", "rebrand.ly/", "internshala.com/", "devpost.com/")):
        raw = "https://" + raw
    elif low.startswith("."):
        return None

    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc or "." not in parsed.netloc:
        return None

    host = parsed.netloc.lower()
    if host in _BLOCKED_APPLY_DOMAINS or any(host.endswith("." + d) for d in _BLOCKED_APPLY_DOMAINS):
        return None

    if (category or "").strip().lower() == "exam":
        path_low = parsed.path.lower()
        if "/jp-ja" in path_low or host == "ucsb.edu" or host.endswith(".ucsb.edu"):
            return None
        if not any(host == suf or host.endswith(suf) for suf in _OFFICIAL_EXAM_HOST_SUFFIXES):
            return None

    return normalize_canonical_url(raw)


_EXAM_FAMILIES = (
    ("drdo rac/ceptam", ("drdo", "rac", "ceptam")),
    ("isro icrb", ("isro", "icrb")),
    ("barc oces", ("barc", "oces")),
    ("tcs nqt/codevita", ("tcs nqt", "codevita", "nqt")),
    ("gate", ("gate 2026", "gate 2027", "gate exam")),
    ("nielit", ("nielit",)),
)


def canonical_exam_family(title: str) -> Optional[str]:
    """Maps duplicate exam notifications to a single canonical exam family key."""
    low = (title or "").lower()
    for family, keywords in _EXAM_FAMILIES:
        if any(k in low for k in keywords):
            return family
    return None


def normalize_canonical_url(url: Optional[str]) -> str:
    """Lowercases scheme/host, strips tracking query params and trailing slashes."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return raw.rstrip("/")

    filtered_qs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAM_EXACT
    ]
    clean_path = parsed.path.rstrip("/")
    return urlunparse((
        parsed.scheme.lower(),
        parsed.netloc.lower(),
        clean_path,
        parsed.params,
        urlencode(filtered_qs, doseq=True),
        "",
    ))


def is_fuzzy_duplicate(db, user_id: str, title: str, company: str, apply_url: Optional[str] = None) -> bool:
    """Checks exact/canonical apply_url, exact (title, company), and normalized fuzzy (title, company)."""
    if apply_url:
        norm_url = normalize_canonical_url(apply_url)
        existing_url = db.table('opportunities').select('id').eq('user_id', user_id).eq('apply_url', norm_url).execute()
        if existing_url.data:
            return True
        if norm_url != apply_url:
            existing_raw = db.table('opportunities').select('id').eq('user_id', user_id).eq('apply_url', apply_url).execute()
            if existing_raw.data:
                return True

    existing_tc = db.table('opportunities').select('id').eq('user_id', user_id).eq('title', title).eq('company', company).execute()
    if existing_tc.data:
        return True

    norm_t = normalize_company_title(title)
    norm_c = normalize_company_title(company)
    if not norm_t or not norm_c:
        return False

    recent = (
        db.table('opportunities')
        .select('title, company')
        .eq('user_id', user_id)
        .order('created_at', desc=True)
        .limit(200)
        .execute()
    )
    for row in (recent.data or []):
        if normalize_company_title(row.get('title') or '') == norm_t and normalize_company_title(row.get('company') or '') == norm_c:
            return True
    return False


_RESUME_SUMMARY_CACHE: dict[str, str] = {}


def extract_compact_resume_summary(profile: dict) -> str:
    """
    Returns a token-safe (~150-word / <= 900 char) core skills & projects summary
    derived and cached from raw_resume_text so scoring reflects real resume fit.
    """
    raw_resume = (profile.get('raw_resume_text') or profile.get('resume_text') or '').strip()
    if not raw_resume:
        return "No resume uploaded."

    uid = str(profile.get('user_id') or 'anon')
    digest = hashlib.sha256(raw_resume.encode('utf-8', errors='ignore')).hexdigest()[:16]
    cache_key = f"{uid}:{digest}"
    if cache_key in _RESUME_SUMMARY_CACHE:
        return _RESUME_SUMMARY_CACHE[cache_key]

    # Prioritize lines containing skills, projects, languages, or frameworks; keep <= 150 words
    priority_lines = []
    other_lines = []
    skill_hint = re.compile(r'(skill|project|python|java|react|next|sql|ml|ai|intern|docker|aws|git|fastapi|node|c\+\+|typescript)', re.IGNORECASE)
    for line in raw_resume.splitlines():
        s = " ".join(line.split())
        if len(s) < 4:
            continue
        if skill_hint.search(s):
            priority_lines.append(s)
        else:
            other_lines.append(s)

    combined = " | ".join(priority_lines + other_lines)
    words = combined.split()[:145]
    summary = " ".join(words)[:900]
    if len(_RESUME_SUMMARY_CACHE) > 100:
        _RESUME_SUMMARY_CACHE.clear()
    _RESUME_SUMMARY_CACHE[cache_key] = summary
    return summary


def prepare_resume_tracks(tracks: Optional[list]) -> list[dict]:
    """Caps at 3 resume tracks and pre-computes <= 150-word compact summaries for each."""
    prepared = []
    for idx, t in enumerate((tracks or [])[:3]):
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or f"Track {idx + 1}").strip()[:60]
        text = str(t.get("text") or "").strip()
        if not name and not text:
            continue
        track_id = str(t.get("id") or f"track-{idx + 1}").strip()
        summary = extract_compact_resume_summary({"user_id": f"track:{track_id}", "raw_resume_text": text})
        prepared.append({
            "id": track_id,
            "name": name,
            "text": text,
            "summary": summary,
        })
    return prepared

def apply_student_eligibility_and_scam_guards(
    eval_job: OpportunityEvaluation,
    profile: dict,
    raw_text: str = ""
) -> OpportunityEvaluation:
    """Enforces hard graduation batch, experience, and paid-internship scam caps in Python."""
    if eval_job.cons is None:
        eval_job.cons = []
    if eval_job.credibility_flags is None:
        eval_job.credibility_flags = []

    eval_job.application_deadline = parse_iso_date_safe(eval_job.application_deadline)
    eval_job.exam_date = parse_iso_date_safe(eval_job.exam_date)

    exp_level = str(profile.get('experience_level') or '').lower()
    is_student_or_fresher = not exp_level or any(k in exp_level for k in ('student', 'fresher', 'intern', '0-1'))
    if is_student_or_fresher and eval_job.min_experience_years is not None and eval_job.min_experience_years >= 2:
        eval_job.match_score = min(eval_job.match_score, 25)
        msg = f"Requires {eval_job.min_experience_years}+ yrs experience (exceeds student/fresher level)"
        if msg not in eval_job.cons:
            eval_job.cons.append(msg)

    form_prefs = profile.get('form_preferences') or {}
    user_batch = str(profile.get('graduation_batch') or form_prefs.get('graduation_batch') or '').strip()
    if user_batch and eval_job.eligible_batches:
        norm_batches = [str(b).strip().lower() for b in eval_job.eligible_batches if b]
        if norm_batches and not any(k in b for b in norm_batches for k in ('any', 'all', 'open', user_batch.lower())):
            eval_job.match_score = min(eval_job.match_score, 25)
            msg = f"Batch mismatch: targets {', '.join(eval_job.eligible_batches)} (your batch: {user_batch})"
            if msg not in eval_job.cons:
                eval_job.cons.append(msg)

    apply_lower = (eval_job.apply_url or '').lower()
    is_official_exam = (eval_job.category == 'Exam') and any(dom in apply_lower for dom in OFFICIAL_EXAM_DOMAINS)
    combined_text = f"{eval_job.title} {eval_job.description} {raw_text[:2000]}"
    if not is_official_exam and SCAM_FEE_REGEX.search(combined_text):
        eval_job.match_score = min(eval_job.match_score, 15)
        eval_job.fraud_risk_score = max(eval_job.fraud_risk_score, 85)
        eval_job.legitimacy_score = min(eval_job.legitimacy_score, 20)
        scam_msg = "Potential paid-internship / fee scam detected"
        if scam_msg not in eval_job.cons:
            eval_job.cons.append(scam_msg)
        if scam_msg not in eval_job.credibility_flags:
            eval_job.credibility_flags.append(scam_msg)

    return eval_job

def matches_muted_keywords(
    profile_or_text,
    *args,
    company: str = "",
    muted_keywords: Optional[list] = None,
) -> Optional[str]:
    """
    Matches dealbreaker keywords with word-boundary regex (`\\b...\\b`) and `company:<name>` prefix.
    Supports both:
      - matches_muted_keywords(profile_dict, *texts)
      - matches_muted_keywords(text, title, company, muted_keywords)
    """
    if isinstance(profile_or_text, dict):
        muted = profile_or_text.get("muted_keywords") or []
        text_parts = [str(t) for t in args if t]
        company_str = str(company or "")
    else:
        text_parts = [str(profile_or_text or "")]
        title_arg = str(args[0]) if len(args) > 0 and args[0] else ""
        company_arg = str(args[1]) if len(args) > 1 and args[1] else ""
        kw_arg = args[2] if len(args) > 2 else muted_keywords
        muted = kw_arg or []
        if title_arg:
            text_parts.append(title_arg)
        company_str = company_arg or str(company or "")
        if company_str:
            text_parts.append(company_str)

    if not muted:
        return None
    haystack = " ".join(text_parts).lower()
    company_lower = company_str.lower()

    for kw in muted:
        k = str(kw or "").strip().lower()
        if not k:
            continue
        if k.startswith("company:"):
            target = k[len("company:"):].strip()
            if target and company_lower and re.search(rf"\b{re.escape(target)}\b", company_lower):
                return k
        else:
            if haystack and re.search(rf"\b{re.escape(k)}\b", haystack):
                return k
    return None

# Removed retry decorator to manually manage rate limit rotation
def extract_and_evaluate_opportunities(raw_text: str, link_dict: str, profile: dict, schedule: list, source_url: str, source_name: str) -> list[OpportunityEvaluation]:
    matched_kw = matches_muted_keywords(profile, raw_text, source_name, source_url)
    if matched_kw:
        print(f"[Muted] Skipped due to user dealbreaker keyword: '{matched_kw}'")
        return []

    ai_directive = profile.get("ai_filter_directive")
    form_prefs = profile.get("form_preferences") or {}
    resume_tracks = [t for t in (profile.get("resume_tracks") or []) if isinstance(t, dict) and (t.get("summary") or t.get("text"))]
    if resume_tracks:
        track_lines = []
        for t in resume_tracks[:3]:
            t_name = str(t.get("name") or "Track").strip()
            t_sum = t.get("summary") or extract_compact_resume_summary({"user_id": f"track:{t_name}", "raw_resume_text": t.get("text") or ""})
            track_lines.append(f"[{t_name}]: {t_sum}")
        resume_block = (
            "Multiple Resume Tracks (score against the strongest matching track and set matched_resume_track to its exact name):\n"
            + "\n".join(track_lines)
        )
    else:
        resume_block = f"Core Resume Skills & Projects: {extract_compact_resume_summary(profile)}"

    student_context = (
        f"Graduation Batch: {profile.get('graduation_batch') or form_prefs.get('graduation_batch') or 'Unspecified'} | "
        f"Degree/Branch: {profile.get('degree_branch') or form_prefs.get('degree_branch') or 'Unspecified'} | "
        f"Experience Level: {profile.get('experience_level') or form_prefs.get('experience_level') or 'Student / Fresher (0-1 yr)'} | "
        f"Target Exam Tracks: {profile.get('target_exam_tracks') or form_prefs.get('target_exam_tracks') or []}\n"
        f"{resume_block}"
    )
    schedule_str = "\\n".join([f"- {s.get('event_name')}: {s.get('start_date')} to {s.get('end_date')}" for s in schedule])
    if not schedule_str:
        schedule_str = "No upcoming schedule constraints."

    evaluation_prompt = PromptTemplate.from_template("""
    You are an expert career counselor and cybersecurity AI. Your goal is to simultaneously EXTRACT and EVALUATE the top 3 career opportunities (jobs, internships, exams) from the provided raw text.
    
    STUDENT ELIGIBILITY CONTEXT:
    {student_context}

    STRICT AI FILTER DIRECTIVE (Use this to evaluate the opportunities):
    {directive}
    
    User Schedule Constraints:
    {schedule}
    
    Opportunity Source URL: {source_url}
    Opportunity Source Name: {source_name}

    Raw Page Text:
    {raw_text}
    
    JSON Link Dictionary:
    {link_dict}

    You must ALWAYS respond by calling the provided extraction tool. If no jobs match the strict filter criteria, you must call the tool with an empty array. NEVER output plain conversational text or explanations.

    INSTRUCTIONS:
    1. Extract up to 3 high-quality career opportunities found in the Raw Page Text.
    2. For EACH opportunity, select the exact Absolute Application URL from the 'JSON Link Dictionary'. This is mandatory.
       PRIORITIZE: When extracting the apply_url for an Exam or Government Job, prioritize official domains (.gov.in, .nic.in, .ac.in, .edu.in, tcs.com) over aggregator or news domains whenever multiple links are present.
    3. Evaluate EACH opportunity based on the STRICT AI FILTER DIRECTIVE and STUDENT ELIGIBILITY CONTEXT.
    4. Extract structured student fields whenever mentioned:
       - eligible_batches: list of graduation years (e.g. ["2026", "2027"] or ["Any"])
       - min_experience_years: integer (0 for student/intern/fresher, 2+ if experienced)
       - stipend_or_ctc: e.g. "50k/month" or "12 LPA"
       - application_deadline: YYYY-MM-DD if stated, else null
       - exam_date: YYYY-MM-DD if stated, else null
       - is_official_source: true if apply_url is an official career/ATS/.gov.in/.ac.in portal
    5. Provide a match_score (0-100), legitimacy_score (0-100), fraud_risk_score (0-100), credibility_flags, pros, and cons.
    6. Strictly classify the opportunity into one of the allowed categories: 'Job', 'Internship', 'Exam', 'Hackathon', 'Other'.
       EXAM DEFINITION: 'Exam' must ONLY be used for official corporate national drives (e.g. TCS NQT, CodeVita), official government/PSU recruitment notifications (GATE, ISRO, DRDO, BARC, NIC), official university exam registrations, or official hackathons.
       COMMERCIAL COURSE FILTER: If the text is promoting a commercial coaching course, mock test series, bootcamp, or tutorial, set category to 'Other' and score below 30.
       PAID-INTERNSHIP / JOB FEE SCAM FILTER: If a job or internship asks candidates to pay a registration fee, training fee, or deposit, penalize match_score below 20 and raise fraud_risk_score above 80. (EXEMPT legitimate exam fees on official .gov.in/.ac.in portals like GATE/ISRO/DRDO, which are valid 'Exam' listings).
    7. Extract 3-4 short, highly relevant tags (e.g., tech stack like 'Next.js', work mode like 'Remote', or exam name like 'GATE').
    8. If Multiple Resume Tracks are provided in STUDENT ELIGIBILITY CONTEXT, set matched_resume_track to the EXACT name of the strongest matching track (otherwise null).
    """)
    
    prompt_value = evaluation_prompt.format_prompt(
        student_context=student_context,
        directive=ai_directive or "No strict directive available.",
        schedule=schedule_str,
        raw_text=raw_text[:25000],
        link_dict=link_dict[:15000],
        source_url=source_url,
        source_name=source_name
    )
    
    # 1. Initialize Primary LLM (skip if in 429 cooldown) and Fallbacks
    primary_structured = None
    try:
        primary_llm = _get_gemini_llm(temperature=0.1)
        primary_structured = primary_llm.with_structured_output(OpportunityEvaluations)
    except Exception as e:
        print(f"[Primary LLM Skipped] {e}")

    # 2. Initialize Fallback LLMs and bind structured output
    fallbacks_structured = []
    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key:
        try:
            print("[Groq] Using hardcoded model: openai/gpt-oss-120b")
            groq_llm = ChatGroq(
                model="openai/gpt-oss-120b",
                api_key=groq_key,
                temperature=0.1,
                timeout=15.0,
                max_retries=1,
            )
            fallbacks_structured.append(groq_llm.with_structured_output(OpportunityEvaluations))
        except Exception as e:
            print(f"[Warning] Failed to initialize Groq client: {e}")
    else:
        print("[Warning] GROQ_API_KEY not found in environment. No fallbacks available.")

    try:
        if primary_structured is None:
            raise RuntimeError("Primary Gemini in cooldown")
        # 1. Try Gemini
        result = primary_structured.invoke(prompt_value.to_messages())
        guarded = [apply_student_eligibility_and_scam_guards(j, profile, raw_text) for j in result.jobs]
        return [j for j in guarded if not is_expired_deadline(j.application_deadline)]
    except Exception as primary_e:
        _handle_gemini_error(primary_e)
        groq_failed_err = None
        if fallbacks_structured:
            print(f"[Fallback] Gemini hit an error (likely rate limit). Truncating text and routing to Groq...")
            groq_prompt_value = evaluation_prompt.format_prompt(
                student_context=student_context,
                directive=ai_directive or "No strict directive available.",
                schedule=schedule_str,
                raw_text=raw_text[:12000],
                link_dict=link_dict[:8000],
                source_url=source_url,
                source_name=source_name
            )
            try:
                groq_result = fallbacks_structured[0].invoke(groq_prompt_value.to_messages())
                guarded = [apply_student_eligibility_and_scam_guards(j, profile, raw_text) for j in groq_result.jobs]
                return [j for j in guarded if not is_expired_deadline(j.application_deadline)]
            except groq.BadRequestError:
                print("[Warning] Groq refused tool call (likely 0 jobs found)")
                return []
            except Exception as groq_e:
                groq_failed_err = groq_e
                print(f"[Fallback] Groq failed ({groq_e}), trying OpenRouter...")

        if os.getenv("OPENROUTER_API_KEY"):
            or_prompt = evaluation_prompt.format(
                student_context=student_context,
                directive=ai_directive or "No strict directive available.",
                schedule=schedule_str,
                raw_text=raw_text[:12000],
                link_dict=link_dict[:8000],
                source_url=source_url,
                source_name=source_name
            )
            or_result = _call_openrouter_structured(or_prompt, OpportunityEvaluations, temperature=0.1)
            guarded = [apply_student_eligibility_and_scam_guards(j, profile, raw_text) for j in or_result.jobs]
            return [j for j in guarded if not is_expired_deadline(j.application_deadline)]

        raise groq_failed_err or primary_e

def _extract_llm_text(content) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, str):
                parts.append(p)
            elif isinstance(p, dict) and 'text' in p:
                parts.append(p['text'])
        return "".join(parts).strip()
    return str(content).strip()


def _call_openrouter_text(prompt: str, temperature: float = 0.3) -> str:
    """Calls OpenRouter OpenAI-compatible Chat Completions API as 3rd-tier fallback."""
    or_key = (os.getenv("OPENROUTER_API_KEY") or "").strip()
    if not or_key:
        raise RuntimeError("OPENROUTER_API_KEY not configured")
    model = os.getenv("OPENROUTER_MODEL", "openrouter/free")
    resp = httpx.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {or_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://ai-career-opportunity-filter-agent.onrender.com",
            "X-Title": "AI Career Opportunity Filter",
        },
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "max_tokens": 2048,
        },
        timeout=15.0,
    )
    resp.raise_for_status()
    data = resp.json()
    return (data["choices"][0]["message"]["content"] or "").strip()


def _call_openrouter_structured(prompt: str, schema_cls: type[BaseModel], temperature: float = 0.1):
    """Calls OpenRouter and parses JSON into the target Pydantic schema."""
    schema_json = json.dumps(schema_cls.model_json_schema())
    structured_prompt = (
        f"{prompt}\n\n"
        f"CRITICAL OUTPUT INSTRUCTION: Return ONLY a valid JSON object matching this exact JSON schema "
        f"(no markdown fences, no commentary):\n{schema_json}"
    )
    raw = _call_openrouter_text(structured_prompt, temperature=temperature)
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.IGNORECASE | re.DOTALL).strip()
    return schema_cls.model_validate_json(cleaned)

def generate_cold_outreach(opportunity: dict, profile: dict, tone: str = "linkedin_dm") -> str:
    """
    Generates a personalized recruiter outreach message tailored to the selected tone:
    - linkedin_dm: concise (< 100 words), conversational, direct ask
    - referral_request: highlights 2-3 relevant skills/projects and politely asks for a referral
    - cold_email: sharp Subject line + structured 3-paragraph pitch
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    groq_key = os.getenv("GROQ_API_KEY")

    resume_sample = profile.get('raw_resume_text') or profile.get('resume_text') or ''
    candidate_name = resume_sample.split('\n')[0].strip() if resume_sample else "Om Ingle"
    company = opportunity.get('company') or 'your team'

    if tone == "referral_request":
        tone_instructions = f"""
Tone: Polite Employee Referral Request (LinkedIn / Email).
Guidelines:
1. 90-130 words max.
2. Briefly introduce yourself and state interest in the {opportunity.get('title')} role at {company}.
3. Highlight 2-3 concrete skills/projects from the candidate background that prove strong fit.
4. Politely ask if they would be open to sharing a referral link or submitting a quick referral.
5. Return ONLY the message text without surrounding quotes.
"""
    elif tone == "cold_email":
        tone_instructions = f"""
Tone: Professional Cold Email to Hiring Manager / Recruiter.
Guidelines:
1. Start with a crisp "Subject: ..." line on the first line, followed by a blank line.
2. Write 3 short, structured paragraphs (130-170 words total):
   - Paragraph 1: Why you're reaching out & interest in {opportunity.get('title')} at {company}.
   - Paragraph 2: Concrete proof—cite 2 specific technical projects/skills matching the role.
   - Paragraph 3: Polite call-to-action for a brief chat or resume review.
3. Return ONLY the Subject and email body without surrounding quotes.
"""
    else:
        tone_instructions = f"""
Tone: Concise LinkedIn DM.
Guidelines:
1. Strictly under 100 words (3-4 punchy sentences).
2. Conversational, confident, and direct—hook with 1 specific project or skill that solves a need for this role.
3. Express crisp enthusiasm for {company} and end with a polite direct ask.
4. Return ONLY the message text without "Subject:" or quotes.
"""

    prompt = f"""
You are an expert technical career coach. Draft a personalized outreach message for a hiring manager, recruiter, or engineer.

Candidate Profile:
- Name: {candidate_name}
- Background & Projects:
{resume_sample[:1500]}

Target Opportunity:
- Role: {opportunity.get('title')}
- Company: {company}
- Key Pros / Alignment: {opportunity.get('pros')}
- Description: {opportunity.get('description', '')[:500]}

{tone_instructions}
IMPORTANT: Never use bracketed placeholders like [Name], [Hiring Manager], or [Company]. If no recipient name is known, greet naturally (e.g., "Hi there," or "Hello team,").
"""

    try:
        llm = _get_gemini_llm(temperature=0.3)
        res = llm.invoke(prompt)
        return _extract_llm_text(res.content)
    except Exception as gemini_err:
        _handle_gemini_error(gemini_err)
        print(f"[Cold Outreach] Gemini call failed ({gemini_err}), falling back to Groq...")
        if groq_key:
            try:
                groq_llm = ChatGroq(model="openai/gpt-oss-120b", api_key=groq_key, temperature=0.3)
                res = groq_llm.invoke(prompt)
                return _extract_llm_text(res.content)
            except Exception as groq_err:
                print(f"[Cold Outreach] Groq failed ({groq_err}), falling back to OpenRouter...")
        if os.getenv("OPENROUTER_API_KEY"):
            return _call_openrouter_text(prompt, temperature=0.3)
        raise gemini_err


def generate_followup_message(opportunity: dict, profile: dict) -> str:
    """Generates a concise (< 80 words) polite follow-up DM 7 days after applying."""
    api_key = os.environ.get("GEMINI_API_KEY")
    groq_key = os.getenv("GROQ_API_KEY")

    resume_sample = profile.get('raw_resume_text') or profile.get('resume_text') or ''
    candidate_name = resume_sample.split('\n')[0].strip() if resume_sample else "Candidate"
    company = opportunity.get('company') or 'your team'
    title = opportunity.get('title') or 'the role'

    prompt = (
        f"Write a polite, concise (< 80 words) LinkedIn/email follow-up message from {candidate_name} "
        f"about their {title} application submitted 7 days ago at {company}.\n"
        f"Candidate background snippet: {extract_compact_resume_summary(profile)}\n"
        f"Rules: Mention 1 relevant strength, politely ask about next steps, no placeholders like [Name], output ONLY the message."
    )

    try:
        llm = _get_gemini_llm(temperature=0.4)
        res = llm.invoke(prompt)
        return _extract_llm_text(res.content)
    except Exception as gemini_err:
        _handle_gemini_error(gemini_err)
        print(f"[Follow-Up Draft] Gemini failed ({gemini_err}), falling back to Groq...")
        if groq_key:
            try:
                groq_llm = ChatGroq(model="openai/gpt-oss-120b", api_key=groq_key, temperature=0.4)
                res = groq_llm.invoke(prompt)
                return _extract_llm_text(res.content)
            except Exception as groq_err:
                print(f"[Follow-Up Draft] Groq failed ({groq_err}), falling back to OpenRouter...")
        if os.getenv("OPENROUTER_API_KEY"):
            return _call_openrouter_text(prompt, temperature=0.4)
        raise gemini_err

def generate_prep_analysis(opportunity: dict, profile: dict) -> dict:
    """
    Compares the student's resume & degree against the role/exam to produce
    structured matching strengths, missing skills/topics, and a prep checklist.
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    groq_key = os.getenv("GROQ_API_KEY")

    resume_sample = (profile.get('raw_resume_text') or profile.get('resume_text') or '')[:2000]
    degree = profile.get('degree_branch') or 'B.E. / B.Tech'
    batch = profile.get('graduation_batch') or '2027'

    prompt = f"""
You are an expert technical mentor for university students.
Analyze this opportunity against the student's background and return a structured Prep & Skill-Gap plan.

Student Profile:
- Batch: {batch} | Degree/Branch: {degree}
- Resume Context:
{resume_sample or 'No resume text provided; infer based on CS/IT student background.'}

Opportunity:
- Title: {opportunity.get('title')}
- Company/Organizer: {opportunity.get('company')}
- Category: {opportunity.get('category')}
- Tags: {opportunity.get('tags')}
- Description: {opportunity.get('description', '')[:800]}

If Category is 'Exam', focus missing_skills_or_topics and prep_checklist on syllabus topics, exam pattern, and eligibility documents.
If Category is 'Job'/'Internship'/'Hackathon', focus on resume keywords, DSA/system skills, and project alignment.
"""

    try:
        llm = _get_gemini_llm(temperature=0.2)
        structured = llm.with_structured_output(PrepAnalysis)
        res = structured.invoke(prompt)
        return res.model_dump()
    except Exception as gemini_err:
        _handle_gemini_error(gemini_err)
        print(f"[Prep Analysis] Gemini failed ({gemini_err}), falling back to Groq...")
        if groq_key:
            try:
                return _call_groq_structured(prompt, PrepAnalysis, temperature=0.2).model_dump()
            except Exception as groq_err:
                print(f"[Prep Analysis] Groq failed ({groq_err}), falling back to OpenRouter...")
        if os.getenv("OPENROUTER_API_KEY"):
            return _call_openrouter_structured(prompt, PrepAnalysis, temperature=0.2).model_dump()
        raise gemini_err


def _fetch_url_text_safe(url: str, timeout_s: float = 5.0) -> str:
    """Lightly fetches a URL with a strict timeout and strips HTML tags; returns '' on failure."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        }
        resp = httpx.get(url, headers=headers, timeout=timeout_s, follow_redirects=True)
        if resp.status_code >= 400 or not resp.text:
            return ""
        text = resp.text[:150000]
        text = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", text, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(r"<[^>]+>", " ", text)
        text = html.unescape(text)
        return " ".join(text.split())[:20000]
    except Exception as e:
        print(f"[Manual Capture] URL fetch fallback ({url}): {e}")
        return ""


def capture_manual_opportunity(
    db,
    user_id: str,
    url: Optional[str] = None,
    raw_text: Optional[str] = None,
    source_name: str = "Manual Capture",
) -> dict:
    """
    Captures a user-submitted URL and/or raw job text, evaluates it against their profile,
    bypasses the 60+ auto-drop, and saves it to opportunities.
    """
    clean_url = (url or "").strip()
    clean_text = (raw_text or "").strip()

    if not clean_url and clean_text:
        m = re.search(r"https?://[^\s<>\"']+", clean_text)
        if m:
            clean_url = m.group(0).rstrip(".,);")

    if not clean_url and not clean_text:
        raise ValueError("Provide a job URL or job description text.")

    fetched_text = _fetch_url_text_safe(clean_url, timeout_s=5.0) if clean_url else ""
    combined_text = "\n\n".join(part for part in [clean_text, fetched_text] if part).strip()
    if not combined_text:
        combined_text = f"Job Link: {clean_url}"

    prof_res = db.table('user_profiles').select('*').eq('user_id', user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {"user_id": user_id}
    sched_res = db.table('user_schedules').select('*').eq('user_id', user_id).execute()
    schedule = sched_res.data or []

    link_dict = json.dumps({"Apply Link": clean_url} if clean_url else {})

    evaluated = extract_and_evaluate_opportunities(
        raw_text=combined_text,
        link_dict=link_dict,
        profile=profile,
        schedule=schedule,
        source_url=clean_url or "manual://capture",
        source_name=source_name,
    )

    if evaluated:
        ev = evaluated[0]
        apply_url = ev.apply_url or clean_url
        tags = list(ev.tags or [])
        if "Manual 📌" not in tags:
            tags.append("Manual 📌")
        record = {
            'user_id': user_id,
            'title': ev.title or "Saved Opportunity",
            'company': ev.company or "Unknown Company",
            'description': ev.description or combined_text[:500],
            'source_url': clean_url or "manual://capture",
            'apply_url': apply_url,
            'match_score': ev.match_score,
            'schedule_conflict': ev.schedule_conflict,
            'schedule_conflict_reason': ev.schedule_conflict_reason,
            'legitimacy_score': ev.legitimacy_score,
            'fraud_risk_score': ev.fraud_risk_score,
            'credibility_flags': ev.credibility_flags,
            'pros': ev.pros or [],
            'cons': ev.cons or [],
            'raw_text': combined_text[:20000],
            'source_name': source_name,
            'source_tier': 'TIER_1_TRUSTED',
            'category': ev.category or 'Job',
            'tags': tags,
            'status': 'INBOX',
            'eligible_batches': ev.eligible_batches,
            'stipend_or_ctc': ev.stipend_or_ctc,
            'application_deadline': ev.application_deadline,
            'exam_date': ev.exam_date,
            'is_official_source': bool(ev.is_official_source),
            'matched_resume_track': getattr(ev, 'matched_resume_track', None),
            'telegram_notified': False,
        }
    else:
        record = {
            'user_id': user_id,
            'title': "Manually Saved Lead",
            'company': "External Link" if clean_url else "Pasted Job",
            'description': combined_text[:500],
            'source_url': clean_url or "manual://capture",
            'apply_url': clean_url,
            'match_score': 50,
            'schedule_conflict': False,
            'legitimacy_score': 75,
            'fraud_risk_score': 0,
            'credibility_flags': [],
            'pros': ["Manually captured by user"],
            'cons': ["Could not auto-extract full structured details"],
            'raw_text': combined_text[:20000],
            'source_name': source_name,
            'source_tier': 'TIER_1_TRUSTED',
            'category': 'Job',
            'tags': ["Manual 📌"],
            'status': 'INBOX',
            'is_official_source': False,
            'telegram_notified': False,
        }

    inserted = db.table('opportunities').insert(record).execute()
    return inserted.data[0] if inserted.data else record


def record_source_success(db, source_id: str) -> None:
    """Marks a source as healthy after a successful poll/scrape."""
    if not source_id:
        return
    try:
        db.table('sources').update({
            'last_synced_at': datetime.now(timezone.utc).isoformat(),
            'consecutive_failures': 0,
            'last_error': None,
        }).eq('id', source_id).execute()
    except Exception as e:
        print(f"[Source Health Warning] Could not record success for {source_id}: {e}")


def record_source_failure(db, source: dict, err_msg: str) -> int:
    """Increments failure count for a source and auto-pauses it at >= 5 consecutive failures."""
    source_id = source.get('id')
    if not source_id:
        return 0
    failures = int(source.get('consecutive_failures') or 0) + 1
    is_paused = failures >= 5
    try:
        db.table('sources').update({
            'consecutive_failures': failures,
            'last_error': str(err_msg)[:300],
            'is_paused': is_paused,
        }).eq('id', source_id).execute()
    except Exception as e:
        print(f"[Source Health Warning] Could not record failure for {source_id}: {e}")
    return failures


class TailoredBullets(BaseModel):
    bullets: list[str] = Field(description="Exactly 2 concise, ATS-friendly resume bullet points.")


class ResumeAtsAudit(BaseModel):
    ats_score: int = Field(description="Overall ATS readiness score from 0 to 100.")
    verdict: str = Field(description="Short 2-4 word verdict, e.g. 'Strong ATS Readiness' or 'Needs Quantification'.")
    pros: list[str] = Field(description="3 to 4 concrete strengths of the resume against ATS & recruiter standards.")
    cons: list[str] = Field(description="3 to 4 concrete weaknesses, formatting risks, or ATS red flags.")
    missing_sections: list[str] = Field(description="Important missing sections or elements (empty list if none).")
    top_improvements: list[str] = Field(description="3 to 4 specific, actionable improvements referencing the candidate's actual resume.")


_ACTION_VERBS = (
    "built", "engineered", "designed", "optimized", "implemented", "automated",
    "deployed", "reduced", "improved", "developed", "architected", "led",
    "created", "integrated", "scaled", "migrated", "tested", "launched",
)


def compute_resume_rule_checks(resume_text: str) -> list[dict]:
    """Runs deterministic ATS guideline checks on extracted resume text."""
    text = (resume_text or "").strip()
    lower = text.lower()
    words = text.split()
    word_count = len(words)

    # 1. Contact & Links
    has_email = bool(re.search(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", text))
    has_phone = bool(re.search(r"(\+?\d[\d\s\-]{8,14}\d)", text))
    has_links = any(k in lower for k in ("github.com", "linkedin.com", "portfolio", "http://", "https://"))
    if has_email and has_phone and has_links:
        contact_status, contact_detail = "pass", "Email, phone, and profile links detected"
    elif has_email and (has_phone or has_links):
        contact_status, contact_detail = "warn", "Add missing GitHub/LinkedIn or phone number"
    else:
        contact_status, contact_detail = "fail", "Missing standard contact info (email/phone/links)"

    # 2. Standard ATS Sections
    has_edu = any(k in lower for k in ("education", "b.e", "b.tech", "bachelor", "university", "college", "cgpa", "gpa"))
    has_exp = any(k in lower for k in ("experience", "internship", "intern", "projects", "project"))
    has_skills = any(k in lower for k in ("skills", "technical skills", "technologies", "languages", "frameworks"))
    sec_count = sum([has_edu, has_exp, has_skills])
    if sec_count == 3:
        sec_status, sec_detail = "pass", "Education, Projects/Experience, and Skills sections found"
    elif sec_count >= 2:
        sec_status, sec_detail = "warn", "One standard section heading (Education/Projects/Skills) looks weak or missing"
    else:
        sec_status, sec_detail = "fail", "Missing clear ATS section headings (Education, Experience/Projects, Skills)"

    # 3. Quantified Impact
    metrics = re.findall(r"\b\d+(?:\.\d+)?\s*(?:%|x|\+|ms|s|sec|users|k|m|lpa|inr|hours|hrs)\b", lower)
    if len(metrics) >= 3:
        impact_status, impact_detail = "pass", f"{len(metrics)} quantified metrics found (great for ATS/recruiters)"
    elif len(metrics) >= 1:
        impact_status, impact_detail = "warn", f"Only {len(metrics)} metric(s) found — aim for 3+ quantified outcomes"
    else:
        impact_status, impact_detail = "fail", "No quantified metrics (%, ms, users, x speedup) detected"

    # 4. Action Verbs
    verb_hits = [v for v in _ACTION_VERBS if re.search(rf"\b{v}\b", lower)]
    if len(verb_hits) >= 4:
        verb_status, verb_detail = "pass", f"Strong engineering action verbs ({', '.join(verb_hits[:4])})"
    elif len(verb_hits) >= 2:
        verb_status, verb_detail = "warn", "Use stronger action verbs (Built, Engineered, Optimized, Reduced)"
    else:
        verb_status, verb_detail = "fail", "Too few action verbs — start bullets with impact verbs"

    # 5. Length & Readability
    if 220 <= word_count <= 750:
        len_status, len_detail = "pass", f"Optimal fresher/student length ({word_count} words)"
    elif 120 <= word_count < 220 or 750 < word_count <= 950:
        len_status, len_detail = "warn", f"{word_count} words — ideal ATS target is 250–700 words (1 page)"
    else:
        len_status, len_detail = "fail", f"{word_count} words — too {'short' if word_count < 120 else 'long'} for standard 1-page ATS"

    return [
        {"rule": "Contact & Links", "status": contact_status, "detail": contact_detail},
        {"rule": "Standard ATS Sections", "status": sec_status, "detail": sec_detail},
        {"rule": "Quantified Impact", "status": impact_status, "detail": impact_detail},
        {"rule": "Action Verbs", "status": verb_status, "detail": verb_detail},
        {"rule": "Length & Density", "status": len_status, "detail": len_detail},
    ]


def audit_resume_ats(resume_text: str, profile: dict) -> dict:
    """
    Audits the uploaded resume against deterministic ATS rules + Gemini/Groq qualitative review.
    Returns ats_score, verdict, pros, cons, missing_sections, top_improvements, rule_checks, resume_hash.
    """
    text = (resume_text or "").strip()
    if not text:
        raise ValueError("Resume text is empty.")

    rule_checks = compute_resume_rule_checks(text)
    resume_hash = hashlib.sha256(text.encode("utf-8", errors="ignore")).hexdigest()[:16]

    api_key = os.environ.get("GEMINI_API_KEY")
    groq_key = os.getenv("GROQ_API_KEY")
    form_prefs = profile.get("form_preferences") or {}
    target_roles = form_prefs.get("roles") or "Software Engineer / Intern"
    degree = profile.get("degree_branch") or "B.E. / B.Tech"

    rules_summary = "\n".join(f"- {r['rule']}: {r['status'].upper()} ({r['detail']})" for r in rule_checks)

    prompt = (
        f"You are an expert ATS (Applicant Tracking System) & technical recruiter reviewing a candidate's resume.\n"
        f"Target Roles: {target_roles} | Degree: {degree}\n\n"
        f"Deterministic ATS Rule Checks:\n{rules_summary}\n\n"
        f"Resume Text:\n{text[:4500]}\n\n"
        f"Provide:\n"
        f"1. Realistic ats_score (0-100) grounded in the rule checks and content quality.\n"
        f"2. Short verdict.\n"
        f"3. 3-4 specific pros (what works well).\n"
        f"4. 3-4 specific cons (weak bullets, missing metrics, formatting/keyword gaps).\n"
        f"5. missing_sections (list any missing standard elements).\n"
        f"6. 3-4 concrete top_improvements referencing their actual projects/skills."
    )

    try:
        llm = _get_gemini_llm(temperature=0.2)
        structured = llm.with_structured_output(ResumeAtsAudit)
        res = structured.invoke(prompt).model_dump()
    except Exception as gemini_err:
        _handle_gemini_error(gemini_err)
        print(f"[ATS Audit] Gemini failed ({gemini_err}), falling back to Groq...")
        res = None
        if groq_key:
            try:
                res = _call_groq_structured(prompt, ResumeAtsAudit, temperature=0.2).model_dump()
            except Exception as groq_err:
                print(f"[ATS Audit] Groq failed ({groq_err}), falling back to OpenRouter...")
        if res is None:
            if os.getenv("OPENROUTER_API_KEY"):
                res = _call_openrouter_structured(prompt, ResumeAtsAudit, temperature=0.2).model_dump()
            else:
                raise gemini_err

    res["rule_checks"] = rule_checks
    res["resume_hash"] = resume_hash
    return res


def generate_tailored_bullets(opportunity: dict, profile: dict) -> list[str]:
    """
    Rewrites 2 concise, ATS-friendly resume bullets from the user's real resume context
    incorporating missing keywords from prep_analysis or role description without fabricating skills.
    """
    api_key = os.environ.get("GEMINI_API_KEY")
    groq_key = os.getenv("GROQ_API_KEY")

    resume_sample = (profile.get('raw_resume_text') or profile.get('resume_text') or '').strip()[:2500]
    prep = opportunity.get('prep_analysis') or {}
    missing_kws = prep.get('missing_skills_or_topics') or opportunity.get('tags') or []

    prompt = (
        f"You are an expert technical resume editor.\n"
        f"Rewrite EXACTLY 2 concise, high-impact, ATS-friendly resume bullet points based ONLY on the candidate's real projects/experience below.\n"
        f"Naturally incorporate relevant keywords from the target role/missing skills ONLY where truthful to the candidate's work—never fabricate metrics or fake skills.\n\n"
        f"Target Role: {opportunity.get('title')} at {opportunity.get('company')}\n"
        f"Missing / Target Keywords: {', '.join(str(k) for k in missing_kws[:8])}\n"
        f"Role Snippet: {(opportunity.get('description') or '')[:600]}\n\n"
        f"Candidate Resume Context:\n{resume_sample or 'CS/IT student with Python, web development, and API projects.'}"
    )

    try:
        llm = _get_gemini_llm(temperature=0.2)
        structured = llm.with_structured_output(TailoredBullets)
        res = structured.invoke(prompt)
        return [b.strip() for b in (res.bullets or []) if b and b.strip()][:2]
    except Exception as gemini_err:
        _handle_gemini_error(gemini_err)
        print(f"[Tailor Bullets] Gemini failed ({gemini_err}), falling back to Groq...")
        if groq_key:
            try:
                res = _call_groq_structured(prompt, TailoredBullets, temperature=0.2)
                return [b.strip() for b in (res.bullets or []) if b and b.strip()][:2]
            except Exception as groq_err:
                print(f"[Tailor Bullets] Groq failed ({groq_err}), falling back to OpenRouter...")
        if os.getenv("OPENROUTER_API_KEY"):
            res = _call_openrouter_structured(prompt, TailoredBullets, temperature=0.2)
            return [b.strip() for b in (res.bullets or []) if b and b.strip()][:2]
        raise gemini_err


_OFFICIAL_EXAMS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "official_exams.json")


def _compute_exam_status_label(entry: dict, today_iso: str) -> str:
    """
    Auto-computes live exam status from registration_start & application_deadline
    so BARC OCES 2027 flips automatically from OPENING_SOON -> OPEN -> CLOSED.
    """
    reg_start = entry.get("registration_start")
    deadline = entry.get("application_deadline")
    if reg_start and deadline:
        if today_iso < reg_start:
            return "OPENING_SOON"
        if reg_start <= today_iso <= deadline:
            return "OPEN"
        return "CLOSED"
    if deadline and today_iso > deadline:
        return "CLOSED"
    return entry.get("status_label") or "NOT_RELEASED"


def load_official_exam_registry(today_iso: Optional[str] = None) -> list[dict]:
    """Loads the curated official Indian exam registry with live date-computed status labels."""
    try:
        ref_date = today_iso or datetime.now(timezone.utc).date().isoformat()
        with open(_OFFICIAL_EXAMS_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, list):
                return []
            return [{**entry, "status_label": _compute_exam_status_label(entry, ref_date)} for entry in data]
    except Exception as e:
        print(f"[Official Exam Registry Warning] {e}")
        return []


def extract_structured_resume_profile(profile: dict) -> dict:
    """
    Zero-LLM deterministic structured resume snapshot for richer scoring hooks & briefings.
    NOTE: active_internship is ONLY surfaced as an optional side-note tip — it MUST NEVER
    penalize, downgrade, or undervalue any external job, internship, exam, or hackathon.
    """
    raw = (profile.get("raw_resume_text") or profile.get("resume_text") or "").strip()
    cgpa_match = re.search(r"CGPA\s*[:\-]?\s*(\d\.\d{1,2})\s*(?:/\s*10(?:\.0)?)?", raw, re.IGNORECASE)
    cgpa = cgpa_match.group(1) if cgpa_match else None

    grad_batch = str(profile.get("graduation_batch") or "").strip() or None
    if not grad_batch:
        m_grad = re.search(r"(?:Expected\s+)?(?:May|Jun|July|20)\s*(202[5-9])", raw, re.IGNORECASE)
        if m_grad:
            grad_batch = m_grad.group(1)

    # Extract standout project names (lines before "| GitHub" or "| Hugging Face")
    projects: list[str] = []
    for line in raw.splitlines():
        m_proj = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9\s\-().&+/]{2,42}?)\s*\|\s*(?:GitHub|Hugging Face|Live|View)", line, re.IGNORECASE)
        if m_proj:
            pname = m_proj.group(1).strip()
            if pname and pname not in projects:
                projects.append(pname)
        if len(projects) >= 3:
            break

    # Extract active internship purely for optional career briefing note (never for scoring penalties!)
    # Use horizontal spaces only so we never bleed across section headers like "PROFESSIONAL EXPERIENCE".
    active_internship = None
    m_active = re.search(r"^[ \t]*([A-Za-z][A-Za-z /&\-]{2,45}Intern)[ \t]*\|[ \t]*([^\n|]{2,60})", raw, re.IGNORECASE | re.MULTILINE)
    if m_active and re.search(r"\bPresent\b", raw, re.IGNORECASE):
        role_clean = re.sub(r"\s+", " ", m_active.group(1)).strip()
        comp_clean = re.sub(r"\s+", " ", m_active.group(2)).strip()
        active_internship = f"{role_clean} at {comp_clean}"
    elif isinstance(profile.get("form_preferences"), dict):
        comm = str(profile["form_preferences"].get("active_commitments") or "").strip()
        if "intern" in comm.lower():
            active_internship = comm[:90]

    # Top skills detected deterministically
    skill_catalog = [
        "Python", "SQL", "Java", "Machine Learning", "NLP", "Computer Vision",
        "Generative AI", "TensorFlow.js", "PyTorch", "Scikit-learn", "Pandas",
        "NumPy", "PostgreSQL", "MySQL", "Next.js", "React", "Streamlit", "FastAPI", "Docker",
    ]
    raw_low = raw.lower()
    strong_skills = [s for s in skill_catalog if s.lower() in raw_low][:10]

    # Gentle gap skills for ML/AI roles
    common_ml_gaps = ["PyTorch", "LangChain", "RAG", "Docker", "AWS"]
    gap_skills = [g for g in common_ml_gaps if g.lower() not in raw_low][:4]

    return {
        "cgpa": cgpa,
        "graduation_batch": grad_batch,
        "projects": projects,
        "strong_skills": strong_skills,
        "gap_skills": gap_skills,
        "active_internship": active_internship,
    }


def generate_weekly_briefing(db, user_id: str) -> dict:
    """
    Builds a crisp, 1-page personalized 'Top 5 Action Briefing' strictly scoped to user_id.
    External opportunities are ranked purely on merit (match_score + official portal + deadline)
    — active internships are ONLY mentioned as an optional additive side-note.
    """
    prof_res = db.table("user_profiles").select("*").eq("user_id", user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}
    structured = extract_structured_resume_profile(profile)
    tracks = set(profile.get("target_exam_tracks") or [])

    # 1. Official Exams from verified registry (filtered to user's selected exam tracks if set)
    registry = load_official_exam_registry()
    status_order = {"OPEN": 0, "OPENING_SOON": 1, "UPCOMING": 2, "CLOSED": 3, "NOT_RELEASED": 4}
    relevant_exams = [
        ex for ex in registry
        if not tracks or any(t in (ex.get("tracks") or []) for t in tracks)
    ] or registry
    relevant_exams.sort(key=lambda e: status_order.get(e.get("status_label", "NOT_RELEASED"), 5))
    urgent_exams = relevant_exams[:4]

    # 2. Top opportunities strictly ranked on merit (ZERO penalty for active internship)
    opp_rows = (
        db.table("opportunities")
        .select("*")
        .eq("user_id", user_id)
        .in_("status", ["INBOX", "SAVED"])
        .limit(100)
        .execute()
    ).data or []

    min_score = int(profile.get("min_alert_score") or 60)
    top_jobs_raw = [
        r for r in opp_rows
        if (r.get("category") or "Job") in {"Job", "Internship"}
        and int(r.get("match_score") or 0) >= min_score
    ]
    top_jobs_raw.sort(
        key=lambda r: (
            -(1 if r.get("is_official_source") else 0),
            -(int(r.get("match_score") or 0)),
        )
    )

    projects = structured["projects"] or []

    def _pick_project_hook(title_str: str, idx: int) -> str:
        if not projects:
            return "Highlight your top technical projects"
        tl = (title_str or "").lower()
        for p in projects:
            pl = p.lower()
            if any(k in tl for k in ("ml", "machine learning", "ai", "vision", "cv")) and any(w in pl for w in ("crop", "vision", "ai", "ml")):
                return f"Pitch {p}"
            if any(k in tl for k in ("analyst", "data", "nlp", "python", "recommend")) and any(w in pl for w in ("recommend", "movie", "data")):
                return f"Pitch {p}"
            if any(k in tl for k in ("sde", "full stack", "web", "backend", "software", "programmer")) and any(w in pl for w in ("exam", "vault", "full")):
                return f"Pitch {p}"
        return f"Pitch {projects[idx % len(projects)]}"

    top_jobs = []
    for idx, r in enumerate(top_jobs_raw[:3]):
        top_jobs.append({
            "id": r.get("id"),
            "title": r.get("title"),
            "company": r.get("company"),
            "match_score": int(r.get("match_score") or 0),
            "is_official_source": bool(r.get("is_official_source")),
            "apply_url": r.get("apply_url") or r.get("source_url"),
            "application_deadline": r.get("application_deadline"),
            "stipend_or_ctc": r.get("stipend_or_ctc"),
            "resume_hook": _pick_project_hook(r.get("title") or "", idx),
        })

    hacks = [r for r in opp_rows if (r.get("category") or "") == "Hackathon" and int(r.get("match_score") or 0) >= 60]
    hacks.sort(key=lambda r: int(r.get("match_score") or 0), reverse=True)
    top_hackathon = None
    if hacks:
        h = hacks[0]
        top_hackathon = {
            "id": h.get("id"),
            "title": h.get("title"),
            "company": h.get("company"),
            "match_score": int(h.get("match_score") or 0),
            "apply_url": h.get("apply_url") or h.get("source_url"),
            "application_deadline": h.get("application_deadline"),
            "stipend_or_ctc": h.get("stipend_or_ctc"),
        }

    # Strictly optional, additive side-note (never downgrades external roles)
    optional_tip = None
    if structured.get("active_internship"):
        optional_tip = (
            f"Optional side-note: Alongside your external applications above, consider checking in "
            f"with your manager on full-time conversion timelines ({structured['active_internship']})."
        )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "resume_snapshot": {
            "cgpa": structured["cgpa"],
            "graduation_batch": structured["graduation_batch"],
            "projects": structured["projects"],
            "gap_skills": structured["gap_skills"],
        },
        "urgent_exams": urgent_exams,
        "top_jobs": top_jobs,
        "top_hackathon": top_hackathon,
        "optional_career_tip": optional_tip,
    }
