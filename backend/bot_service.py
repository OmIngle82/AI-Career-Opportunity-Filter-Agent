import os
import asyncio
from datetime import datetime, timezone
from typing import Optional
import httpx
from dotenv import load_dotenv
from telethon import TelegramClient, events, Button
from telethon.sessions import MemorySession
from supabase import create_client

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))

API_ID = os.getenv("TELEGRAM_API_ID")
API_HASH = os.getenv("TELEGRAM_API_HASH")
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
RAW_CHAT_ID = os.getenv("TELEGRAM_USER_CHAT_ID", "1220500210")

try:
    USER_CHAT_ID = int(RAW_CHAT_ID)
except (ValueError, TypeError):
    USER_CHAT_ID = RAW_CHAT_ID


def get_db():
    supabase_url = os.environ.get("SUPABASE_URL")
    supabase_key = os.environ.get("SUPABASE_KEY")
    return create_client(supabase_url, supabase_key)


_bot_client: TelegramClient = None


def get_bot_client() -> TelegramClient:
    global _bot_client
    if _bot_client is None:
        _bot_client = TelegramClient(MemorySession(), API_ID, API_HASH)
    return _bot_client


def _resolve_user_id_by_chat(db, chat_id) -> Optional[str]:
    if chat_id is None:
        return None
    chat_str = str(chat_id)
    try:
        res = db.table('user_profiles').select('user_id').eq('telegram_chat_id', chat_str).limit(1).execute()
        if res.data:
            return res.data[0]['user_id']
        # Fallback for primary env chat_id if profile row hasn't saved telegram_chat_id explicitly
        if chat_str == str(RAW_CHAT_ID):
            users = db.table('users').select('id').limit(1).execute()
            if users.data:
                return users.data[0]['id']
    except Exception:
        pass
    return None


def _build_action_row_spec(opp_id: str, active_action: Optional[str] = None) -> list[dict]:
    """Returns transport-agnostic button specs for a row of triage buttons."""
    return [
        {
            "text": "✅ Saved" if active_action == "save" else "⭐ Save",
            "data": f"noop:{opp_id}" if active_action == "save" else f"save:{opp_id}",
        },
        {
            "text": "🎯 Applied" if active_action == "applied" else "✅ Applied",
            "data": f"noop:{opp_id}" if active_action == "applied" else f"applied:{opp_id}",
        },
        {
            "text": "🗄️ Archived" if active_action == "dismiss" else "🗑️ Dismiss",
            "data": f"noop:{opp_id}" if active_action == "dismiss" else f"dismiss:{opp_id}",
        },
    ]


def handle_bot_callback(db, data: str, chat_id=None) -> tuple[str, list[dict] | None]:
    """
    Shared callback handler for both Telethon MTProto and FastAPI Webhook.
    Returns (toast_message, updated_action_row_spec).
    """
    if not data or ":" not in data:
        return "Invalid action", None

    action, opp_id = data.split(":", 1)
    if action == "noop":
        return "Already updated!", None

    status_map = {
        "save": ("SAVED", "Saved to your dashboard ⭐"),
        "applied": ("APPLIED", "Marked as Applied 🎯"),
        "dismiss": ("DISMISSED", "Opportunity archived 🗑️"),
    }
    if action not in status_map:
        return "Unknown action", None

    new_status, toast_msg = status_map[action]
    user_id = _resolve_user_id_by_chat(db, chat_id)

    update_payload = {'status': new_status}
    if new_status == 'APPLIED':
        update_payload['pipeline_stage'] = 'APPLIED'
        check_q = db.table('opportunities').select('applied_at').eq('id', opp_id)
        if user_id:
            check_q = check_q.eq('user_id', user_id)
        existing = check_q.execute().data or []
        if not existing or not existing[0].get('applied_at'):
            update_payload['applied_at'] = datetime.now(timezone.utc).isoformat()

    query = db.table('opportunities').update(update_payload).eq('id', opp_id)
    if user_id:
        query = query.eq('user_id', user_id)
    query.execute()

    return toast_msg, _build_action_row_spec(opp_id, active_action=action)


