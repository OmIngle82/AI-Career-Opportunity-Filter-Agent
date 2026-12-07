import os
import asyncio
from datetime import datetime, timezone, timedelta
from typing import Optional
import httpx
from telethon import TelegramClient, Button
from telethon.sessions import MemorySession
from twilio.rest import Client
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))


def _resolve_chat_id(explicit_chat_id: Optional[str] = None):
    raw_chat_id = explicit_chat_id or os.getenv("TELEGRAM_USER_CHAT_ID", "1220500210")
    try:
        return int(raw_chat_id)
    except (ValueError, TypeError):
        return raw_chat_id


def _build_telegram_payload(opportunity_dict: dict) -> tuple[str, list, dict | None]:
    title = opportunity_dict.get('title', 'Unknown Role')
    company = opportunity_dict.get('company', 'Unknown Company')
    category = opportunity_dict.get('category', 'Job')
    match_score = opportunity_dict.get('match_score', 0)
    source_name = opportunity_dict.get('source_name', 'Career Radar')
    apply_url = opportunity_dict.get('apply_url') or opportunity_dict.get('source_url', '')
    opp_id = opportunity_dict.get('id')
    stipend = opportunity_dict.get('stipend_or_ctc')
    deadline = opportunity_dict.get('application_deadline')
    is_official = opportunity_dict.get('is_official_source', False)

    pros_list = opportunity_dict.get('pros') or []
    match_rationale = "\n".join(f"• {p}" for p in pros_list[:2]) if pros_list else "Strong profile alignment!"

    portal_badge = "✅ Official Portal" if is_official else "🔗 Aggregator / Post"
    meta_lines = []
    if stipend:
        meta_lines.append(f"💰 **Comp/Stipend:** {stipend}")
    if deadline:
        meta_lines.append(f"⏳ **Deadline:** {str(deadline)[:10]}")
    meta_block = ("\n" + "\n".join(meta_lines)) if meta_lines else ""

    text = (
        f"🚀 **New Opportunity Alert!**\n\n"
        f"💼 **Role:** {title}\n"
        f"🏢 **Company:** {company}\n"
        f"🏷️ **Category:** {category} ({portal_badge})\n"
        f"🎯 **Match Score:** {match_score}/100\n"
        f"📡 **Source:** {source_name}"
        f"{meta_block}\n\n"
        f"💡 **Why it fits:**\n"
        f"{match_rationale}\n"
    )

    telethon_buttons = []
    http_keyboard = []

    if apply_url and (apply_url.startswith("http://") or apply_url.startswith("https://")):
        telethon_buttons.append([Button.url("👉 Apply Now", apply_url)])
        http_keyboard.append([{"text": "👉 Apply Now", "url": apply_url}])

    if opp_id:
        telethon_buttons.append([
            Button.inline("⭐ Save", data=f"save:{opp_id}"),
            Button.inline("✅ Applied", data=f"applied:{opp_id}"),
            Button.inline("🗑️ Dismiss", data=f"dismiss:{opp_id}")
        ])
        http_keyboard.append([
            {"text": "⭐ Save", "callback_data": f"save:{opp_id}"},
            {"text": "✅ Applied", "callback_data": f"applied:{opp_id}"},
            {"text": "🗑️ Dismiss", "callback_data": f"dismiss:{opp_id}"}
        ])

    reply_markup = {"inline_keyboard": http_keyboard} if http_keyboard else None
    return text, telethon_buttons, reply_markup


