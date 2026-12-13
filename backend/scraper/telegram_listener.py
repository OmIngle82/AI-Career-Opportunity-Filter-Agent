import os
import sys
import json
import time
import hashlib
import asyncio
from collections import OrderedDict
from dotenv import load_dotenv
from telethon import TelegramClient, events
from telethon.sessions import StringSession
from telethon.tl.types import MessageEntityTextUrl, MessageEntityUrl
from supabase import create_client

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from services import (
    extract_and_evaluate_opportunities,
    is_fuzzy_duplicate,
    is_expired_deadline,
    matches_muted_keywords,
    normalize_canonical_url,
    sanitize_and_validate_apply_url,
)
from notifier import notify_new_opportunity_sync
from link_resolver import resolve_opportunity_url

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(__file__)), '.env'))

API_ID = os.environ.get("TELEGRAM_API_ID")
API_HASH = os.environ.get("TELEGRAM_API_HASH")

# Default seed channels kept for migration scripts and backward compatibility
TARGET_CHANNELS = [
    'https://t.me/jobsinternshipswale',
    'https://t.me/goyalarsh',
    'https://t.me/jobs_and_internships_updates',
    'https://t.me/internfreak',
    't.me/offcampusjobs4u',
]

import re
import urllib.request
from urllib.parse import urlparse

CAREER_KEYWORDS = [
    r'\bhiring\b', r'\bintern(ship)?\b', r'\bjob(s)?\b', r'\bopening(s)?\b',
    r'\bvacancy\b', r'\bvacancies\b', r'\brole(s)?\b', r'\bapply\b',
    r'\bcareer(s)?\b', r'\bstipend\b', r'\bsalary\b', r'\bctc\b', r'\blpa\b',
    r'\bbatch(es)?\b', r'\beligib(ility|le)\b', r'\bgraduate\b', r'\bfresher(s)?\b',
    r'\bwalk-?in\b', r'\brecruit(ment|ing)?\b', r'\breferral\b', r'\bdeveloper\b',
    r'\bengineer\b', r'\banalyst\b', r'\bexam\b', r'\bnotification\b', r'\bhackathon\b'
]
CAREER_REGEX = re.compile('|'.join(CAREER_KEYWORDS), re.IGNORECASE)

PROMO_SPAM_KEYWORDS = [
    r'\benroll\s+now\b', r'\buse\s+code\b', r'\bcoupon\b',
    r'\bfree\s+masterclass\b', r'\bwebinar\b', r'\bdiscount\b',
    r'\bflat\s+\d+%\s+off\b', r'\bbuy\s+course\b',
]
PROMO_SPAM_REGEX = re.compile('|'.join(PROMO_SPAM_KEYWORDS), re.IGNORECASE)

_FORWARD_TTL_SECONDS = 24 * 3600
_FORWARD_MAX_ENTRIES = 500
_SEEN_FORWARD_CACHE: OrderedDict[str, float] = OrderedDict()


def is_promo_spam(text: str) -> bool:
    if not text:
        return False
    return bool(PROMO_SPAM_REGEX.search(text))


def is_duplicate_forward(message_text: str, link_dict: dict | None = None, now_ts: float | None = None) -> bool:
    """
    24h TTL / max-500 LRU cache storing SHA-256 hashes of normalized message text & URLs
    so identical forwards across multiple Telegram channels skip redundant LLM calls.
    """
    now = now_ts if now_ts is not None else time.time()
    # Evict expired entries from oldest end
    while _SEEN_FORWARD_CACHE:
        oldest_k, oldest_ts = next(iter(_SEEN_FORWARD_CACHE.items()))
        if now - oldest_ts > _FORWARD_TTL_SECONDS:
            _SEEN_FORWARD_CACHE.popitem(last=False)
        else:
            break

    norm_text = " ".join(re.sub(r'[^a-z0-9\s]', ' ', (message_text or '').lower()).split())[:400]
    urls = sorted(set(str(v).strip().lower() for v in (link_dict or {}).values() if v))
    keys = []
    if len(norm_text) >= 25:
        keys.append("txt:" + hashlib.sha256(norm_text.encode('utf-8')).hexdigest())
    for u in urls[:3]:
        if u.startswith(('http://', 'https://')) and 't.me/' not in u:
            keys.append("url:" + hashlib.sha256(u.encode('utf-8')).hexdigest())

    if not keys:
        return False

    for k in keys:
        if k in _SEEN_FORWARD_CACHE:
            _SEEN_FORWARD_CACHE.move_to_end(k)
            return True

    for k in keys:
        _SEEN_FORWARD_CACHE[k] = now
        while len(_SEEN_FORWARD_CACHE) > _FORWARD_MAX_ENTRIES:
            _SEEN_FORWARD_CACHE.popitem(last=False)
    return False


