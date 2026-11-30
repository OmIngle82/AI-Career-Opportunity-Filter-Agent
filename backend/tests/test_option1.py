from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
import bot_service
import services


class _FakeQuery:
    def __init__(self, table_name, storage):
        self.table_name = table_name
        self.storage = storage
        self._filters = []
        self._in_filters = []
        self._gte_filters = []
        self._lte_filters = []
        self._update_data = None
        self._limit = None

    def select(self, *args, **kwargs):
        return self

    def eq(self, k, v):
        self._filters.append((k, v))
        return self

    def in_(self, k, vals):
        self._in_filters.append((k, set(vals)))
        return self

    def gte(self, k, v):
        self._gte_filters.append((k, v))
        return self

    def lte(self, k, v):
        self._lte_filters.append((k, v))
        return self

    def limit(self, n):
        self._limit = n
        return self

    def update(self, data):
        self._update_data = dict(data)
        return self

    def _matches(self, row):
        for k, v in self._filters:
            if row.get(k) != v:
                return False
        for k, vals in self._in_filters:
            if row.get(k) not in vals:
                return False
        for k, v in self._gte_filters:
            rv = row.get(k)
            if rv is None or str(rv) < str(v):
                return False
        for k, v in self._lte_filters:
            rv = row.get(k)
            if rv is None or str(rv) > str(v):
                return False
        return True

    def execute(self):
        res = MagicMock()
        rows = self.storage.get(self.table_name, [])
        matched = [r for r in rows if self._matches(r)]
        if self._update_data is not None:
            for r in matched:
                r.update(self._update_data)
            res.data = matched
            return res
        if self._limit is not None:
            matched = matched[: self._limit]
        res.data = matched
        return res


class _FakeDB:
    def __init__(self):
        now = datetime.now(timezone.utc)
        self.storage = {
            "user_profiles": [{"user_id": "u1", "telegram_chat_id": "123456", "raw_resume_text": "Om Ingle\nPython, FastAPI, Next.js"}],
            "opportunities": [
                {
                    "id": "opp-crm-1",
                    "user_id": "u1",
                    "title": "Backend Intern",
                    "company": "Razorpay",
                    "status": "APPLIED",
                    "pipeline_stage": "APPLIED",
                    "applied_at": (now - timedelta(days=8)).isoformat(),
                    "next_event_date": None,
                    "user_notes": "",
                    "followup_reminded": False,
                    "event_reminded": True,
                },
                {
                    "id": "opp-oa-1",
                    "user_id": "u1",
                    "title": "SDE Intern",
                    "company": "Postman",
                    "status": "APPLIED",
                    "pipeline_stage": "OA",
                    "applied_at": (now - timedelta(days=2)).isoformat(),
                    "next_event_date": (now + timedelta(hours=6)).isoformat(),
                    "user_notes": "HackerRank link in email",
                    "followup_reminded": False,
                    "event_reminded": False,
                },
            ],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


def test_crm_patch_sweeps_and_followup_callback():
    fake_db = _FakeDB()
    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    client = TestClient(main.app)

    try:
        future_dt = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
        with patch("main.get_db", return_value=fake_db):
            resp = client.patch(
                "/opportunities/opp-crm-1/crm",
                json={"pipeline_stage": "INTERVIEW", "next_event_date": future_dt, "user_notes": "Referred by Priya"},
            )
            assert resp.status_code == 200
            opp = resp.json()["opportunity"]
            assert opp["pipeline_stage"] == "INTERVIEW"
            assert opp["user_notes"] == "Referred by Priya"
            assert opp["event_reminded"] is False

        fake_db.storage["opportunities"][0]["pipeline_stage"] = "APPLIED"
        sent_calls = []

        async def fake_send_text(message_text, chat_id=None, reply_markup=None):
            sent_calls.append({"text": message_text, "chat_id": chat_id, "reply_markup": reply_markup})
            return 999

        with patch("main.get_db", return_value=fake_db), patch("main.async_send_telegram_text", side_effect=fake_send_text):
            main.run_followup_nudge_sweep()

        assert len(sent_calls) == 1
        assert sent_calls[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "followup:opp-crm-1"
        assert fake_db.storage["opportunities"][0]["followup_reminded"] is True

        sent_calls.clear()
        with patch("main.get_db", return_value=fake_db), patch("main.async_send_telegram_text", side_effect=fake_send_text):
            main.run_event_reminder_sweep()

        assert len(sent_calls) == 1
        assert "OA Reminder" in sent_calls[0]["text"]
        assert fake_db.storage["opportunities"][1]["event_reminded"] is True

        with patch.object(services, "generate_followup_message", return_value="Hi team, following up on my Backend Intern application!"):
            toast, draft_msg = bot_service.handle_bot_followup_callback(fake_db, "opp-crm-1", chat_id="123456")
            assert "Follow-up draft generated" in toast
            assert "Backend Intern" in draft_msg
    finally:
        main.app.dependency_overrides.clear()
