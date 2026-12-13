from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI, HTTPException, BackgroundTasks, UploadFile, File, Form, Request, Body
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from typing import List, Literal, Optional
import os
from urllib.parse import urlparse
import re
from contextlib import asynccontextmanager
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from supabase import create_client, Client
from models import OpportunityInput, OpportunityEvaluation, SourceInput, FormPreferences
from services import (
    extract_and_evaluate_opportunities,
    synthesize_directive,
    refine_directive,
    generate_cold_outreach,
    generate_prep_analysis,
    generate_tailored_bullets,
    prepare_resume_tracks,
    audit_resume_ats,
    is_expired_deadline,
    capture_manual_opportunity,
)
import sys
import traceback
import subprocess
import pymupdf as fitz # PyMuPDF
from notifier import (
    send_whatsapp_alert,
    notify_new_opportunity_sync,
    async_send_telegram_bot_alert,
    async_send_telegram_text,
)
from scraper.ai_search_agent import run_agentic_search
from scraper.telegram_listener import start_telegram_listener
from scraper.exam_radar import run_exam_radar
from scraper.link_resolver import resolve_opportunity_url
from scraper.ats_poller import (
    run_ats_poller_for_all_users,
    poll_ats_sources_for_user,
    test_ats_board,
    parse_ats_url,
)
import asyncio
import threading
from datetime import datetime, timezone, timedelta

from auth import get_current_user, create_access_token, verify_password, get_password_hash
from fastapi import Depends
from fastapi.security import OAuth2PasswordRequestForm

def start_agentic_search_sync():
    import asyncio
    import sys
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.run(run_agentic_search())

def run_exam_radar_sync():
    asyncio.run(run_exam_radar())

def run_ats_poller_sync():
    asyncio.run(run_ats_poller_for_all_users())

def run_ats_poller_for_user_sync(user_id: str):
    supabase = get_db()
    prof_res = supabase.table('user_profiles').select('*').eq('user_id', user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}
    schedule = (supabase.table('user_schedules').select('*').eq('user_id', user_id).execute()).data or []
    asyncio.run(poll_ats_sources_for_user(supabase, user_id, profile, schedule))

_outbox_sweep_lock = threading.Lock()
_deadline_sweep_lock = threading.Lock()
_followup_sweep_lock = threading.Lock()
_event_sweep_lock = threading.Lock()

def run_telegram_outbox_retry_sweep():
    """Retries recent (72h) un-notified opportunities capped at 10 items per sweep."""
    if not _outbox_sweep_lock.acquire(blocking=False):
        return
    try:
        supabase = get_db()
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat()
        pending = (
            supabase.table('opportunities')
            .select('*')
            .eq('telegram_notified', False)
            .gte('created_at', cutoff)
            .order('created_at', desc=True)
            .limit(10)
            .execute()
        )
        items = pending.data or []
        if not items:
            return
        print(f"[Outbox Sweep] Retrying {len(items)} pending Telegram notifications...")
        profiles_cache = {}
        for opp in items:
            uid = opp.get('user_id')
            if uid not in profiles_cache:
                p_res = supabase.table('user_profiles').select('*').eq('user_id', uid).execute()
                profiles_cache[uid] = p_res.data[0] if p_res.data else {}
            prof = profiles_cache[uid]
            min_score = prof.get('min_alert_score')
            if min_score is None:
                min_score = 60
            if (opp.get('match_score') or 0) < min_score:
                supabase.table('opportunities').update({'telegram_notified': True}).eq('id', opp['id']).execute()
                continue
            chat_id = prof.get('telegram_chat_id') or os.getenv("TELEGRAM_USER_CHAT_ID")
            msg_id = asyncio.run(async_send_telegram_bot_alert(opp, chat_id=chat_id, profile=prof))
            if msg_id:
                supabase.table('opportunities').update({'telegram_notified': True}).eq('id', opp['id']).execute()
    except Exception as e:
        print(f"[Outbox Sweep Warning] {e}")
    finally:
        _outbox_sweep_lock.release()

def run_deadline_reminder_sweep():
    """Sends 48-hour Telegram deadline reminders for SAVED opportunities once."""
    if not _deadline_sweep_lock.acquire(blocking=False):
        return
    try:
        supabase = get_db()
        now = datetime.now(timezone.utc)
        horizon = (now + timedelta(hours=48)).isoformat()
        res = (
            supabase.table('opportunities')
            .select('*')
            .eq('status', 'SAVED')
            .eq('deadline_reminded', False)
            .gte('application_deadline', now.isoformat())
            .lte('application_deadline', horizon)
            .limit(10)
            .execute()
        )
        items = res.data or []
        if not items:
            return
        profiles_cache = {}
        for opp in items:
            uid = opp.get('user_id')
            if uid not in profiles_cache:
                p_res = supabase.table('user_profiles').select('*').eq('user_id', uid).execute()
                profiles_cache[uid] = p_res.data[0] if p_res.data else {}
            chat_id = profiles_cache[uid].get('telegram_chat_id') or os.getenv("TELEGRAM_USER_CHAT_ID")
            deadline_str = str(opp.get('application_deadline', ''))[:10]
            apply_url = opp.get('apply_url') or opp.get('source_url', '')
            msg = (
                f"⏰ **48-Hour Deadline Reminder!**\n\n"
                f"Your saved opportunity **{opp.get('title')}** at **{opp.get('company')}** closes on **{deadline_str}**.\n"
                f"👉 Apply here: {apply_url}"
            )
            msg_id = asyncio.run(async_send_telegram_text(msg, chat_id=chat_id))
            if msg_id:
                supabase.table('opportunities').update({'deadline_reminded': True}).eq('id', opp['id']).execute()
    except Exception as e:
        print(f"[Deadline Reminder Warning] {e}")
    finally:
        _deadline_sweep_lock.release()

def run_followup_nudge_sweep():
    """Sends 7-day Telegram follow-up nudges for APPLIED opportunities still in APPLIED stage (max 10)."""
    if not _followup_sweep_lock.acquire(blocking=False):
        return
    try:
        supabase = get_db()
        cutoff_7d = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
        res = (
            supabase.table('opportunities')
            .select('*')
            .eq('status', 'APPLIED')
            .eq('pipeline_stage', 'APPLIED')
            .eq('followup_reminded', False)
            .lte('applied_at', cutoff_7d)
            .limit(10)
            .execute()
        )
        items = res.data or []
        if not items:
            return
        profiles_cache = {}
        for opp in items:
            uid = opp.get('user_id')
            if uid not in profiles_cache:
                p_res = supabase.table('user_profiles').select('*').eq('user_id', uid).execute()
                profiles_cache[uid] = p_res.data[0] if p_res.data else {}
            chat_id = profiles_cache[uid].get('telegram_chat_id') or os.getenv("TELEGRAM_USER_CHAT_ID")
            msg = (
                f"👋 **7-Day Follow-Up Nudge**\n\n"
                f"You applied to **{opp.get('title')}** at **{opp.get('company')}** 7 days ago — "
                f"want a quick follow-up message?"
            )
            markup = {
                "inline_keyboard": [[
                    {"text": "✉️ Draft Follow-Up", "callback_data": f"followup:{opp['id']}"}
                ]]
            }
            msg_id = asyncio.run(async_send_telegram_text(msg, chat_id=chat_id, reply_markup=markup))
            if msg_id:
                supabase.table('opportunities').update({'followup_reminded': True}).eq('id', opp['id']).execute()
    except Exception as e:
        print(f"[Follow-Up Nudge Warning] {e}")
    finally:
        _followup_sweep_lock.release()

def run_event_reminder_sweep():
    """Sends 24-hour Telegram reminders for OA and INTERVIEW stages."""
    if not _event_sweep_lock.acquire(blocking=False):
        return
    try:
        supabase = get_db()
        now = datetime.now(timezone.utc)
        horizon = (now + timedelta(hours=24)).isoformat()
        res = (
            supabase.table('opportunities')
            .select('*')
            .in_('pipeline_stage', ['OA', 'INTERVIEW'])
            .eq('event_reminded', False)
            .gte('next_event_date', now.isoformat())
            .lte('next_event_date', horizon)
            .limit(10)
            .execute()
        )
        items = res.data or []
        if not items:
            return
        profiles_cache = {}
        for opp in items:
            uid = opp.get('user_id')
            if uid not in profiles_cache:
                p_res = supabase.table('user_profiles').select('*').eq('user_id', uid).execute()
                profiles_cache[uid] = p_res.data[0] if p_res.data else {}
            chat_id = profiles_cache[uid].get('telegram_chat_id') or os.getenv("TELEGRAM_USER_CHAT_ID")
            stage = opp.get('pipeline_stage') or 'OA'
            event_dt = str(opp.get('next_event_date', ''))[:16].replace('T', ' ')
            notes = (opp.get('user_notes') or '').strip()
            msg_lines = [
                f"🚨 **Upcoming {stage} Reminder (Next 24h)!**",
                f"💼 **{opp.get('title')}** at **{opp.get('company')}**",
                f"📅 Scheduled: **{event_dt} UTC**",
            ]
            if notes:
                msg_lines.append(f"📝 Notes: {notes}")
            msg_id = asyncio.run(async_send_telegram_text("\n".join(msg_lines), chat_id=chat_id))
            if msg_id:
                supabase.table('opportunities').update({'event_reminded': True}).eq('id', opp['id']).execute()
    except Exception as e:
        print(f"[Event Reminder Warning] {e}")
    finally:
        _event_sweep_lock.release()

