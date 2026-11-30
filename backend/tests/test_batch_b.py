from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
import services


def test_normalize_canonical_url():
    dirty = "HTTPS://Boards.Greenhouse.io/razorpay/jobs/12345/?utm_source=telegram&utm_medium=social&ref=internfreak&fbclid=abc#apply"
    clean = services.normalize_canonical_url(dirty)
    assert clean == "https://boards.greenhouse.io/razorpay/jobs/12345"

    # Preserve meaningful non-tracking params like gh_jid
    with_id = "https://boards.greenhouse.io/acme/jobs?gh_jid=98765&gh_src=linkedin&trk=feed"
    assert services.normalize_canonical_url(with_id) == "https://boards.greenhouse.io/acme/jobs?gh_jid=98765"


def test_word_boundary_and_company_scoped_mute_matching():
    # Word boundary: "bond" must NOT match "secondary", "ai" must NOT match "email"
    assert services.matches_muted_keywords("Secondary school email", "Backend Intern", "Google", ["bond", "ai"]) is None
    assert services.matches_muted_keywords("2 year service bond required", "Backend Intern", "Google", ["bond"]) == "bond"

    # Company-scoped: "company:tcs" matches company="TCS Digital", NOT text="TCS NQT" when company="Google"
    assert services.matches_muted_keywords("Preparing for TCS NQT", "SDE Intern", "Google", ["company:tcs"]) is None
    assert services.matches_muted_keywords("Entry level developer", "SDE", "TCS Digital", ["company:tcs"]) == "company:tcs"


def test_tailor_bullets_endpoint_and_caching():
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
                "user_profiles": [{"user_id": "u1", "raw_resume_text": "Built FastAPI + Next.js job filter"}],
                "opportunities": [
                    {
                        "id": "opp-b1",
                        "user_id": "u1",
                        "title": "Backend Intern",
                        "company": "Postman",
                        "description": "Python, Docker, Redis",
                        "prep_analysis": {"missing_skills_or_topics": ["Docker", "Redis"]},
                    }
                ],
            }

        def table(self, name):
            return FakeQuery(name, self.storage)

    fake_db = FakeDB()
    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    client = TestClient(main.app)

    bullets_mock = [
        "Engineered a FastAPI ingestion pipeline containerized with Docker for reliable local/cloud parity.",
        "Optimized API response caching strategies inspired by Redis patterns to reduce duplicate LLM calls.",
    ]

    try:
        with patch("main.get_db", return_value=fake_db), \
             patch("main.generate_tailored_bullets", return_value=bullets_mock) as mock_gen:
            r1 = client.post("/opportunities/opp-b1/tailor-bullets", json={"force_refresh": False})
            assert r1.status_code == 200
            assert r1.json() == {"bullets": bullets_mock, "cached": False}
            assert fake_db.storage["opportunities"][0]["prep_analysis"]["tailored_bullets"] == bullets_mock
            assert mock_gen.call_count == 1

            # Second call should return cached bullets without calling LLM
            r2 = client.post("/opportunities/opp-b1/tailor-bullets", json={"force_refresh": False})
            assert r2.status_code == 200
            assert r2.json() == {"bullets": bullets_mock, "cached": True}
            assert mock_gen.call_count == 1
    finally:
        main.app.dependency_overrides.clear()
