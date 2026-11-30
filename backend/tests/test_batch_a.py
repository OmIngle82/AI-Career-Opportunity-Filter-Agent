from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
import services


def test_single_flight_lock_skips_concurrent_sweep():
    acquired = main._outbox_sweep_lock.acquire(blocking=False)
    assert acquired is True
    try:
        with patch("main.get_db") as mock_get_db:
            main.run_telegram_outbox_retry_sweep()
            mock_get_db.assert_not_called()
    finally:
        main._outbox_sweep_lock.release()


def test_telegram_webhook_secret_validation(monkeypatch):
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "super-secret-123")
    client = TestClient(main.app)

    r_bad = client.post("/telegram/webhook", json={"update_id": 1}, headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"})
    assert r_bad.status_code == 403

    r_missing = client.post("/telegram/webhook", json={"update_id": 1})
    assert r_missing.status_code == 403

    with patch("bot_service.process_telegram_webhook_update"):
        r_ok = client.post(
            "/telegram/webhook",
            json={"update_id": 1},
            headers={"X-Telegram-Bot-Api-Secret-Token": "super-secret-123"},
        )
        assert r_ok.status_code == 200
        assert r_ok.json() == {"ok": True}


def test_source_auto_pause_and_reset_endpoint():
    class FakeQuery:
        def __init__(self, table_name, storage):
            self.table_name = table_name
            self.storage = storage
            self._filters = []
            self._update_data = None

        def select(self, *args, **kwargs):
            return self

        def eq(self, k, v):
            self._filters.append((k, v))
            return self

        def update(self, data):
            self._update_data = dict(data)
            return self

        def execute(self):
            res = MagicMock()
            rows = [r for r in self.storage[self.table_name] if all(r.get(k) == v for k, v in self._filters)]
            if self._update_data is not None:
                for r in rows:
                    r.update(self._update_data)
            res.data = rows
            return res

    class FakeDB:
        def __init__(self):
            self.storage = {
                "sources": [
                    {
                        "id": "src-1",
                        "user_id": "u1",
                        "name": "Acme Workday",
                        "consecutive_failures": 0,
                        "last_error": None,
                        "is_paused": False,
                    }
                ]
            }

        def table(self, name):
            return FakeQuery(name, self.storage)

    fake_db = FakeDB()
    src = fake_db.storage["sources"][0]

    for i in range(1, 6):
        failures = services.record_source_failure(fake_db, src, f"HTTP 429 attempt {i}")
        assert failures == i

    assert src["consecutive_failures"] == 5
    assert src["is_paused"] is True
    assert "HTTP 429 attempt 5" in src["last_error"]

    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    client = TestClient(main.app)
    try:
        with patch("main.get_db", return_value=fake_db):
            resp = client.post("/sources/src-1/reset")
            assert resp.status_code == 200
            reset_src = resp.json()["source"]
            assert reset_src["consecutive_failures"] == 0
            assert reset_src["is_paused"] is False
            assert reset_src["last_error"] is None
    finally:
        main.app.dependency_overrides.clear()


def test_profile_test_telegram_and_health(monkeypatch):
    class FakeQuery:
        def __init__(self, table_name, storage):
            self.table_name = table_name
            self.storage = storage
            self._filters = []

        def select(self, *args, **kwargs):
            return self

        def eq(self, k, v):
            self._filters.append((k, v))
            return self

        def execute(self):
            res = MagicMock()
            res.data = [r for r in self.storage[self.table_name] if all(r.get(k) == v for k, v in self._filters)]
            return res

    class FakeDB:
        def __init__(self):
            self.storage = {
                "user_profiles": [{"user_id": "u1", "telegram_chat_id": "1220500210"}],
                "opportunities": [{"id": "o1", "user_id": "u1", "telegram_notified": False}],
            }

        def table(self, name):
            return FakeQuery(name, self.storage)

    fake_db = FakeDB()
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "sec")
    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example.onrender.com")

    async def fake_send_text(msg, chat_id=None, reply_markup=None):
        assert chat_id == "1220500210"
        return 777

    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    client = TestClient(main.app)
    try:
        with patch("main.get_db", return_value=fake_db), patch("main.async_send_telegram_text", side_effect=fake_send_text):
            r_health = client.get("/telegram/health")
            assert r_health.status_code == 200
            assert r_health.json() == {
                "webhook_configured": True,
                "secret_enabled": True,
                "pending_outbox_count": 1,
            }

            r_test = client.post("/profile/test-telegram", json={})
            assert r_test.status_code == 200
            assert r_test.json()["ok"] is True
            assert r_test.json()["message_id"] == 777
    finally:
        main.app.dependency_overrides.clear()