def is_career_relevant(text: str) -> bool:
    if not text or len(text.strip()) < 20:
        return False
    if is_promo_spam(text):
        return False
    return bool(CAREER_REGEX.search(text))

SHORTENER_DOMAINS = {'bit.ly', 'tinyurl.com', 'cutt.ly', 'rb.gy', 't.co', 'goo.gl', 'shorturl.at', 'rebrand.ly'}

def resolve_canonical_url(url: str, timeout: float = 3.5) -> str:
    if not url or not (url.startswith('http://') or url.startswith('https://')):
        return url
    try:
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        if any(short in domain for short in SHORTENER_DOMAINS):
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64)'}, method='HEAD')
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.geturl() or url
    except Exception:
        pass
    return url

def get_db():
    supabase_url = os.environ.get("SUPABASE_URL")
    supabase_key = os.environ.get("SUPABASE_KEY")
    return create_client(supabase_url, supabase_key)

_SKIP_ENRICH_HOSTS = (
    "t.me", "telegram.me", "instagram.com", "bit.ly", "tinyurl.com", "rebrand.ly",
    "linkedin.com", "youtube.com", "youtu.be", "whatsapp.com", "chat.whatsapp.com",
    "offcampusjobs4u.com", "jobsinternshipswale.com", "internfreak.co", "freshersvoice.com",
)


