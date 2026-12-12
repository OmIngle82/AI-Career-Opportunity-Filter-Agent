from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
import fitz

import main
from agent import orchestrator


class _FakeQuery:
    def __init__(self, table_name, storage):
        self.table_name = table_name
        self.storage = storage
        self._filters = []
        self._insert_data = None
        self._update_data = None
        self._delete = False
        self._limit = None

    def select(self, *args, **kwargs):
        return self

    def eq(self, k, v):
        self._filters.append((k, v))
        return self

    def in_(self, k, vals):
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def insert(self, data):
        self._insert_data = dict(data)
        self._insert_data.setdefault("id", f"{self.table_name}-{len(self.storage[self.table_name]) + 1}")
        self.storage[self.table_name].append(self._insert_data)
        return self

    def update(self, data):
        self._update_data = dict(data)
        return self

    def delete(self):
        self._delete = True
        return self

    def _matches(self, row):
        return all(str(row.get(k)) == str(v) for k, v in self._filters)

    def execute(self):
        res = MagicMock()
        if self._insert_data is not None:
            res.data = [self._insert_data]
            return res
        matched = [r for r in self.storage[self.table_name] if self._matches(r)]
        if self._delete:
            self.storage[self.table_name] = [r for r in self.storage[self.table_name] if not self._matches(r)]
            res.data = matched
            return res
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
        self.storage = {
            "user_profiles": [
                {
                    "user_id": "u1",
                    "min_alert_score": 60,
                    "raw_resume_text": "Old resume",
                    "resume_tracks": [],
                    "quiet_hours_enabled": False,
                    "quiet_hours_start": "23:00",
                    "quiet_hours_end": "07:00",
                }
            ],
            "sources": [
                {"id": "src-1", "user_id": "u1", "name": "internfreak", "source_type": "TELEGRAM", "is_paused": False},
                {"id": "src-2", "user_id": "u1", "name": "Razorpay", "source_type": "ATS", "is_paused": False},
            ],
            "opportunities": [
                {
                    "id": "opp-low",
                    "user_id": "u1",
                    "title": "Low Match Role",
                    "company": "Acme",
                    "match_score": 35,
                    "status": "INBOX",
                    "application_deadline": None,
                },
                {
                    "id": "opp-high",
                    "user_id": "u1",
                    "title": "Backend Intern",
                    "company": "Razorpay",
                    "match_score": 90,
                    "status": "INBOX",
                    "application_deadline": "2027-01-30",
                },
            ],
            "agent_conversations": [],
            "agent_messages": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


def _make_pdf_bytes(text: str, pages: int = 1) -> bytes:
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 72), f"{text} Page {i + 1}")
    data = doc.tobytes()
    doc.close()
    return data


def test_upload_resume_rejects_oversized_and_parses_valid_pdf():
    db = _FakeDB()
    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    try:
        with patch.object(main, "get_db", return_value=db):
            client = TestClient(main.app)

            # Oversized PDF (> 5 MB) -> 413
            big_bytes = b"%PDF-1.4 " + (b"0" * (5 * 1024 * 1024 + 10))
            r_big = client.post(
                "/agent/upload-resume",
                files={"file": ("huge.pdf", big_bytes, "application/pdf")},
            )
            assert r_big.status_code == 413

            # Valid 6-page PDF -> capped at 4 pages, persisted to profile and agent_messages
            pdf_bytes = _make_pdf_bytes("Python FastAPI Docker AWS", pages=6)
            r_ok = client.post(
                "/agent/upload-resume",
                files={"file": ("om_resume.pdf", pdf_bytes, "application/pdf")},
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["pages_parsed"] == 4
            assert "om_resume.pdf" in body["reply"]
            assert "Python FastAPI" in db.storage["user_profiles"][0]["raw_resume_text"]
            assert len(db.storage["agent_messages"]) == 2
    finally:
        main.app.dependency_overrides.clear()


def test_tier0_quiet_hours_zero_llm_calls():
    db = _FakeDB()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must not be called")):
        res = orchestrator.run_agent_chat(db, "u1", "quiet hours 23:00 to 07:00")
        assert res["handled_by"] == "tier0"
        prof = db.storage["user_profiles"][0]
        assert prof["quiet_hours_enabled"] is True
        assert prof["quiet_hours_start"] == "23:00"
        assert prof["quiet_hours_end"] == "07:00"

        res_off = orchestrator.run_agent_chat(db, "u1", "disable quiet hours")
        assert res_off["handled_by"] == "tier0"
        assert db.storage["user_profiles"][0]["quiet_hours_enabled"] is False


def test_destructive_actions_require_confirmation():
    db = _FakeDB()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must not be called")):
        r_pause = orchestrator.run_agent_chat(db, "u1", "pause telegram")
        assert r_pause["confirmation_required"] is not None
        assert r_pause["confirmation_required"]["action"] == "set_source_type_paused"
        assert r_pause["confirmation_required"]["params"] == {"source_type": "TELEGRAM", "paused": True}
        # Must NOT have paused silently
        assert db.storage["sources"][0]["is_paused"] is False

        r_clean = orchestrator.run_agent_chat(db, "u1", "cleanup inbox")
        assert r_clean["confirmation_required"] is not None
        assert r_clean["confirmation_required"]["action"] == "cleanup_inbox"
        # Must NOT have archived silently
        assert db.storage["opportunities"][0]["status"] == "INBOX"


def test_confirm_endpoint_whitelist_approve_and_cancel():
    db = _FakeDB()
    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    try:
        with patch.object(main, "get_db", return_value=db):
            client = TestClient(main.app)

            # Non-whitelisted action -> 400
            r_bad = client.post(
                "/agent/confirm",
                json={"action": "drop_all_tables", "params": {}, "approved": True},
            )
            assert r_bad.status_code == 400

            # Cancel leaves state untouched
            r_cancel = client.post(
                "/agent/confirm",
                json={
                    "action": "set_source_type_paused",
                    "params": {"source_type": "TELEGRAM", "paused": True},
                    "approved": False,
                },
            )
            assert r_cancel.status_code == 200
            assert "Cancelled" in r_cancel.json()["reply"]
            assert db.storage["sources"][0]["is_paused"] is False

            # Approve executes pause on TELEGRAM only (ATS stays active)
            r_ok = client.post(
                "/agent/confirm",
                json={
                    "action": "set_source_type_paused",
                    "params": {"source_type": "TELEGRAM", "paused": True},
                    "approved": True,
                },
            )
            assert r_ok.status_code == 200
            assert db.storage["sources"][0]["is_paused"] is True
            assert db.storage["sources"][1]["is_paused"] is False
            assert {"type": "refresh_feed"} in r_ok.json()["ui_commands"]

            # Approve cleanup_inbox archives low-match item only
            r_clean = client.post(
                "/agent/confirm",
                json={"action": "cleanup_inbox", "params": {}, "approved": True},
            )
            assert r_clean.status_code == 200
            assert db.storage["opportunities"][0]["status"] == "DISMISSED"
            assert db.storage["opportunities"][1]["status"] == "INBOX"
    finally:
        main.app.dependency_overrides.clear()