async def _send_via_bot_api_http(bot_token: str, chat_id, text: str, reply_markup: dict | None):
    """
    Fast HTTP Bot API path (works on Render/cloud with zero API_ID/API_HASH or SQLite locks).
    Fails fast (3s) in regions where api.telegram.org is ISP-blocked so MTProto takes over.
    """
    api_url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    plain_text = text.replace("**", "")
    payload = {
        "chat_id": chat_id,
        "text": plain_text,
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(api_url, json=payload)
            if resp.status_code == 200:
                data = resp.json()
                if data.get("ok"):
                    return data["result"]["message_id"]
            else:
                print(f"[Telegram Bot HTTP Warning] HTTP {resp.status_code}: {resp.text[:200]}")
    except Exception as e:
        print(f"[Telegram Bot HTTP Warning] {e}")
    return None


def is_in_quiet_hours(profile: Optional[dict], now_utc: Optional[datetime] = None) -> bool:
    """Returns True if profile has quiet_hours_enabled and current IST (UTC+5:30) time is inside [start, end)."""
    if not profile or not profile.get("quiet_hours_enabled"):
        return False

    def _parse_hhmm(raw: Optional[str], default_hhmm: str) -> int:
        val = (raw or default_hhmm).strip()
        try:
            parts = val.split(":")
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h <= 23 and 0 <= m <= 59:
                return h * 60 + m
        except Exception:
            pass
        dh, dm = map(int, default_hhmm.split(":"))
        return dh * 60 + dm

    start_mins = _parse_hhmm(profile.get("quiet_hours_start"), "23:00")
    end_mins = _parse_hhmm(profile.get("quiet_hours_end"), "07:00")
    if start_mins == end_mins:
        return False

    ref_utc = now_utc or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    ist_now = ref_utc.astimezone(timezone(timedelta(hours=5, minutes=30)))
    now_mins = ist_now.hour * 60 + ist_now.minute

    if start_mins < end_mins:
        return start_mins <= now_mins < end_mins
    return now_mins >= start_mins or now_mins < end_mins


async def async_send_telegram_bot_alert(
    opportunity_dict: dict,
    chat_id: Optional[str] = None,
    profile: Optional[dict] = None,
):
    """
    Sends an interactive Telegram alert:
    1. Respects IST quiet hours if profile is provided (returns None so outbox retries later).
    2. Tries fast HTTPS Bot API (Render / cloud).
    3. Falls back to Telethon MTProto MemorySession (bypasses Indian ISP blocks locally).
    """
    if profile and is_in_quiet_hours(profile):
        print(f"[Quiet Hours] Deferring Telegram alert for Opp ID {opportunity_dict.get('id')} until quiet hours end.")
        return None

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        print("[Telegram Bot] TELEGRAM_BOT_TOKEN missing in environment. Skipping alert.")
        return None

    target_chat = _resolve_chat_id(chat_id or opportunity_dict.get('telegram_chat_id'))
    text, telethon_buttons, reply_markup = _build_telegram_payload(opportunity_dict)

    # 1. Fast HTTP Bot API path
    http_msg_id = await _send_via_bot_api_http(bot_token, target_chat, text, reply_markup)
    if http_msg_id:
        print(f"[Telegram Bot] Alert sent via Bot API! Message ID: {http_msg_id} (Opp ID: {opportunity_dict.get('id')})")
        return http_msg_id

    # 2. MTProto fallback (bypasses ISP blocks on api.telegram.org)
    api_id = os.getenv("TELEGRAM_API_ID")
    api_hash = os.getenv("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        print("[Telegram Bot] HTTP Bot API unreachable and TELEGRAM_API_ID/HASH missing for MTProto fallback.")
        return None

    client = TelegramClient(MemorySession(), api_id, api_hash)
    try:
        await client.start(bot_token=bot_token)
        try:
            msg = await client.send_message(target_chat, text, buttons=telethon_buttons or None, parse_mode="md")
        except Exception:
            # Retry without Markdown parsing in case job title/pros contain unmatched * or _
            msg = await client.send_message(target_chat, text.replace("**", ""), buttons=telethon_buttons or None)
        print(f"[Telegram Bot] Alert sent via MTProto! Message ID: {msg.id} (Opp ID: {opportunity_dict.get('id')})")
        return msg.id
    except Exception as e:
        print(f"[Telegram Bot Error] Failed to send alert: {e}")
        return None
    finally:
        await client.disconnect()


async def async_send_telegram_text(
    message_text: str,
    chat_id: Optional[str] = None,
    reply_markup: Optional[dict] = None,
):
    """Sends a formatted notification (used for deadline reminders, CRM nudges & digests)."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        return None

    target_chat = _resolve_chat_id(chat_id)

    http_msg_id = await _send_via_bot_api_http(bot_token, target_chat, message_text, reply_markup)
    if http_msg_id:
        return http_msg_id

    api_id = os.getenv("TELEGRAM_API_ID")
    api_hash = os.getenv("TELEGRAM_API_HASH")
    if not api_id or not api_hash:
        return None

    buttons = None
    if reply_markup and reply_markup.get("inline_keyboard"):
        buttons = []
        for row in reply_markup["inline_keyboard"]:
            btn_row = []
            for b in row:
                if b.get("url"):
                    btn_row.append(Button.url(b["text"], b["url"]))
                elif b.get("callback_data"):
                    btn_row.append(Button.inline(b["text"], data=b["callback_data"]))
            if btn_row:
                buttons.append(btn_row)

    client = TelegramClient(MemorySession(), api_id, api_hash)
    try:
        await client.start(bot_token=bot_token)
        try:
            msg = await client.send_message(target_chat, message_text, buttons=buttons, parse_mode="md")
        except Exception:
            msg = await client.send_message(target_chat, message_text.replace("**", ""), buttons=buttons)
        return msg.id
    except Exception as e:
        print(f"[Telegram Bot Error] Failed to send text alert: {e}")
        return None
    finally:
        await client.disconnect()


def send_telegram_bot_alert(opportunity_dict: dict, chat_id: Optional[str] = None):
    """Synchronous wrapper for sending Telegram alerts from thread/sync contexts."""
    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop and loop.is_running():
            return loop.create_task(async_send_telegram_bot_alert(opportunity_dict, chat_id=chat_id))
        return asyncio.run(async_send_telegram_bot_alert(opportunity_dict, chat_id=chat_id))
    except Exception as e:
        print(f"[Telegram Bot Error] Failed to schedule alert: {e}")
        return None


def send_whatsapp_alert(opportunity_dict: dict):
    """
    Sends high-match (>= 85) alert via Twilio WhatsApp Sandbox (best-effort).
    Completely decoupled from Telegram Bot alerts.
    """
    try:
        account_sid = os.getenv("TWILIO_ACCOUNT_SID")
        auth_token = os.getenv("TWILIO_AUTH_TOKEN")
        from_raw = os.getenv("TWILIO_WHATSAPP_SENDER", "whatsapp:+14155238886")
        to_raw = os.getenv("USER_WHATSAPP_NUMBER")

        if not account_sid or not auth_token or not to_raw:
            return None

        to_whatsapp_number = to_raw if to_raw.startswith('whatsapp:') else f'whatsapp:{to_raw}'
        from_whatsapp_number = from_raw if from_raw.startswith('whatsapp:') else f'whatsapp:{from_raw}'

        client = Client(account_sid, auth_token)

        title = opportunity_dict.get('title', 'Unknown Role')
        company = opportunity_dict.get('company', 'Unknown Company')
        category = opportunity_dict.get('category', 'Other')
        match_score = opportunity_dict.get('match_score', 0)

        pros_list = opportunity_dict.get('pros') or []
        match_rationale = "\n".join(f"• {p}" for p in pros_list[:2]) if pros_list else "Great match based on your profile!"
        apply_url = opportunity_dict.get('apply_url') or opportunity_dict.get('source_url', 'No link provided')

        message_body = (
            f"🚀 *New High-Match Opportunity!*\n\n"
            f"*Role:* {title}\n"
            f"*Company:* {company}\n"
            f"*Category:* {category}\n"
            f"*Match Score:* {match_score}/100\n\n"
            f"*Why it fits:*\n{match_rationale}\n\n"
            f"👉 *Apply:* {apply_url}"
        )

        message = client.messages.create(
            from_=from_whatsapp_number,
            body=message_body,
            to=to_whatsapp_number
        )
        print(f"[WhatsApp] Alert sent! SID: {message.sid}")
        return message.sid
    except Exception as e:
        print(f"[WhatsApp Error] Best-effort WhatsApp send failed (may need 72h sandbox rejoin): {e}")
        return None


async def async_notify_new_opportunity(db, opportunity_record: dict, profile: dict):
    """
    Reliable multi-tenant dispatcher:
    1. Telegram Bot: fires for EVERY opportunity >= user.min_alert_score (default 60)
       and updates telegram_notified = TRUE upon confirmed delivery.
    2. WhatsApp: fires independently for >= 85 high-match alerts.
    """
    try:
        score_val = int(float(opportunity_record.get('match_score', 0)))
    except (ValueError, TypeError):
        score_val = 0

    min_alert_score = profile.get('min_alert_score')
    if min_alert_score is None:
        min_alert_score = 60

    chat_id = profile.get('telegram_chat_id') or os.getenv("TELEGRAM_USER_CHAT_ID")
    opp_id = opportunity_record.get('id')

    if score_val >= min_alert_score:
        msg_id = await async_send_telegram_bot_alert(opportunity_record, chat_id=chat_id, profile=profile)
        if msg_id and opp_id and db is not None:
            try:
                db.table('opportunities').update({'telegram_notified': True}).eq('id', opp_id).execute()
            except Exception as e:
                print(f"[Outbox Warning] Could not mark telegram_notified=True for {opp_id}: {e}")

    if score_val >= 85:
        await asyncio.to_thread(send_whatsapp_alert, opportunity_record)


def notify_new_opportunity_sync(db, opportunity_record: dict, profile: dict):
    """Synchronous helper for thread workers (e.g. telegram_listener.process_telegram_message)."""
    asyncio.run(async_notify_new_opportunity(db, opportunity_record, profile))