def run_morning_digest_sweep():
    """Sends a daily morning digest of Top 3 matches + Closing Soon deadlines."""
    try:
        supabase = get_db()
        profiles = supabase.table('user_profiles').select('*').eq('daily_digest_enabled', True).execute().data or []
        cutoff_24h = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        for prof in profiles:
            uid = prof.get('user_id')
            chat_id = prof.get('telegram_chat_id') or os.getenv("TELEGRAM_USER_CHAT_ID")
            top_res = (
                supabase.table('opportunities')
                .select('title, company, match_score, category, application_deadline')
                .eq('user_id', uid)
                .gte('created_at', cutoff_24h)
                .gte('match_score', prof.get('min_alert_score') or 60)
                .order('match_score', desc=True)
                .limit(3)
                .execute()
            )
            top_items = top_res.data or []
            if not top_items:
                continue
            lines = ["☀️ **Your Daily Career & Exam Digest:**\n"]
            for i, item in enumerate(top_items, 1):
                dl = f" (Closes {str(item['application_deadline'])[:10]})" if item.get('application_deadline') else ""
                lines.append(f"{i}. **{item['title']}** @ {item['company']} — **{item['match_score']}/100**{dl}")
            lines.append("\nTap `/recent` or `/exams` to triage directly here!")
            asyncio.run(async_send_telegram_text("\n".join(lines), chat_id=chat_id))
    except Exception as e:
        print(f"[Morning Digest Warning] {e}")

def run_scrapers_isolated():
    scraper_path = os.path.join(os.path.dirname(__file__), "scraper", "playwright_scraper.py")
    backend_dir = os.path.dirname(__file__)
    subprocess.Popen([sys.executable, scraper_path], cwd=backend_dir)

scheduler = AsyncIOScheduler()

def check_scheduler_state(trigger_tasks=True, background_tasks: BackgroundTasks = None):
    try:
        supabase = get_db()
        state_res = supabase.table('system_state').select('*').eq('id', 'singleton').execute()
        
        now = datetime.now(timezone.utc)
        needs_sync = True
        needs_crawl = True
        needs_exam_radar = True
        needs_digest = True
        needs_ats = True
        state = state_res.data[0] if (state_res and state_res.data) else {}
        
        last_sync = state.get('last_sync_timestamp')
        last_crawl = state.get('last_deep_crawl_timestamp')
        last_exam = state.get('last_exam_radar_timestamp')
        last_digest = state.get('last_digest_timestamp')
        last_ats = state.get('last_ats_sync_timestamp')
        
        if last_sync:
            last_sync_time = datetime.fromisoformat(last_sync)
            if (now - last_sync_time).total_seconds() < 24 * 3600:
                needs_sync = False
                
        if last_crawl:
            last_crawl_time = datetime.fromisoformat(last_crawl)
            if (now - last_crawl_time).total_seconds() < 7 * 24 * 3600:
                needs_crawl = False

        if last_exam:
            last_exam_time = datetime.fromisoformat(last_exam)
            if (now - last_exam_time).total_seconds() < 12 * 3600:
                needs_exam_radar = False

        if last_digest:
            last_digest_time = datetime.fromisoformat(last_digest)
            if (now - last_digest_time).total_seconds() < 24 * 3600:
                needs_digest = False

        if last_ats:
            last_ats_time = datetime.fromisoformat(last_ats)
            if (now - last_ats_time).total_seconds() < 6 * 3600:
                needs_ats = False
        
        if trigger_tasks and (needs_sync or needs_crawl or needs_exam_radar or needs_digest or needs_ats):
            new_state = {
                'id': 'singleton',
                'last_sync_timestamp': now.isoformat() if needs_sync else last_sync,
                'last_deep_crawl_timestamp': now.isoformat() if needs_crawl else last_crawl,
                'last_exam_radar_timestamp': now.isoformat() if needs_exam_radar else last_exam,
                'last_digest_timestamp': now.isoformat() if needs_digest else last_digest,
                'last_ats_sync_timestamp': now.isoformat() if needs_ats else last_ats,
            }
            supabase.table('system_state').upsert(new_state).execute()
            
            if needs_sync:
                print("[Scheduler] Triggering Daily Web Scrape (Playwright)...")
                if background_tasks:
                    background_tasks.add_task(run_scrapers_isolated)
                else:
                    run_scrapers_isolated()
            if needs_crawl:
                print("[Scheduler] Triggering Weekly Deep Search (Agentic Search)...")
                if background_tasks:
                    background_tasks.add_task(start_agentic_search_sync)
                else:
                    asyncio.create_task(run_agentic_search())
            if needs_exam_radar:
                print("[Scheduler] Triggering 12h Official Exam Radar...")
                if background_tasks:
                    background_tasks.add_task(run_exam_radar_sync)
                else:
                    asyncio.create_task(run_exam_radar())
            if needs_ats:
                print("[Scheduler] Triggering 6h Direct ATS Poller...")
                if background_tasks:
                    background_tasks.add_task(run_ats_poller_sync)
                else:
                    asyncio.create_task(run_ats_poller_for_all_users())
            if needs_digest:
                if background_tasks:
                    background_tasks.add_task(run_morning_digest_sweep)

        # Always run lightweight outbox retry, 48h deadline, 7d follow-up & 24h event reminder checks
        if trigger_tasks:
            sweep_fns = (
                run_telegram_outbox_retry_sweep,
                run_deadline_reminder_sweep,
                run_followup_nudge_sweep,
                run_event_reminder_sweep,
                run_due_agent_search_schedules,
            )
            if background_tasks:
                for fn in sweep_fns:
                    background_tasks.add_task(fn)
            else:
                try:
                    loop = asyncio.get_running_loop()
                    for fn in sweep_fns:
                        loop.create_task(asyncio.to_thread(fn))
                except RuntimeError:
                    for fn in sweep_fns:
                        fn()
                    
        return {"needs_sync": needs_sync, "needs_crawl": needs_crawl, "needs_exam_radar": needs_exam_radar, "state": state}
    except Exception as e:
        print(f"[Scheduler Warning] Failed checking state: {e}")
        return {"error": str(e)}

def cleanup_expired_opportunities(days: int = 30) -> int:
    try:
        supabase = get_db()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        res = supabase.table('opportunities').delete().lt('created_at', cutoff).execute()
        count = len(res.data) if res.data else 0
        if count > 0:
            print(f"[Retention Policy] Successfully purged {count} opportunities older than {days} days (cutoff: {cutoff}).")
        else:
            print(f"[Retention Policy] No opportunities older than {days} days found to purge.")
        return count
    except Exception as e:
        print(f"[Retention Policy Error] Failed to delete expired opportunities: {e}")
        return 0

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Check for Telegram session and start listener
    session_string = os.getenv("TELEGRAM_SESSION_STRING")
    session_path = os.path.join(os.path.dirname(__file__), "scraper", "career_agent.session")
    
    if session_string or os.path.exists(session_path):
        asyncio.create_task(start_telegram_listener())
    else:
        print("WARNING: Telegram ingestion disabled. Run 'loginScript.py' to authenticate or set TELEGRAM_SESSION_STRING.")
        
    # Register Telegram Bot API Webhook on Render/cloud, or run MTProto listener locally
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    render_url = os.getenv("RENDER_EXTERNAL_URL") or os.getenv("TELEGRAM_WEBHOOK_URL")
    webhook_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET")
    if bot_token and render_url:
        webhook_url = f"{render_url.rstrip('/')}/telegram/webhook"
        try:
            import httpx
            payload = {"url": webhook_url}
            if webhook_secret:
                payload["secret_token"] = webhook_secret
            async with httpx.AsyncClient(timeout=10.0) as client:
                r = await client.post(
                    f"https://api.telegram.org/bot{bot_token}/setWebhook",
                    json=payload,
                )
                print(f"[Telegram Webhook] setWebhook -> {webhook_url} (HTTP {r.status_code})")
        except Exception as e:
            print(f"[Telegram Webhook Warning] Could not register webhook: {e}")
    elif bot_token:
        try:
            from bot_service import start_bot_service
            asyncio.create_task(start_bot_service())
        except Exception as e:
            print(f"[Bot Service Warning] Could not start Telegram Bot Service: {e}")
        
    # Start Autonomous APScheduler (checks every 30 mins, outbox every 5 mins, 24h retention purge)
    try:
        scheduler.add_job(check_scheduler_state, 'interval', minutes=30)
        scheduler.add_job(run_telegram_outbox_retry_sweep, 'interval', minutes=5)
        scheduler.add_job(cleanup_expired_opportunities, 'interval', hours=24, args=[30])
        scheduler.start()
        print("[Scheduler] Autonomous APScheduler started (Daily Sync, Weekly Deep Crawl & 30-Day Purge active).")
        # Trigger initial schedule check and cleanup in background
        asyncio.get_event_loop().call_soon(check_scheduler_state)
        asyncio.get_event_loop().call_soon(cleanup_expired_opportunities, 30)
    except Exception as e:
        print(f"[Scheduler Warning] Could not start APScheduler: {e}")

    yield

    try:
        scheduler.shutdown()
    except Exception:
        pass