def handle_bot_followup_callback(db, opp_id: str, chat_id=None) -> tuple[str, Optional[str]]:
    """
    Handles `followup:<id>` callback: generates a concise (< 80 words) polite follow-up DM
    and returns (toast_message, formatted_draft_message).
    """
    user_id = _resolve_user_id_by_chat(db, chat_id)
    q = db.table('opportunities').select('*').eq('id', opp_id)
    if user_id:
        q = q.eq('user_id', user_id)
    res = q.execute()
    if not res.data:
        return "Opportunity not found", None

    opp = res.data[0]
    uid = user_id or opp.get('user_id')
    profile = {}
    if uid:
        p_res = db.table('user_profiles').select('*').eq('user_id', uid).execute()
        profile = p_res.data[0] if p_res.data else {}

    from services import generate_followup_message

    draft = generate_followup_message(opp, profile)
    msg = (
        f"✉️ **Follow-Up Draft for {opp.get('title')} @ {opp.get('company')}:**\n\n"
        f"{draft}"
    )
    return "Follow-up draft generated ✉️", msg


def _format_opp_card_spec(opp: dict, include_exam_dates: bool = False) -> dict:
    title = opp.get('title', 'Unknown Role')
    company = opp.get('company', 'Unknown Company')
    match_score = opp.get('match_score', 0)
    apply_url = opp.get('apply_url') or opp.get('source_url', '')
    opp_id = opp.get('id')
    status = opp.get('status') or 'INBOX'

    lines = [
        f"💼 **{title}**",
        f"🏢 {company} | 🎯 Match: **{match_score}/100** | 📌 {status}",
    ]
    if opp.get('stipend_or_ctc'):
        lines.append(f"💰 {opp['stipend_or_ctc']}")
    if include_exam_dates or opp.get('application_deadline') or opp.get('exam_date'):
        if opp.get('application_deadline'):
            lines.append(f"⏳ Last Date: **{str(opp['application_deadline'])[:10]}**")
        if opp.get('exam_date'):
            lines.append(f"📅 Exam Date: **{str(opp['exam_date'])[:10]}**")

    url_row = [{"text": "👉 Apply Now", "url": apply_url}] if apply_url and apply_url.startswith(('http://', 'https://')) else None
    action_row = _build_action_row_spec(opp_id) if opp_id else None
    return {"text": "\n".join(lines), "url_row": url_row, "action_row": action_row}


