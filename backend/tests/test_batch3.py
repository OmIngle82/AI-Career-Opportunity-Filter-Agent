from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main as main_mod


def test_batch3_outreach_prep_and_cleanup_mocked():
    class FakeQuery:
        def __init__(self, table_name, storage):
            self.table_name = table_name
            self.storage = storage
            self._filters = []
            self._in_filters = []
            self._update_data = None

        def select(self, *args, **kwargs):
            return self

        def eq(self, k, v):
            self._filters.append((k, v))
            return self

        def in_(self, k, vals):
            self._in_filters.append((k, set(vals)))
            return self

        def update(self, data):
            self._update_data = dict(data)
            return self

        def execute(self):
            res = MagicMock()
            rows = self.storage.get(self.table_name, [])
            matched = []
            for r in rows:
                ok = all(r.get(k) == v for k, v in self._filters)
                ok = ok and all(r.get(k) in vals for k, vals in self._in_filters)
                if ok:
                    matched.append(r)
            if self._update_data is not None:
                for r in matched:
                    r.update(self._update_data)
            res.data = matched
            return res

    class FakeDB:
        def __init__(self):
            self.storage = {
                "user_profiles": [{"user_id": "u1", "min_alert_score": 60, "raw_resume_text": "Om\nPython"}],
                "opportunities": [
                    {"id": "opp-1", "user_id": "u1", "title": "SDE Intern", "company": "Acme", "match_score": 80, "status": "INBOX"},
                    {"id": "opp-low", "user_id": "u1", "title": "Low Match", "company": "Foo", "match_score": 30, "status": "INBOX"},
                ],
            }

        def table(self, name):
            return FakeQuery(name, self.storage)

    fake_db = FakeDB()
    main_mod.app.dependency_overrides[main_mod.get_current_user] = lambda: "u1"
    client = TestClient(main_mod.app)

    try:
        with patch("main.get_db", return_value=fake_db), \
             patch("main.generate_cold_outreach", return_value="Hi team, I would love a referral for SDE Intern at Acme!"), \
             patch("main.generate_prep_analysis", return_value={
                 "matching_strengths": ["Python"],
                 "missing_skills_or_topics": ["Docker"],
                 "prep_checklist": ["Review Docker basics"],
                 "estimated_prep_focus": "2 days",
             }):
            r_ref = client.post("/opportunities/opp-1/outreach", json={"tone": "referral_request", "force_refresh": True})
            assert r_ref.status_code == 200
            assert r_ref.json()["tone"] == "referral_request" and r_ref.json()["cached"] is False

            r_prep = client.post("/opportunities/opp-1/prep", json={"force_refresh": True})
            assert r_prep.status_code == 200
            assert r_prep.json()["cached"] is False and len(r_prep.json()["prep"]["prep_checklist"]) == 1

            r_clean = client.post("/opportunities/cleanup")
            assert r_clean.status_code == 200 and r_clean.json()["cleaned_count"] == 1
    finally:
        main_mod.app.dependency_overrides.clear()