app = FastAPI(title="AI Career Opportunity Filter API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=".*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/")
def root():
    return {
        "status": "online",
        "message": "AI Career Opportunity Filter API is running.",
        "docs_url": "/docs"
    }

@app.post("/telegram/webhook")
async def telegram_webhook(request: Request, background_tasks: BackgroundTasks):
    """Receives Telegram Bot API updates (commands & inline button callbacks) asynchronously."""
    expected_secret = os.getenv("TELEGRAM_WEBHOOK_SECRET")
    if expected_secret:
        provided_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token") or ""
        if provided_secret != expected_secret:
            raise HTTPException(status_code=403, detail="Invalid webhook secret")

    try:
        update = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON payload")
    from bot_service import process_telegram_webhook_update
    background_tasks.add_task(process_telegram_webhook_update, update)
    return {"ok": True}

@app.get("/telegram/health")
def telegram_health(current_user_id: str = Depends(get_current_user)):
    """Returns Telegram webhook/secret configuration and pending outbox count for the user."""
    supabase = get_db()
    pending_res = (
        supabase.table('opportunities')
        .select('id')
        .eq('user_id', current_user_id)
        .eq('telegram_notified', False)
        .execute()
    )
    return {
        "webhook_configured": bool(os.getenv("RENDER_EXTERNAL_URL") or os.getenv("TELEGRAM_WEBHOOK_URL")),
        "secret_enabled": bool(os.getenv("TELEGRAM_WEBHOOK_SECRET")),
        "pending_outbox_count": len(pending_res.data or []),
    }

def get_db() -> Client:
    raw_url = os.getenv("SUPABASE_URL", "")
    raw_key = os.getenv("SUPABASE_KEY", "")

    # Aggressive sanitization: remove non-printable chars, quotes, and whitespace
    clean_url = re.sub(r'[^\x20-\x7E]', '', raw_url).strip().replace('"', '').replace("'", "")
    clean_key = re.sub(r'[^\x20-\x7E]', '', raw_key).strip().replace('"', '').replace("'", "")

    if not clean_url or not clean_key:
        raise HTTPException(status_code=500, detail="Database credentials missing")

    # Forcefully extract the supabase domain to bypass any malformed protocols or hidden trailing paths
    domain_match = re.search(r'([a-zA-Z0-9-]+\.supabase\.co)', clean_url)
    if domain_match:
        clean_url = f"https://{domain_match.group(1)}"
    else:
        # Fallback for custom domains
        parsed_url = urlparse(clean_url)
        if not parsed_url.scheme:
            clean_url = f"https://{clean_url}"
        elif parsed_url.scheme != 'https':
            clean_url = clean_url.replace(parsed_url.scheme + "://", "https://")

    print(f"Diagnostic - Cleaned URL host: {urlparse(clean_url).hostname}")

    return create_client(clean_url, clean_key)

class UserCreate(BaseModel):
    username: str
    password: str

@app.post("/register")
def register_user(user: UserCreate):
    supabase = get_db()
    
    # Check existing
    res = supabase.table('users').select('id').eq('username', user.username).execute()
    if res.data:
        raise HTTPException(status_code=400, detail="Username already registered")
        
    hashed_pw = get_password_hash(user.password)
    
    try:
        new_user = supabase.table('users').insert({
            'username': user.username,
            'hashed_password': hashed_pw
        }).execute()
        return {"message": "User registered successfully", "user_id": new_user.data[0]['id']}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/login")
def login(form_data: OAuth2PasswordRequestForm = Depends()):
    supabase = get_db()
    res = supabase.table('users').select('*').eq('username', form_data.username).execute()
    
    if not res.data:
        raise HTTPException(status_code=400, detail="Incorrect username or password")
        
    user = res.data[0]
    if not verify_password(form_data.password, user['hashed_password']):
        raise HTTPException(status_code=400, detail="Incorrect username or password")
        
    access_token = create_access_token(data={"sub": user['id']})
    return {"access_token": access_token, "token_type": "bearer"}

@app.post("/evaluate")
def evaluate_and_save(input_data: OpportunityInput, background_tasks: BackgroundTasks, current_user_id: str = Depends(get_current_user)):
    supabase = get_db()

    # 1. Fetch User Profile
    profile_response = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    profile_data = profile_response.data[0] if profile_response.data else {}
        
    # 2. Fetch User Schedule
    schedule_response = supabase.table('user_schedules').select('*').eq('user_id', current_user_id).execute()
    schedule_data = schedule_response.data

    # 3. Evaluate via LangChain + Gemini
    try:
        evaluations = extract_and_evaluate_opportunities(
            raw_text=input_data.raw_text, 
            link_dict="{}",
            profile=profile_data, 
            schedule=schedule_data,
            source_url=input_data.source_url or "Unknown",
            source_name=input_data.source_name
        )
        
        if not evaluations:
            raise ValueError("No valid opportunities extracted.")
            
        evaluation = evaluations[0]
        
        # Boost match_score if from a TIER_1_TRUSTED source
        if input_data.source_tier == "TIER_1_TRUSTED":
            evaluation.match_score = min(100, evaluation.match_score + 10)
            
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Evaluation failed: {str(e)}")

    # 4. Save to DB
    resolved_apply_url = input_data.apply_url or evaluation.apply_url
    is_official = bool(evaluation.is_official_source)
    if resolved_apply_url:
        resolved_apply_url, detected_official = resolve_opportunity_url(resolved_apply_url)
        is_official = is_official or detected_official

    opportunity_record = {
        'user_id': current_user_id,
        'title': evaluation.title,
        'company': evaluation.company,
        'description': evaluation.description,
        'source_url': input_data.source_url,
        'apply_url': resolved_apply_url,
        'match_score': evaluation.match_score,
        'schedule_conflict': evaluation.schedule_conflict,
        'schedule_conflict_reason': evaluation.schedule_conflict_reason,
        'legitimacy_score': evaluation.legitimacy_score,
        'fraud_risk_score': evaluation.fraud_risk_score,
        'credibility_flags': evaluation.credibility_flags,
        'cons': evaluation.cons,
        'pros': evaluation.pros,
        'raw_text': input_data.raw_text,
        'source_name': input_data.source_name,
        'source_tier': input_data.source_tier,
        'category': evaluation.category,
        'tags': evaluation.tags,
        'status': 'INBOX',
        'eligible_batches': evaluation.eligible_batches,
        'stipend_or_ctc': evaluation.stipend_or_ctc,
        'application_deadline': evaluation.application_deadline,
        'exam_date': evaluation.exam_date,
        'is_official_source': is_official,
        'telegram_notified': False,
    }
    is_duplicate = False
    
    # Step 1: Check by apply_url (if it exists)
    if resolved_apply_url:
        existing_url = supabase.table('opportunities').select('id').eq('user_id', current_user_id).eq('apply_url', resolved_apply_url).execute()
        if existing_url.data:
            is_duplicate = True
            
    # Step 2: Check by Title + Company (Fallback)
    if not is_duplicate:
        existing_tc = supabase.table('opportunities').select('id').eq('user_id', current_user_id).eq('title', evaluation.title).eq('company', evaluation.company).execute()
        if existing_tc.data:
            is_duplicate = True
            
    # Step 3: Insert or Skip
    if not is_duplicate:
        db_result = supabase.table('opportunities').insert(opportunity_record).execute()
        db_record = db_result.data[0]
        background_tasks.add_task(notify_new_opportunity_sync, supabase, db_record, profile_data)
    else:
        print(f"Job '{evaluation.title}' at '{evaluation.company}' already exists. Skipping duplicate.")
        existing_record = supabase.table('opportunities').select('*').eq('user_id', current_user_id).eq('title', evaluation.title).eq('company', evaluation.company).execute()
        db_record = existing_record.data[0] if existing_record.data else opportunity_record
    
    return {"message": "Successfully evaluated and saved", "evaluation": evaluation.model_dump(), "db_record": db_record}

@app.get("/opportunities/insights")
def get_opportunities_insights(current_user_id: str = Depends(get_current_user)):
    """Returns application funnel counts and top 5 missing keywords from the last 30 days."""
    from collections import Counter
    supabase = get_db()
    rows = (
        supabase.table('opportunities')
        .select('status, pipeline_stage, match_score, prep_analysis, created_at')
        .eq('user_id', current_user_id)
        .execute()
    ).data or []

    funnel = {
        "total_applied": 0,
        "applied": 0,
        "oa": 0,
        "interview": 0,
        "offer": 0,
        "rejected": 0,
    }
    cutoff_30d = datetime.now(timezone.utc) - timedelta(days=30)
    skill_counts: Counter = Counter()
    display_case: dict[str, str] = {}

    for row in rows:
        if row.get('status') == 'APPLIED':
            funnel["total_applied"] += 1
            stage = (row.get('pipeline_stage') or 'APPLIED').upper()
            if stage == 'OA':
                funnel["oa"] += 1
            elif stage == 'INTERVIEW':
                funnel["interview"] += 1
            elif stage == 'OFFER':
                funnel["offer"] += 1
            elif stage == 'REJECTED':
                funnel["rejected"] += 1
            else:
                funnel["applied"] += 1

        if (row.get('match_score') or 0) >= 60:
            created_raw = row.get('created_at')
            in_window = True
            if created_raw:
                try:
                    dt = datetime.fromisoformat(str(created_raw).replace('Z', '+00:00'))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    in_window = dt >= cutoff_30d
                except Exception:
                    in_window = True
            if in_window:
                prep = row.get('prep_analysis') or {}
                for kw in (prep.get('missing_skills_or_topics') or []):
                    cleaned = str(kw or '').strip()
                    if not cleaned:
                        continue
                    key = cleaned.lower()
                    display_case.setdefault(key, cleaned)
                    skill_counts[key] += 1

    top_skills = [
        {"keyword": display_case[k], "count": cnt}
        for k, cnt in skill_counts.most_common(5)
    ]
    return {"funnel": funnel, "top_missing_skills": top_skills}

@app.get("/opportunities")
def get_opportunities(include_low_matches: bool = False, current_user_id: str = Depends(get_current_user)):
    try:
        supabase = get_db()
            
        # Fetch all, sorted by match_score desc
        result = supabase.table('opportunities').select('*').eq('user_id', current_user_id).order('match_score', desc=True).execute()
        
        min_threshold = 10 if include_low_matches else 60
        filtered_opportunities = []
        for opp in result.data:
            score = opp.get('match_score') or 0
            if score >= min_threshold:
                filtered_opportunities.append(opp)
                
        return {"opportunities": filtered_opportunities}
    except Exception as e:
        import sys
        sys.stderr.write(f"\n[API ERROR] {traceback.format_exc()}\n")
        
        raw_url = os.getenv("SUPABASE_URL", "")
        sys.stderr.write(f"Diagnostic - SUPABASE_URL raw length: {len(raw_url)}\n")
        sys.stderr.write(f"Diagnostic - SUPABASE_URL raw repr: {repr(raw_url)}\n")
        
        # Reproduce the cleaning logic to show exactly what is being sent to the client
        clean_url = re.sub(r'[^\x20-\x7E]', '', raw_url).strip().replace('"', '').replace("'", "")
        domain_match = re.search(r'([a-zA-Z0-9-]+\.supabase\.co)', clean_url)
        if domain_match:
            clean_url = f"https://{domain_match.group(1)}"
        else:
            parsed_url = urlparse(clean_url)
            if not parsed_url.scheme:
                clean_url = f"https://{clean_url}"
            elif parsed_url.scheme != 'https':
                clean_url = clean_url.replace(parsed_url.scheme + "://", "https://")
                
            sys.stderr.write(f"Diagnostic - Clean URL given to client: {repr(clean_url)}\n")
        sys.stderr.flush()
        
        raise HTTPException(status_code=500, detail=str(e))

class OpportunityStatusUpdate(BaseModel):
    status: str # 'INBOX', 'SAVED', 'APPLIED', 'DISMISSED'

@app.patch("/opportunities/{opportunity_id}/status")
def update_opportunity_status(
    opportunity_id: str, 
    update_data: OpportunityStatusUpdate, 
    current_user_id: str = Depends(get_current_user)
):
    valid_statuses = {'INBOX', 'SAVED', 'APPLIED', 'DISMISSED'}
    new_status = update_data.status.upper().strip()
    if new_status not in valid_statuses:
        raise HTTPException(status_code=400, detail=f"Invalid status. Must be one of: {valid_statuses}")
        
    supabase = get_db()
    existing_res = supabase.table('opportunities').select('id, applied_at').eq('id', opportunity_id).eq('user_id', current_user_id).execute()
    if not existing_res.data:
        raise HTTPException(status_code=404, detail="Opportunity not found")

    update_payload = {'status': new_status}
    if new_status == 'APPLIED':
        update_payload['pipeline_stage'] = 'APPLIED'
        if not existing_res.data[0].get('applied_at'):
            update_payload['applied_at'] = datetime.now(timezone.utc).isoformat()

    res = supabase.table('opportunities').update(update_payload).eq('id', opportunity_id).eq('user_id', current_user_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Opportunity not found")
        
    return {"message": "Status updated successfully", "opportunity": res.data[0]}


class OpportunityCrmUpdate(BaseModel):
    pipeline_stage: Optional[Literal['APPLIED', 'OA', 'INTERVIEW', 'OFFER', 'REJECTED']] = None
    next_event_date: Optional[str] = None
    user_notes: Optional[str] = None

@app.patch("/opportunities/{opportunity_id}/crm")
def update_opportunity_crm(
    opportunity_id: str,
    crm_data: OpportunityCrmUpdate,
    current_user_id: str = Depends(get_current_user),
):
    """Updates CRM pipeline stage, next OA/Interview date, and user notes."""
    supabase = get_db()
    existing_res = supabase.table('opportunities').select('*').eq('id', opportunity_id).eq('user_id', current_user_id).execute()
    if not existing_res.data:
        raise HTTPException(status_code=404, detail="Opportunity not found")

    existing = existing_res.data[0]
    payload: dict = {}

    if crm_data.pipeline_stage is not None:
        payload['pipeline_stage'] = crm_data.pipeline_stage

    if crm_data.user_notes is not None:
        payload['user_notes'] = crm_data.user_notes

    if crm_data.next_event_date is not None:
        cleaned_date = crm_data.next_event_date.strip()
        if not cleaned_date:
            payload['next_event_date'] = None
        else:
            try:
                parsed_dt = datetime.fromisoformat(cleaned_date.replace('Z', '+00:00'))
                if parsed_dt.tzinfo is None:
                    parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
                payload['next_event_date'] = parsed_dt.isoformat()
                if parsed_dt > datetime.now(timezone.utc) and payload['next_event_date'] != existing.get('next_event_date'):
                    payload['event_reminded'] = False
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid next_event_date format. Use ISO 8601.")

    if not payload:
        return {"message": "No CRM changes provided", "opportunity": existing}

    res = supabase.table('opportunities').update(payload).eq('id', opportunity_id).eq('user_id', current_user_id).execute()
    if not res.data:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    return {"message": "CRM updated successfully", "opportunity": res.data[0]}

class OutreachRequest(BaseModel):
    tone: Literal["linkedin_dm", "referral_request", "cold_email"] = "linkedin_dm"
    force_refresh: bool = False

class PrepRequest(BaseModel):
    force_refresh: bool = False

@app.post("/opportunities/{opportunity_id}/outreach")
@app.post("/opportunities/{opportunity_id}/generate-outreach")
def generate_outreach_endpoint(
    opportunity_id: str,
    input_data: OutreachRequest = Body(default_factory=OutreachRequest),
    current_user_id: str = Depends(get_current_user)
):
    supabase = get_db()
    opp_res = supabase.table('opportunities').select('*').eq('id', opportunity_id).eq('user_id', current_user_id).execute()
    if not opp_res.data:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    opportunity = opp_res.data[0]

    # Return cached draft only when default tone & not force_refresh
    if not input_data.force_refresh and input_data.tone == "linkedin_dm" and opportunity.get('cold_outreach_draft'):
        return {"draft": opportunity['cold_outreach_draft'], "tone": input_data.tone, "cached": True}

    prof_res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}

    try:
        draft = generate_cold_outreach(opportunity, profile, tone=input_data.tone)
        supabase.table('opportunities').update({'cold_outreach_draft': draft}).eq('id', opportunity_id).eq('user_id', current_user_id).execute()
        return {"draft": draft, "tone": input_data.tone, "cached": False}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate outreach pitch: {str(e)}")

@app.post("/opportunities/{opportunity_id}/prep")
def generate_prep_endpoint(
    opportunity_id: str,
    input_data: PrepRequest = Body(default_factory=PrepRequest),
    current_user_id: str = Depends(get_current_user)
):
    supabase = get_db()
    opp_res = supabase.table('opportunities').select('*').eq('id', opportunity_id).eq('user_id', current_user_id).execute()
    if not opp_res.data:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    opportunity = opp_res.data[0]

    if not input_data.force_refresh and opportunity.get('prep_analysis'):
        return {"prep": opportunity['prep_analysis'], "cached": True}

    prof_res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}

    try:
        prep = generate_prep_analysis(opportunity, profile)
        supabase.table('opportunities').update({'prep_analysis': prep}).eq('id', opportunity_id).eq('user_id', current_user_id).execute()
        return {"prep": prep, "cached": False}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate prep analysis: {str(e)}")