def handle_bot_command(db, text: str, chat_id) -> list[dict]:
    """
    Shared command handler for /start, /help, /status, /recent, /exams, /search <keyword>.
    Returns a list of message specs: {"text": str, "url_row": list|None, "action_row": list|None}.
    """
    cmd_text = (text or "").strip()
    lower = cmd_text.lower()
    user_id = _resolve_user_id_by_chat(db, chat_id)

    if lower.startswith('/start'):
        return [{
            "text": (
                "👋 **Welcome to your AI Career Opportunity Bot!**\n\n"
                "I monitor tech boards, Telegram channels, and official Exam portals, scoring roles against your profile.\n\n"
                "**Available Commands:**\n"
                "• `/search <keyword>` — Search your Inbox & Saved jobs (e.g. `/search python`)\n"
                "• `/recent` — Fetch top 3 latest high-match opportunities\n"
                "• `/exams` — View upcoming tracked exams & deadlines (GATE, TCS NQT, PSU)\n"
                "• `/status` — View your live ATS pipeline summary\n"
                "• `/help` — How to use this bot"
            ),
            "url_row": None,
            "action_row": None,
        }]

    if lower.startswith('/help'):
        return [{
            "text": (
                "💡 **How to use AI Career Filter Bot:**\n\n"
                "1. **Real-Time Alerts:** Receive every opportunity scoring above your threshold.\n"
                "2. **Interactive Triage:** Tap **⭐ Save**, **✅ Applied**, or **🗑️ Dismiss** right here.\n"
                "3. **Search Anytime:** Run `/search gate` or `/search intern` to pull matching leads.\n"
                "4. **Dashboard Sync:** All actions sync immediately with your web dashboard!"
            ),
            "url_row": None,
            "action_row": None,
        }]

    if lower.startswith('/status'):
        q = db.table('opportunities').select('status')
        if user_id:
            q = q.eq('user_id', user_id)
        all_ops = q.execute().data or []
        total = len(all_ops)
        inbox = sum(1 for o in all_ops if (o.get('status') or 'INBOX') == 'INBOX')
        saved = sum(1 for o in all_ops if o.get('status') == 'SAVED')
        applied = sum(1 for o in all_ops if o.get('status') == 'APPLIED')
        dismissed = sum(1 for o in all_ops if o.get('status') == 'DISMISSED')
        return [{
            "text": (
                "📊 **Your Career Pipeline Status:**\n\n"
                f"📥 **Inbox:** {inbox} new leads\n"
                f"⭐ **Saved:** {saved} opportunities\n"
                f"🎯 **Applied:** {applied} submissions\n"
                f"🗄️ **Archived:** {dismissed} leads\n"
                f"📈 **Total Tracked:** {total} opportunities"
            ),
            "url_row": None,
            "action_row": None,
        }]

    if lower.startswith('/recent'):
        q = db.table('opportunities').select('*').order('created_at', desc=True).limit(30)
        if user_id:
            q = q.eq('user_id', user_id)
        items = [o for o in (q.execute().data or []) if o.get('status') != 'DISMISSED']
        high_match_latest = [o for o in items if (o.get('match_score') or 0) >= 60]
        top_items = (high_match_latest if len(high_match_latest) >= 3 else items)[:3]
        if not top_items:
            return [{"text": "No recent opportunities found in your inbox.", "url_row": None, "action_row": None}]
        msgs = [{"text": f"🔍 **Latest {len(top_items)} Opportunities:**", "url_row": None, "action_row": None}]
        for opp in top_items:
            msgs.append(_format_opp_card_spec(opp))
        return msgs

    if lower.startswith('/exams'):
        q = db.table('opportunities').select('*').eq('category', 'Exam').order('created_at', desc=True).limit(15)
        if user_id:
            q = q.eq('user_id', user_id)
        items = [o for o in (q.execute().data or []) if o.get('status') != 'DISMISSED']
        if not items:
            return [{"text": "No active Exam notifications found right now. Exam Radar runs automatically!", "url_row": None, "action_row": None}]
        items.sort(key=lambda x: (x.get('application_deadline') is None, x.get('application_deadline') or ''))
        top_exams = items[:5]
        msgs = [{"text": f"🎓 **Upcoming Tracked Exams & Drives ({len(top_exams)}):**", "url_row": None, "action_row": None}]
        for opp in top_exams:
            msgs.append(_format_opp_card_spec(opp, include_exam_dates=True))
        return msgs

    if lower.startswith('/search'):
        parts = cmd_text.split(None, 1)
        keyword = parts[1].strip().lower() if len(parts) > 1 else ""
        if not keyword:
            return [{"text": "Usage: `/search <keyword>` (e.g. `/search python` or `/search gate`)", "url_row": None, "action_row": None}]

        q = db.table('opportunities').select('*').in_('status', ['INBOX', 'SAVED']).order('match_score', desc=True).limit(200)
        if user_id:
            q = q.eq('user_id', user_id)
        rows = q.execute().data or []

        matches = []
        for opp in rows:
            title = (opp.get('title') or '').lower()
            company = (opp.get('company') or '').lower()
            tags_str = " ".join(str(t).lower() for t in (opp.get('tags') or []))
            if keyword in title or keyword in company or keyword in tags_str:
                matches.append(opp)
                if len(matches) >= 5:
                    break

        if not matches:
            return [{"text": f"No `INBOX` or `SAVED` opportunities matching **{keyword}**.", "url_row": None, "action_row": None}]

        msgs = [{"text": f"🔎 **Top {len(matches)} Matches for \"{keyword}\":**", "url_row": None, "action_row": None}]
        for opp in matches:
            msgs.append(_format_opp_card_spec(opp))
        return msgs

    return []


def handle_bot_paste_to_track(db, text: str, chat_id) -> list[dict]:
    """
    Handles non-command messages (URL or pasted job description) sent to the Telegram bot:
    resolves user_id via telegram_chat_id, scores & saves the opportunity, and returns
    a formatted reply spec with match score, pros/cons, and inline action buttons.
    """
    clean = (text or "").strip()
    if not clean or clean.startswith("/"):
        return []

    user_id = _resolve_user_id_by_chat(db, chat_id)
    if not user_id:
        return [{
            "text": (
                f"⚠️ Your Telegram Chat ID (`{chat_id}`) is not linked to an account yet.\n"
                "Open **Preferences** on the web dashboard, paste this Chat ID, and save!"
            ),
            "url_row": None,
            "action_row": None,
        }]

    from services import capture_manual_opportunity

    opp = capture_manual_opportunity(
        db=db,
        user_id=user_id,
        raw_text=clean,
        source_name="Telegram Paste-to-Track",
    )

    title = opp.get("title", "Saved Opportunity")
    company = opp.get("company", "Unknown Company")
    score = opp.get("match_score", 0)
    apply_url = opp.get("apply_url") or opp.get("source_url", "")
    opp_id = opp.get("id")
    pros = opp.get("pros") or []
    cons = opp.get("cons") or []

    lines = [
        f"📌 **Tracked & Scored!**",
        f"💼 **{title}**",
        f"🏢 {company} | 🎯 Match: **{score}/100**",
    ]
    if pros:
        lines.append("✅ **Pros:** " + " • ".join(str(p) for p in pros[:2]))
    if cons:
        lines.append("⚠️ **Cons:** " + " • ".join(str(c) for c in cons[:2]))

    url_row = [{"text": "👉 Apply Now", "url": apply_url}] if apply_url and apply_url.startswith(("http://", "https://")) else None
    action_row = _build_action_row_spec(opp_id) if opp_id else None
    return [{"text": "\n".join(lines), "url_row": url_row, "action_row": action_row}]