def enrich_telegram_text_from_links(message_text: str, link_dict: dict, max_excerpt_chars: int = 2200) -> str:
    """
    Lightweight destination-page enrichment for sparse Telegram bulletins (httpx 5s timeout,
    no Playwright, skips social/shortener/aggregator hosts) so Gemini/Groq captures real
    deadlines, batch eligibility, location, and stipend/CTC.
    """
    import httpx
    candidates = []
    if isinstance(link_dict, dict):
        candidates.extend(str(v) for v in link_dict.values() if v)
    for m in re.findall(r"https?://[^\s<>\"']+", message_text or ""):
        candidates.append(m)

    target_url = None
    for raw in candidates:
        clean = sanitize_and_validate_apply_url(raw)
        if not clean:
            continue
        low = clean.lower()
        if any(h in low for h in _SKIP_ENRICH_HOSTS):
            continue
        target_url = clean
        break

    if not target_url:
        return message_text

    try:
        with httpx.Client(timeout=5.0, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0"}) as client:
            resp = client.get(target_url)
            if resp.status_code != 200 or not resp.text:
                return message_text
            raw_html = resp.text[:40000]
            stripped = re.sub(r"(?is)<(script|style|noscript).*?>.*?</\1>", " ", raw_html)
            stripped = re.sub(r"(?s)<[^>]+>", " ", stripped)
            stripped = re.sub(r"\s+", " ", stripped).strip()
            if len(stripped) < 100:
                return message_text
            return f"{message_text}\n\n[Destination Page Excerpt ({target_url})]:\n{stripped[:max_excerpt_chars]}"
    except Exception:
        return message_text


def process_telegram_message(message_text, link_dict, source_name, source_identifier):
    # Pre-LLM Heuristic: filter non-career messages, promo/course spam, and cross-channel duplicate forwards
    if not is_career_relevant(message_text):
        print(f"[Heuristic Filter] Message from {source_name} dropped (non-career or promo spam). Skipping LLM.")
        return
    if is_duplicate_forward(message_text, link_dict):
        print(f"[Forward Dedup] Identical post from {source_name} already evaluated in last 24h. Skipping LLM.")
        return

    print(f"Processing new Telegram message from {source_name} ({source_identifier})...")
    db = get_db()
    
    # Find all users tracking this source
    # The source_identifier is typically t.me/username or similar, we'll try a fuzzy match or exact match
    res_sources = db.table('sources').select('user_id').eq('source_type', 'TELEGRAM').ilike('url_or_identifier', f"%{source_identifier}%").execute()
    
    if not res_sources.data:
        print(f"No users tracking this source identifier: {source_identifier}. Skipping.")
        return
        
    # Get distinct user_ids
    user_ids = list(set([s['user_id'] for s in res_sources.data]))
    print(f"Found {len(user_ids)} users tracking {source_identifier}.")
    
    # Enrich sparse Telegram text from the destination job page (once per message, 5s timeout)
    enriched_text = enrich_telegram_text_from_links(message_text, link_dict)

    for user_id in user_ids:
        print(f"\n--- Evaluating Telegram message for user: {user_id} ---")
        profile_res = db.table('user_profiles').select('*').eq('user_id', user_id).execute()
        schedule_res = db.table('user_schedules').select('*').eq('user_id', user_id).execute()
        
        if not profile_res.data:
            print(f"No profile found for user {user_id}. Skipping.")
            continue
            
        profile = profile_res.data[0]
        schedule = schedule_res.data

        muted_kw = matches_muted_keywords(profile, enriched_text, source_name)
        if muted_kw:
            print(f"[Muted] Skipped due to user dealbreaker keyword: '{muted_kw}' (user={user_id})")
            continue
        
        try:
            evaluated_jobs = extract_and_evaluate_opportunities(
                raw_text=enriched_text,
                link_dict=json.dumps(link_dict),
                profile=profile,
                schedule=schedule,
                source_url=f"https://t.me/{source_identifier}",
                source_name=source_name
            )
            print(f"Gemini returned {len(evaluated_jobs)} evaluated opportunities for user {user_id}.")
            
            for eval_job in evaluated_jobs:
                is_official = bool(eval_job.is_official_source)
                if eval_job.apply_url:
                    resolved_url, detected_official = resolve_opportunity_url(eval_job.apply_url)
                    sanitized = sanitize_and_validate_apply_url(resolved_url, category=eval_job.category)
                    if not sanitized:
                        print(f"[URL Guard] Dropped invalid/blocked apply_url from Telegram: {eval_job.apply_url!r}")
                        continue
                    eval_job.apply_url = sanitized
                    is_official = is_official or detected_official

                if eval_job.tags is None:
                    eval_job.tags = []
                if "Telegram ✈️" not in eval_job.tags:
                    eval_job.tags.append("Telegram ✈️")
                    
                opportunity_record = {
                    'user_id': user_id,
                    'title': eval_job.title,
                    'company': eval_job.company,
                    'description': eval_job.description,
                    'source_url': f"https://t.me/{source_identifier}",
                    'apply_url': eval_job.apply_url,
                    'match_score': eval_job.match_score,
                    'schedule_conflict': eval_job.schedule_conflict,
                    'schedule_conflict_reason': eval_job.schedule_conflict_reason,
                    'legitimacy_score': eval_job.legitimacy_score,
                    'fraud_risk_score': eval_job.fraud_risk_score,
                    'credibility_flags': eval_job.credibility_flags,
                    'pros': eval_job.pros,
                    'cons': eval_job.cons,
                    'raw_text': f"Extracted via {source_name} (Telegram)",
                    'source_name': f"Telegram: {source_name}",
                    'source_tier': "TIER_1_TRUSTED",
                    'category': eval_job.category,
                    'tags': eval_job.tags,
                    'status': 'INBOX',
                    'eligible_batches': eval_job.eligible_batches,
                    'stipend_or_ctc': eval_job.stipend_or_ctc,
                    'application_deadline': eval_job.application_deadline,
                    'exam_date': eval_job.exam_date,
                    'is_official_source': is_official,
                    'matched_resume_track': getattr(eval_job, 'matched_resume_track', None),
                    'telegram_notified': False,
                }
                
                if is_expired_deadline(eval_job.application_deadline):
                    print(f"[Expired Guard] Skipping expired opportunity '{eval_job.title}' (deadline: {eval_job.application_deadline}).")
                    continue

                is_duplicate = is_fuzzy_duplicate(db, user_id, eval_job.title, eval_job.company, eval_job.apply_url)
                
                # Step 3: Insert or Skip
                if not is_duplicate:
                    ins = db.table('opportunities').insert(opportunity_record).execute()
                    if ins.data:
                        opportunity_record['id'] = ins.data[0]['id']
                    print(f"Successfully inserted Telegram Job '{eval_job.title}' for user {user_id}.")
                    notify_new_opportunity_sync(db, opportunity_record, profile)
                else:
                    print(f"Job '{eval_job.title}' at '{eval_job.company}' already exists for user {user_id}. Skipping duplicate.")
                    
        except Exception as e:
            import traceback
            traceback.print_exc()
            print(f"Error evaluating Telegram message from {source_name} for user {user_id}: {repr(e)}")

async def start_telegram_listener():
    if not API_ID or not API_HASH:
        print("Telegram Listener: TELEGRAM_API_ID or TELEGRAM_API_HASH not set.")
        return

    session_string = os.getenv("TELEGRAM_SESSION_STRING")

    if session_string:
        # Cloud production mode
        client = TelegramClient(StringSession(session_string), API_ID, API_HASH)
    else:
        # Local development fallback
        session_path = os.path.join(os.path.dirname(__file__), 'career_agent.session')
        if not os.path.exists(session_path):
            print(f"Telegram Listener: Session file not found at {session_path}.")
            return
        client = TelegramClient(os.path.join(os.path.dirname(__file__), 'career_agent'), API_ID, API_HASH)
    
    print("Telegram Listener: Starting daemon...")
    await client.connect()
    
    if not await client.is_user_authorized():
        print("Telegram Listener: User is not authorized. Please run scripts/loginScript.py or set TELEGRAM_SESSION_STRING.")
        await client.disconnect()
        return

    # Fetch dynamic channels from database
    db = get_db()
    try:
        response = db.table('sources').select('url_or_identifier').eq('source_type', 'TELEGRAM').execute()
        dynamic_channels = [source['url_or_identifier'] for source in response.data]
    except Exception as e:
        print(f"Telegram Listener: Failed to fetch channels from DB: {e}")
        dynamic_channels = []

    if not dynamic_channels:
        print("Telegram Listener: No Telegram sources found in the database. Exiting.")
        await client.disconnect()
        return

    print(f"Telegram Listener: Successfully connected. Listening to channels: {dynamic_channels}")
    
    @client.on(events.NewMessage(chats=dynamic_channels))
    async def handler(event):
        msg = event.message
        text = msg.message
        if not text:
            return
            
        source_name = "Unknown Channel"
        source_identifier = "Unknown"
        if event.chat:
            chat_title = getattr(event.chat, 'title', None)
            chat_username = getattr(event.chat, 'username', None)
            source_name = chat_title or chat_username or "Unknown Channel"
            source_identifier = chat_username or chat_title or "Unknown"
            
        # Extract links
        link_dict = {}
        if msg.entities:
            for entity in msg.entities:
                if isinstance(entity, MessageEntityTextUrl):
                    link_text = text[entity.offset : entity.offset + entity.length]
                    link_dict[link_text] = entity.url
                elif isinstance(entity, MessageEntityUrl):
                    url = text[entity.offset : entity.offset + entity.length]
                    link_dict[url] = url

        # Process in thread to avoid blocking the event loop
        await asyncio.to_thread(process_telegram_message, text, link_dict, source_name, source_identifier)
        
    # Wait until disconnected
    await client.run_until_disconnected()

if __name__ == "__main__":
    import asyncio
    asyncio.run(start_telegram_listener())