@app.post("/opportunities/{opportunity_id}/tailor-bullets")
def tailor_bullets_endpoint(
    opportunity_id: str,
    input_data: PrepRequest = Body(default_factory=PrepRequest),
    current_user_id: str = Depends(get_current_user),
):
    """Generates and caches 2 ATS-friendly tailored resume bullets inside prep_analysis.tailored_bullets."""
    supabase = get_db()
    opp_res = supabase.table('opportunities').select('*').eq('id', opportunity_id).eq('user_id', current_user_id).execute()
    if not opp_res.data:
        raise HTTPException(status_code=404, detail="Opportunity not found")
    opportunity = opp_res.data[0]

    prep_data = dict(opportunity.get('prep_analysis') or {})
    if not input_data.force_refresh and prep_data.get('tailored_bullets'):
        return {"bullets": prep_data['tailored_bullets'], "cached": True}

    prof_res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    profile = prof_res.data[0] if prof_res.data else {}

    try:
        bullets = generate_tailored_bullets(opportunity, profile)
        prep_data['tailored_bullets'] = bullets
        supabase.table('opportunities').update({'prep_analysis': prep_data}).eq('id', opportunity_id).eq('user_id', current_user_id).execute()
        return {"bullets": bullets, "cached": False}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to tailor resume bullets: {str(e)}")