def _to_telethon_buttons(spec: dict):
    rows = []
    if spec.get("url_row"):
        rows.append([Button.url(b["text"], b["url"]) for b in spec["url_row"]])
    if spec.get("action_row"):
        rows.append([Button.inline(b["text"], data=b["data"]) for b in spec["action_row"]])
    return rows or None


def _to_http_markup(spec: dict, existing_keyboard: list | None = None) -> dict | None:
    rows = []
    if spec.get("url_row"):
        rows.append([{"text": b["text"], "url": b["url"]} for b in spec["url_row"]])
    elif existing_keyboard and len(existing_keyboard) > 1:
        rows.append(existing_keyboard[0])
    if spec.get("action_row"):
        rows.append([{"text": b["text"], "callback_data": b["data"]} for b in spec["action_row"]])
    return {"inline_keyboard": rows} if rows else None


async def process_telegram_webhook_update(update: dict):
    """Processes incoming Telegram Bot API Webhook updates asynchronously (zero MTProto contention)."""
    if not BOT_TOKEN:
        return

    db = get_db()
    api_base = f"https://api.telegram.org/bot{BOT_TOKEN}"

    async with httpx.AsyncClient(timeout=10.0) as client:
        cb = update.get("callback_query")
        if cb:
            cb_id = cb.get("id")
            data = cb.get("data", "")
            msg = cb.get("message") or {}
            chat_id = (msg.get("chat") or {}).get("id") or (cb.get("from") or {}).get("id")
            message_id = msg.get("message_id")
            existing_kb = (msg.get("reply_markup") or {}).get("inline_keyboard")

            if data.startswith("followup:"):
                opp_id = data.split(":", 1)[1]
                toast_msg, draft_msg = await asyncio.to_thread(handle_bot_followup_callback, db, opp_id, chat_id)
                if cb_id:
                    await client.post(f"{api_base}/answerCallbackQuery", json={"callback_query_id": cb_id, "text": toast_msg})
                if draft_msg and chat_id:
                    await client.post(
                        f"{api_base}/sendMessage",
                        json={"chat_id": chat_id, "text": draft_msg.replace("**", ""), "disable_web_page_preview": True},
                    )
                return

            toast_msg, action_row = await asyncio.to_thread(handle_bot_callback, db, data, chat_id)
            if cb_id:
                await client.post(f"{api_base}/answerCallbackQuery", json={"callback_query_id": cb_id, "text": toast_msg})
            if action_row and chat_id and message_id:
                markup = _to_http_markup({"action_row": action_row}, existing_keyboard=existing_kb)
                await client.post(
                    f"{api_base}/editMessageReplyMarkup",
                    json={"chat_id": chat_id, "message_id": message_id, "reply_markup": markup},
                )
            return

        message = update.get("message") or {}
        text = message.get("text") or ""
        chat_id = (message.get("chat") or {}).get("id")
        if not text or not chat_id:
            return

        if text.strip().startswith('/'):
            replies = await asyncio.to_thread(handle_bot_command, db, text, chat_id)
        else:
            replies = await asyncio.to_thread(handle_bot_paste_to_track, db, text, chat_id)
        for spec in replies:
            payload = {
                "chat_id": chat_id,
                "text": spec["text"].replace("**", ""),
                "disable_web_page_preview": True,
            }
            markup = _to_http_markup(spec)
            if markup:
                payload["reply_markup"] = markup
            await client.post(f"{api_base}/sendMessage", json=payload)


async def send_bot_alert_message(opportunity_dict: dict):
    from notifier import async_send_telegram_bot_alert
    return await async_send_telegram_bot_alert(opportunity_dict)