class ManualOpportunityInput(BaseModel):
    url: Optional[str] = None
    raw_text: Optional[str] = None

@app.post("/opportunities/manual")
def create_manual_opportunity(input_data: ManualOpportunityInput, current_user_id: str = Depends(get_current_user)):
    """Captures a user-submitted URL or raw job text, evaluates it against their profile, and saves it."""
    if not (input_data.url and input_data.url.strip()) and not (input_data.raw_text and input_data.raw_text.strip()):
        raise HTTPException(status_code=400, detail="Provide a job URL or job description text.")
    supabase = get_db()
    try:
        saved = capture_manual_opportunity(
            db=supabase,
            user_id=current_user_id,
            url=input_data.url,
            raw_text=input_data.raw_text,
            source_name="Manual Capture",
        )
        return {"message": "Opportunity captured and scored", "opportunity": saved}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to capture opportunity: {str(e)}")

@app.post("/opportunities/cleanup")
def cleanup_user_inbox(current_user_id: str = Depends(get_current_user)):
    """Archives user's INBOX opportunities that are expired or below min_alert_score."""
    supabase = get_db()
    prof_res = supabase.table('user_profiles').select('min_alert_score').eq('user_id', current_user_id).execute()
    min_score = 60
    if prof_res.data and prof_res.data[0].get('min_alert_score') is not None:
        min_score = prof_res.data[0]['min_alert_score']

    inbox_rows = (
        supabase.table('opportunities')
        .select('id, match_score, application_deadline, status')
        .eq('user_id', current_user_id)
        .execute()
    ).data or []

    to_dismiss = []
    for row in inbox_rows:
        if (row.get('status') or 'INBOX') != 'INBOX':
            continue
        score = row.get('match_score') or 0
        if score < min_score or is_expired_deadline(row.get('application_deadline')):
            to_dismiss.append(row['id'])

    if to_dismiss:
        supabase.table('opportunities').update({'status': 'DISMISSED'}).in_('id', to_dismiss).eq('user_id', current_user_id).execute()

    return {"cleaned_count": len(to_dismiss)}

@app.api_route("/health", methods=["GET", "HEAD"])
def health_check(background_tasks: BackgroundTasks):
    try:
        supabase = get_db()
        # Microscopic DB ping to reset Supabase's 7-day inactivity timer
        supabase.table('opportunities').select('id').limit(1).execute()
        
        # Stateful Autonomous Scheduling
        try:
            check_scheduler_state(trigger_tasks=True, background_tasks=background_tasks)
        except Exception as e:
            # If system_state table doesn't exist yet or check fails, non-critical
            pass
            
        return {"status": "healthy", "database": "connected"}
    except Exception as e:
        # Return 500 if DB is unreachable so UptimeRobot alerts us
        from fastapi import HTTPException
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/sources")
def create_source(source: SourceInput, current_user_id: str = Depends(get_current_user)):
    supabase = get_db()
    
    detected_type = source.source_type
    detected_tier = source.source_tier
    if parse_ats_url(source.url_or_identifier):
        detected_type = "ATS"
        detected_tier = "TIER_1_TRUSTED"

    source_record = {
        'user_id': current_user_id,
        'name': source.name,
        'url_or_identifier': source.url_or_identifier,
        'source_type': detected_type,
        'source_tier': detected_tier
    }
    
    db_result = supabase.table('sources').insert(source_record).execute()
    return {"message": "Source created successfully", "source": db_result.data[0]}

class TestAtsInput(BaseModel):
    url: str

@app.post("/sources/test-ats")
async def test_ats_source(input_data: TestAtsInput, current_user_id: str = Depends(get_current_user)):
    try:
        return await test_ats_board(input_data.url)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"ATS test failed: {str(e)}")

@app.post("/sync-ats")
def sync_ats_sources(background_tasks: BackgroundTasks, current_user_id: str = Depends(get_current_user)):
    background_tasks.add_task(run_ats_poller_for_user_sync, current_user_id)
    return {"message": "Direct ATS sync started in background"}