async def _run_bot_api_polling() -> bool:
    """
    Runs Bot API getUpdates long-polling when api.telegram.org is reachable and no webhook is set.
    Returns False if api.telegram.org is unreachable or a webhook is active (caller can fall back).
    """
    if not BOT_TOKEN:
        return False
    api_base = f"https://api.telegram.org/bot{BOT_TOKEN}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as probe:
            info = await probe.get(f"{api_base}/getWebhookInfo")
            if info.status_code != 200:
                return False
            wh_url = (info.json().get("result") or {}).get("url") or ""
            if wh_url:
                print(f"[Telegram Bot] Webhook active ({wh_url}); skipping local getUpdates polling.")
                return True
    except Exception as e:
        print(f"[Telegram Bot] Bot API unreachable ({e}); falling back to Telethon MTProto.")
        return False

    print("[Telegram Bot] Starting live Bot API getUpdates long-polling...")
    offset = 0
    async with httpx.AsyncClient(timeout=10.0) as client:
        while True:
            try:
                resp = await client.get(
                    f"{api_base}/getUpdates",
                    params={"offset": offset, "timeout": 8},
                )
                if resp.status_code == 409:
                    print("[Telegram Bot] getUpdates conflict (webhook or another poller active). Stopping poller.")
                    return True
                if resp.status_code != 200:
                    await asyncio.sleep(3)
                    continue
                data = resp.json()
                for update in data.get("result") or []:
                    offset = max(offset, int(update.get("update_id", 0)) + 1)
                    try:
                        await process_telegram_webhook_update(update)
                    except Exception as ue:
                        print(f"[Telegram Bot Update Error] {ue}")
            except httpx.TimeoutException:
                continue
            except Exception as e:
                print(f"[Telegram Bot Polling Error] {e}")
                await asyncio.sleep(3)


async def start_bot_service():
    """Starts Bot API getUpdates polling (preferred) or falls back to Telethon MTProto."""
    if not BOT_TOKEN:
        print("[Telegram Bot] TELEGRAM_BOT_TOKEN missing in .env. Service disabled.")
        return

    if await _run_bot_api_polling():
        return

    if not API_ID or not API_HASH:
        print("[Telegram Bot] Bot credentials missing in .env. Service disabled.")
        return

    client = get_bot_client()
    try:
        await client.start(bot_token=BOT_TOKEN)
        bot_user = await client.get_me()
        print(f"[Telegram Bot] Interactive Bot Service started as @{bot_user.username} (ID: {bot_user.id})")

        @client.on(events.CallbackQuery)
        async def on_callback(event):
            try:
                data_bytes = event.data
                data = data_bytes.decode('utf-8') if isinstance(data_bytes, bytes) else str(data_bytes)
                db = get_db()
                if data.startswith("followup:"):
                    opp_id = data.split(":", 1)[1]
                    toast_msg, draft_msg = await asyncio.to_thread(handle_bot_followup_callback, db, opp_id, event.chat_id)
                    await event.answer(toast_msg, alert=False)
                    if draft_msg:
                        await client.send_message(event.chat_id, draft_msg, parse_mode="md")
                    return

                toast_msg, action_row = await asyncio.to_thread(handle_bot_callback, db, data, event.chat_id)
                await event.answer(toast_msg, alert=False)

                if action_row:
                    new_buttons = []
                    if event.message and event.message.buttons and len(event.message.buttons) > 1:
                        new_buttons.append(event.message.buttons[0])
                    new_buttons.append([Button.inline(b["text"], data=b["data"]) for b in action_row])
                    try:
                        await event.edit(buttons=new_buttons)
                    except Exception:
                        pass
            except Exception as e:
                print(f"[Telegram Bot Callback Error] {e}")
                await event.answer("Failed to update status", alert=True)

        @client.on(events.NewMessage(pattern=r'^/(start|help|status|recent|exams|search)\b'))
        async def on_command(event):
            try:
                db = get_db()
                replies = await asyncio.to_thread(handle_bot_command, db, event.raw_text, event.chat_id)
                for spec in replies:
                    await client.send_message(
                        event.chat_id,
                        spec["text"],
                        buttons=_to_telethon_buttons(spec),
                        parse_mode="md",
                    )
            except Exception as e:
                await event.respond(f"⚠️ Command failed: {e}")

        @client.on(events.NewMessage)
        async def on_paste_to_track(event):
            raw = (event.raw_text or "").strip()
            if not raw or raw.startswith('/'):
                return
            try:
                db = get_db()
                replies = await asyncio.to_thread(handle_bot_paste_to_track, db, raw, event.chat_id)
                for spec in replies:
                    await client.send_message(
                        event.chat_id,
                        spec["text"],
                        buttons=_to_telethon_buttons(spec),
                        parse_mode="md",
                    )
            except Exception as e:
                await event.respond(f"⚠️ Could not track job: {e}")

        await client.run_until_disconnected()
    except Exception as e:
        print(f"[Telegram Bot Service Error] {e}")
        await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(start_bot_service())