CURATED_ATS_COMPANIES = [
    {"name": "Razorpay", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/razorpay", "category": "Fintech · Bengaluru / Remote"},
    {"name": "Postman", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/postman", "category": "DevTools · Bengaluru / Remote"},
    {"name": "BrowserStack", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/browserstack", "category": "DevTools · Mumbai / Remote"},
    {"name": "PhonePe", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/phonepe", "category": "Fintech · Bengaluru / Pune"},
    {"name": "Stripe", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/stripe", "category": "Fintech · Bengaluru / Remote"},
    {"name": "GitLab", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/gitlab", "category": "DevOps · Remote"},
    {"name": "Vercel", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/vercel", "category": "Cloud · Remote"},
    {"name": "Coinbase", "platform": "Greenhouse", "url": "https://boards.greenhouse.io/coinbase", "category": "Web3 · Remote India"},
    {"name": "CRED", "platform": "Lever", "url": "https://jobs.lever.co/cred", "category": "Fintech · Bengaluru"},
    {"name": "Groww", "platform": "Lever", "url": "https://jobs.lever.co/groww", "category": "Fintech · Bengaluru"},
    {"name": "Meesho", "platform": "Lever", "url": "https://jobs.lever.co/meesho", "category": "E-Commerce · Bengaluru"},
    {"name": "Swiggy", "platform": "Lever", "url": "https://jobs.lever.co/swiggy", "category": "Consumer · Bengaluru"},
    {"name": "Zepto", "platform": "Lever", "url": "https://jobs.lever.co/zepto", "category": "Quick Commerce · Mumbai / Bengaluru"},
    {"name": "Atlassian", "platform": "Lever", "url": "https://jobs.lever.co/atlassian", "category": "SaaS · Bengaluru / Remote"},
    {"name": "Linear", "platform": "Ashby", "url": "https://jobs.ashbyhq.com/linear", "category": "DevTools · Remote"},
    {"name": "NVIDIA", "platform": "Workday", "url": "https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite", "category": "AI & Systems · Pune / Bengaluru / Hyderabad"},
    {"name": "Adobe", "platform": "Workday", "url": "https://adobe.wd5.myworkdayjobs.com/external_experienced", "category": "Software · Bengaluru / Noida"},
    {"name": "Qualcomm", "platform": "Workday", "url": "https://qualcomm.wd5.myworkdayjobs.com/External", "category": "Systems · Hyderabad / Bengaluru"},
]

@app.get("/sources/curated-ats")
def get_curated_ats_directory(current_user_id: str = Depends(get_current_user)):
    """Returns a curated list of fresher-friendly tech company ATS boards."""
    return {"companies": CURATED_ATS_COMPANIES}

@app.get("/sources")
def get_sources(current_user_id: str = Depends(get_current_user)):
    supabase = get_db()
        
    result = supabase.table('sources').select('*').eq('user_id', current_user_id).execute()
    return {"sources": result.data}

@app.delete("/sources/{source_id}")
def delete_source(source_id: str, current_user_id: str = Depends(get_current_user)):
    supabase = get_db()
        
    supabase.table('sources').delete().eq('id', source_id).eq('user_id', current_user_id).execute()
    return {"message": "Source deleted successfully"}

@app.post("/sources/{source_id}/reset")
def reset_source_health(source_id: str, current_user_id: str = Depends(get_current_user)):
    """Resets failure counters and unpauses a user's source."""
    supabase = get_db()
    res = (
        supabase.table('sources')
        .update({'consecutive_failures': 0, 'last_error': None, 'is_paused': False})
        .eq('id', source_id)
        .eq('user_id', current_user_id)
        .execute()
    )
    if not res.data:
        raise HTTPException(status_code=404, detail="Source not found")
    return {"message": "Source health reset", "source": res.data[0]}

@app.post("/sync-sources")
def sync_sources(background_tasks: BackgroundTasks, current_user_id: str = Depends(get_current_user)):
    # Note: Triggering this manually will sync sources for all users in the background.
    background_tasks.add_task(run_scrapers_isolated)
    return {"message": "Sync started in background"}

@app.post("/search/run-agentic-search")
def run_agentic_search_endpoint(background_tasks: BackgroundTasks, current_user_id: str = Depends(get_current_user)):
    background_tasks.add_task(start_agentic_search_sync)
    return {"message": "Agentic search started in background"}

@app.post("/search/run-exam-radar")
def run_exam_radar_endpoint(background_tasks: BackgroundTasks, current_user_id: str = Depends(get_current_user)):
    background_tasks.add_task(run_exam_radar_sync)
    return {"message": "Official Exam Radar started in background"}

@app.post("/cleanup-expired")
def trigger_cleanup_expired(days: int = 30, current_user_id: str = Depends(get_current_user)):
    deleted_count = cleanup_expired_opportunities(days=days)
    return {
        "status": "success",
        "deleted_count": deleted_count,
        "retention_days": days
    }

@app.get("/profile")
def get_profile(current_user_id: str = Depends(get_current_user)):
    supabase = get_db()
    res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    if res.data:
        profile = res.data[0]
        return {
            "form_preferences": profile.get("form_preferences") or {},
            "raw_resume_text": profile.get("raw_resume_text") or "",
            "ai_filter_directive": profile.get("ai_filter_directive") or "",
            "graduation_batch": profile.get("graduation_batch") or "",
            "degree_branch": profile.get("degree_branch") or "",
            "experience_level": profile.get("experience_level") or "",
            "target_exam_tracks": profile.get("target_exam_tracks") or [],
            "telegram_chat_id": profile.get("telegram_chat_id") or "",
            "min_alert_score": profile.get("min_alert_score") if profile.get("min_alert_score") is not None else 60,
            "daily_digest_enabled": profile.get("daily_digest_enabled") if profile.get("daily_digest_enabled") is not None else True,
            "muted_keywords": profile.get("muted_keywords") if profile.get("muted_keywords") is not None else ["bond", "unpaid", "night shift", "service agreement"],
            "resume_tracks": profile.get("resume_tracks") or [],
            "quiet_hours_enabled": bool(profile.get("quiet_hours_enabled", False)),
            "quiet_hours_start": profile.get("quiet_hours_start") or "23:00",
            "quiet_hours_end": profile.get("quiet_hours_end") or "07:00",
            "resume_ats_audit": profile.get("resume_ats_audit"),
            "summary": []
        }
    return {
        "form_preferences": {},
        "raw_resume_text": "",
        "ai_filter_directive": "",
        "graduation_batch": "",
        "degree_branch": "",
        "experience_level": "",
        "target_exam_tracks": [],
        "telegram_chat_id": "",
        "min_alert_score": 60,
        "daily_digest_enabled": True,
        "muted_keywords": ["bond", "unpaid", "night shift", "service agreement"],
        "resume_tracks": [],
        "quiet_hours_enabled": False,
        "quiet_hours_start": "23:00",
        "quiet_hours_end": "07:00",
        "resume_ats_audit": None,
    }

class SynthesizeInput(BaseModel):
    preferences: dict
    resume_text: str = ""

@app.post("/profile/synthesize")
def synthesize_profile(input_data: SynthesizeInput, current_user_id: str = Depends(get_current_user)):
    try:
        synthesis = synthesize_directive(input_data.preferences, input_data.resume_text)
        return synthesis
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class RefineInput(BaseModel):
    current_summary: List[str]
    current_directive: str
    feedback: str

@app.post("/profile/refine")
def refine_profile(input_data: RefineInput, current_user_id: str = Depends(get_current_user)):
    try:
        synthesis = refine_directive(input_data.current_summary, input_data.current_directive, input_data.feedback)
        return synthesis
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class SaveProfileInput(BaseModel):
    form_preferences: dict
    raw_resume_text: str = ""
    ai_filter_directive: str = ""
    graduation_batch: str = ""
    degree_branch: str = ""
    experience_level: str = ""
    target_exam_tracks: List[str] = []
    telegram_chat_id: str = ""
    min_alert_score: int = 60
    daily_digest_enabled: bool = True
    muted_keywords: List[str] = []
    resume_tracks: List[dict] = []
    quiet_hours_enabled: bool = False
    quiet_hours_start: str = "23:00"
    quiet_hours_end: str = "07:00"

@app.post("/profile/save")
def save_profile(input_data: SaveProfileInput, current_user_id: str = Depends(get_current_user)):
    supabase = get_db()
    res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    
    cleaned_muted = [k.strip().lower() for k in (input_data.muted_keywords or []) if k and k.strip()]
    prepared_tracks = prepare_resume_tracks(input_data.resume_tracks)

    payload = {
        'form_preferences': input_data.form_preferences,
        'raw_resume_text': input_data.raw_resume_text,
        'ai_filter_directive': input_data.ai_filter_directive,
        'graduation_batch': input_data.graduation_batch,
        'degree_branch': input_data.degree_branch,
        'experience_level': input_data.experience_level,
        'target_exam_tracks': input_data.target_exam_tracks,
        'telegram_chat_id': input_data.telegram_chat_id,
        'min_alert_score': input_data.min_alert_score,
        'daily_digest_enabled': input_data.daily_digest_enabled,
        'muted_keywords': cleaned_muted,
        'resume_tracks': prepared_tracks,
        'quiet_hours_enabled': input_data.quiet_hours_enabled,
        'quiet_hours_start': input_data.quiet_hours_start or "23:00",
        'quiet_hours_end': input_data.quiet_hours_end or "07:00",
        'updated_at': datetime.now(timezone.utc).isoformat()
    }

    if res.data:
        db_result = supabase.table('user_profiles').update(payload).eq('user_id', current_user_id).execute()
    else:
        payload['user_id'] = current_user_id
        db_result = supabase.table('user_profiles').insert(payload).execute()
    return {"message": "Profile saved successfully", "profile": db_result.data[0]}

class TestTelegramInput(BaseModel):
    telegram_chat_id: Optional[str] = None

@app.post("/profile/test-telegram")
async def test_telegram_alert(
    input_data: TestTelegramInput = Body(default_factory=TestTelegramInput),
    current_user_id: str = Depends(get_current_user),
):
    """Sends a quick test alert to the user's configured Telegram Chat ID."""
    supabase = get_db()
    target_chat = (input_data.telegram_chat_id or "").strip()
    if not target_chat:
        res = supabase.table('user_profiles').select('telegram_chat_id').eq('user_id', current_user_id).execute()
        if res.data:
            target_chat = (res.data[0].get('telegram_chat_id') or "").strip()
    if not target_chat:
        raise HTTPException(status_code=400, detail="Please enter and save a Telegram Chat ID first.")

    msg = (
        "✅ **Test Alert from AI Career Filter!**\n\n"
        "Your Telegram notifications and interactive triage buttons are connected and live."
    )
    msg_id = await async_send_telegram_text(msg, chat_id=target_chat)
    if not msg_id:
        raise HTTPException(status_code=502, detail="Could not deliver test message via Telegram Bot API.")
    return {"ok": True, "message": "Test Telegram alert sent!", "message_id": msg_id}

class ResumeAuditRequest(BaseModel):
    resume_text: Optional[str] = None
    force_refresh: bool = False

@app.post("/profile/resume-audit")
def run_profile_resume_audit(
    input_data: ResumeAuditRequest = Body(default_factory=ResumeAuditRequest),
    current_user_id: str = Depends(get_current_user),
):
    """Checks the user's uploaded resume against ATS guidelines & rules and caches feedback."""
    import hashlib
    supabase = get_db()
    res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    profile = res.data[0] if res.data else {}

    resume_text = (
        input_data.resume_text
        or profile.get('raw_resume_text')
        or profile.get('resume_text')
        or ""
    ).strip()

    if not resume_text:
        raise HTTPException(status_code=400, detail="Please upload or save your resume first.")

    current_hash = hashlib.sha256(resume_text.encode("utf-8", errors="ignore")).hexdigest()[:16]
    cached_audit = profile.get('resume_ats_audit')
    if (
        not input_data.force_refresh
        and isinstance(cached_audit, dict)
        and cached_audit.get('resume_hash') == current_hash
    ):
        return {"audit": cached_audit, "cached": True}

    try:
        audit = audit_resume_ats(resume_text, profile)
        update_payload = {'resume_ats_audit': audit}
        if input_data.resume_text and input_data.resume_text.strip():
            update_payload['raw_resume_text'] = resume_text
        if res.data:
            supabase.table('user_profiles').update(update_payload).eq('user_id', current_user_id).execute()
        else:
            update_payload['user_id'] = current_user_id
            supabase.table('user_profiles').insert(update_payload).execute()
        return {"audit": audit, "cached": False}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to audit resume: {str(e)}")

# Legacy endpoints (can be kept or removed, but keeping them to not break old UI if needed)
@app.post("/profile")
def update_profile(profile: dict, current_user_id: str = Depends(get_current_user)):
    supabase = get_db()
    res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
    
    if res.data:
        db_result = supabase.table('user_profiles').update(profile).eq('user_id', current_user_id).execute()
    else:
        profile['user_id'] = current_user_id
        db_result = supabase.table('user_profiles').insert(profile).execute()
        
    return {"message": "Profile updated", "profile": db_result.data[0]}

@app.post("/profile/upload-resume")
async def upload_resume(file: UploadFile = File(...), current_user_id: str = Depends(get_current_user)):
    if not file.filename.endswith('.pdf'):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")
    
    try:
        content = await file.read()
        doc = fitz.open(stream=content, filetype="pdf")
        text = ""
        embedded_links = []
        seen_uris = set()
        for page in doc:
            text += page.get_text()
            for link in page.get_links():
                uri = (link.get("uri") or "").strip()
                if uri and uri.startswith(("http://", "https://", "mailto:")) and uri not in seen_uris:
                    seen_uris.add(uri)
                    embedded_links.append(uri)
        doc.close()

        extracted = text.strip()
        missing_uris = [u for u in embedded_links if u.lower() not in extracted.lower()]
        if missing_uris:
            extracted = f"{extracted}\n\nEmbedded Links:\n" + "\n".join(missing_uris)
            
        # Update user profile with extracted text
        supabase = get_db()
        res = supabase.table('user_profiles').select('*').eq('user_id', current_user_id).execute()
        
        if res.data:
            supabase.table('user_profiles').update({
                'resume_text': extracted
            }).eq('user_id', current_user_id).execute()
        else:
            supabase.table('user_profiles').insert({
                'user_id': current_user_id,
                'resume_text': extracted
            }).execute()
        
        return {"message": "Resume parsed successfully", "extracted_text": extracted}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# === Talk to Agent Co-Pilot Endpoints (Phase 1) ===
class AgentChatInput(BaseModel):
    message: str
    force_cloud: bool = False


class AgentFeedbackInput(BaseModel):
    message_id: str
    feedback: Literal[1, -1]


@app.get("/agent/history")
def agent_history(current_user_id: str = Depends(get_current_user)):
    """Returns the user's active agent conversation and recent messages."""
    from agent.orchestrator import get_agent_history
    supabase = get_db()
    return get_agent_history(supabase, current_user_id)


@app.get("/agent/stats")
def agent_stats(current_user_id: str = Depends(get_current_user)):
    """Returns lightweight per-user local-vs-cloud routing telemetry."""
    from agent.orchestrator import get_agent_stats
    return get_agent_stats(current_user_id)


@app.get("/agent/briefing")
def agent_briefing(current_user_id: str = Depends(get_current_user)):
    """Returns the user's 1-page Top 5 Action Briefing (verified exams, top jobs, hackathon, optional tip)."""
    from services import generate_weekly_briefing
    supabase = get_db()
    return generate_weekly_briefing(supabase, current_user_id)


@app.get("/exams/tracker")
def get_exams_tracker(current_user_id: str = Depends(get_current_user)):
    """Returns verified official exams from the curated registry filtered to user's exam tracks."""
    from services import load_official_exam_registry
    supabase = get_db()
    prof_res = supabase.table("user_profiles").select("target_exam_tracks").eq("user_id", current_user_id).execute()
    tracks = set((prof_res.data[0].get("target_exam_tracks") if prof_res.data else None) or [])
    registry = load_official_exam_registry()
    status_order = {"OPEN": 0, "OPENING_SOON": 1, "UPCOMING": 2, "CLOSED": 3, "NOT_RELEASED": 4}
    items = [
        ex for ex in registry
        if not tracks or any(t in (ex.get("tracks") or []) for t in tracks)
    ] or registry
    items.sort(key=lambda e: status_order.get(e.get("status_label", "NOT_RELEASED"), 5))
    return {"exams": items}


@app.post("/agent/chat")
def agent_chat(input_data: AgentChatInput, current_user_id: str = Depends(get_current_user)):
    """Runs Tier-0 deterministic router -> Tier-0.5 distilled memory -> Tier-1 LLM -> safe whitelisted tools."""
    msg = (input_data.message or "").strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    from agent.orchestrator import run_agent_chat
    supabase = get_db()
    return run_agent_chat(supabase, current_user_id, msg, force_cloud=input_data.force_cloud)


@app.post("/agent/feedback")
def agent_feedback(input_data: AgentFeedbackInput, current_user_id: str = Depends(get_current_user)):
    """Applies 👍 (+1) or 👎 (-1) feedback to a message's distilled routing pattern."""
    import json as _json
    from agent.distillation import apply_routing_feedback
    supabase = get_db()
    msg_res = (
        supabase.table("agent_messages")
        .select("id, user_id, actions_taken")
        .eq("id", input_data.message_id)
        .eq("user_id", current_user_id)
        .limit(1)
        .execute()
    )
    if not msg_res.data:
        raise HTTPException(status_code=404, detail="Message not found.")

    routing_pattern = None
    route_tier = None
    for item in (msg_res.data[0].get("actions_taken") or []):
        if isinstance(item, str) and item.startswith("__meta__:"):
            try:
                meta = _json.loads(item[len("__meta__:"):])
                routing_pattern = meta.get("routing_pattern")
                route_tier = meta.get("route_tier")
            except Exception:
                pass

    updated = None
    if routing_pattern:
        updated = apply_routing_feedback(supabase, current_user_id, routing_pattern, input_data.feedback)
    from agent.local_classifier import invalidate_user_classifier
    invalidate_user_classifier(current_user_id)

    return {
        "ok": True,
        "message_id": input_data.message_id,
        "feedback": input_data.feedback,
        "route_tier": route_tier,
        "routing_pattern": routing_pattern,
        "promoted_to_local": updated.get("promoted_to_local") if updated else None,
    }


@app.post("/agent/reset")
def agent_reset(current_user_id: str = Depends(get_current_user)):
    """Starts a fresh agent conversation."""
    from agent.orchestrator import reset_agent_conversation
    supabase = get_db()
    return reset_agent_conversation(supabase, current_user_id)


class AgentConfirmInput(BaseModel):
    conversation_id: Optional[str] = None
    action: str
    params: dict = {}
    approved: bool


@app.post("/agent/confirm")
def agent_confirm(input_data: AgentConfirmInput, current_user_id: str = Depends(get_current_user)):
    """Executes or cancels a whitelisted destructive/bulk action after explicit user confirmation."""
    from agent.orchestrator import confirm_agent_action
    from agent import tools as agent_tools
    if input_data.action not in agent_tools.DESTRUCTIVE_TOOL_NAMES:
        raise HTTPException(status_code=400, detail=f"Action '{input_data.action}' is not allowed.")
    supabase = get_db()
    try:
        return confirm_agent_action(
            supabase,
            current_user_id,
            conversation_id=input_data.conversation_id,
            action=input_data.action,
            params=input_data.params,
            approved=input_data.approved,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


_MAX_AGENT_RESUME_BYTES = 5 * 1024 * 1024  # 5 MB Render RAM safeguard
_MAX_AGENT_RESUME_PAGES = 4


@app.post("/agent/upload-resume")
async def agent_upload_resume(
    file: UploadFile = File(...),
    track_name: Optional[str] = Form(None),
    conversation_id: Optional[str] = Form(None),
    current_user_id: str = Depends(get_current_user),
):
    """Uploads a PDF resume directly inside the agent chat (max 5 MB, first 4 pages)."""
    filename = (file.filename or "resume.pdf").strip()
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    content = await file.read()
    if len(content) > _MAX_AGENT_RESUME_BYTES:
        raise HTTPException(status_code=413, detail="PDF exceeds 5 MB limit.")
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded PDF is empty.")

    doc = None
    try:
        doc = fitz.open(stream=content, filetype="pdf")
        page_count = min(len(doc), _MAX_AGENT_RESUME_PAGES)
        chunks = []
        for idx in range(page_count):
            chunks.append(doc[idx].get_text())
        extracted = "\n".join(chunks).strip()
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Could not parse PDF: {e}")
    finally:
        if doc is not None:
            doc.close()

    if not extracted:
        raise HTTPException(status_code=400, detail="No selectable text found in the PDF.")

    from services import extract_compact_resume_summary, prepare_resume_tracks
    from agent.orchestrator import get_or_create_conversation

    supabase = get_db()
    prof_res = supabase.table("user_profiles").select("*").eq("user_id", current_user_id).execute()
    existing_profile = prof_res.data[0] if prof_res.data else {}
    now_iso = datetime.now(timezone.utc).isoformat()

    clean_track = (track_name or "").strip()
    if clean_track:
        raw_tracks = list(existing_profile.get("resume_tracks") or [])
        updated_existing = False
        for t in raw_tracks:
            if isinstance(t, dict) and str(t.get("name") or "").strip().lower() == clean_track.lower():
                t["text"] = extracted
                updated_existing = True
                break
        if not updated_existing:
            if len(raw_tracks) >= 3:
                raw_tracks[0] = {"id": raw_tracks[0].get("id") or "track-1", "name": clean_track, "text": extracted}
            else:
                raw_tracks.append({"id": f"track-{len(raw_tracks) + 1}", "name": clean_track, "text": extracted})
        prepared_tracks = prepare_resume_tracks(raw_tracks)
        update_payload = {"resume_tracks": prepared_tracks, "updated_at": now_iso}
        badge = f"Saved PDF resume to track: {clean_track}"
    else:
        update_payload = {"raw_resume_text": extracted, "updated_at": now_iso}
        badge = f"Updated primary resume from {filename}"

    if existing_profile:
        supabase.table("user_profiles").update(update_payload).eq("user_id", current_user_id).execute()
    else:
        update_payload["user_id"] = current_user_id
        supabase.table("user_profiles").insert(update_payload).execute()

    summary = extract_compact_resume_summary({"user_id": f"upload:{current_user_id}", "raw_resume_text": extracted})
    short_summary = summary[:400].strip() if summary else extracted[:280].strip()
    target_label = f"**{clean_track}** track" if clean_track else "primary profile"
    reply = (
        f"Got it! I parsed **{filename}** ({page_count} page{'s' if page_count != 1 else ''}) "
        f"and saved it to your {target_label}.\n\n"
        f"**Highlights:**\n{short_summary}\n\n"
        f"Want me to re-check your inbox matches against this updated resume?"
    )

    conv = None
    if conversation_id:
        c_res = (
            supabase.table("agent_conversations")
            .select("*")
            .eq("id", conversation_id)
            .eq("user_id", current_user_id)
            .limit(1)
            .execute()
        )
        if c_res.data:
            conv = c_res.data[0]
    if not conv:
        conv = get_or_create_conversation(supabase, current_user_id)

    user_note = f"Uploaded resume PDF: {filename}" + (f" (track: {clean_track})" if clean_track else "")
    if conv.get("id"):
        try:
            supabase.table("agent_messages").insert({
                "conversation_id": conv["id"],
                "user_id": current_user_id,
                "role": "user",
                "content": user_note,
                "actions_taken": [],
                "ui_commands": [],
            }).execute()
            supabase.table("agent_messages").insert({
                "conversation_id": conv["id"],
                "user_id": current_user_id,
                "role": "assistant",
                "content": reply,
                "actions_taken": [badge],
                "ui_commands": [],
            }).execute()
        except Exception as pe:
            print(f"[Agent Upload Persist Warning] {pe}")

    return {
        "reply": reply,
        "actions_taken": [badge],
        "ui_commands": [],
        "opportunities_referenced": [],
        "confirmation_required": None,
        "conversation_id": conv.get("id"),
        "pages_parsed": page_count,
        "char_count": len(extracted),
    }


# === Talk to Agent Co-Pilot (Phase 3): Autonomous Search Schedules ===
_agent_schedule_lock = threading.Lock()


def run_due_agent_search_schedules() -> int:
    """Single-flight sweep running up to 3 due recurring agent web searches."""
    if not _agent_schedule_lock.acquire(blocking=False):
        print("[Agent Schedule Sweep] Already running — skipping concurrent trigger.")
        return 0
    ran_count = 0
    try:
        supabase = get_db()
        res = (
            supabase.table("agent_search_schedules")
            .select("*")
            .eq("enabled", True)
            .execute()
        )
        rows = res.data or []
        now = datetime.now(timezone.utc)
        due = []
        for s in rows:
            interval_h = max(6, int(s.get("interval_hours") or 24))
            last_raw = s.get("last_run_at")
            if not last_raw:
                due.append(s)
            else:
                try:
                    last_dt = datetime.fromisoformat(str(last_raw).replace("Z", "+00:00"))
                    if last_dt.tzinfo is None:
                        last_dt = last_dt.replace(tzinfo=timezone.utc)
                    if (now - last_dt).total_seconds() >= interval_h * 3600:
                        due.append(s)
                except Exception:
                    due.append(s)

        from agent.tools import run_custom_search
        for sched in due[:3]:
            try:
                run_custom_search(
                    supabase,
                    sched["user_id"],
                    query=sched.get("query") or "",
                    location=sched.get("location") or "",
                    notify_telegram=True,
                )
                supabase.table("agent_search_schedules").update({
                    "last_run_at": now.isoformat()
                }).eq("id", sched["id"]).eq("user_id", sched["user_id"]).execute()
                ran_count += 1
            except Exception as se:
                print(f"[Agent Schedule Run Error] {sched.get('id')}: {se}")
    except Exception as e:
        print(f"[Agent Schedule Sweep Warning] {e}")
    finally:
        _agent_schedule_lock.release()
    return ran_count


class AgentSchedulePatch(BaseModel):
    enabled: Optional[bool] = None
    label: Optional[str] = None
    interval_hours: Optional[int] = None


@app.get("/agent/schedules")
def get_agent_schedules(current_user_id: str = Depends(get_current_user)):
    """Returns recurring search schedules for the logged-in user."""
    from agent.tools import list_search_schedules
    supabase = get_db()
    return list_search_schedules(supabase, current_user_id)


@app.patch("/agent/schedules/{schedule_id}")
def patch_agent_schedule(
    schedule_id: str,
    payload: AgentSchedulePatch,
    current_user_id: str = Depends(get_current_user),
):
    """Updates enabled state, label, or interval on a user-owned search schedule."""
    supabase = get_db()
    res = (
        supabase.table("agent_search_schedules")
        .select("*")
        .eq("id", schedule_id)
        .eq("user_id", current_user_id)
        .execute()
    )
    if not res.data:
        raise HTTPException(status_code=404, detail="Schedule not found.")
    updates: dict = {}
    if payload.enabled is not None:
        updates["enabled"] = bool(payload.enabled)
    if payload.label is not None and payload.label.strip():
        updates["label"] = payload.label.strip()[:80]
    if payload.interval_hours is not None:
        updates["interval_hours"] = max(6, min(168, int(payload.interval_hours)))
    if not updates:
        return {"schedule": res.data[0]}
    upd = (
        supabase.table("agent_search_schedules")
        .update(updates)
        .eq("id", schedule_id)
        .eq("user_id", current_user_id)
        .execute()
    )
    return {"schedule": upd.data[0] if upd.data else {**res.data[0], **updates}}
