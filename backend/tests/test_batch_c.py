from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
import notifier
import services


def test_quiet_hours_ist_midnight_wrap():
    prof_on = {
        "quiet_hours_enabled": True,
        "quiet_hours_start": "23:00",
        "quiet_hours_end": "07:00",
    }
    # 23:30 IST = 18:00 UTC -> inside quiet hours
    utc_inside_late = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)
    assert notifier.is_in_quiet_hours(prof_on, now_utc=utc_inside_late) is True

    # 03:00 IST = 21:30 UTC (previous day) -> inside quiet hours
    utc_inside_early = datetime(2026, 11, 29, 21, 30, tzinfo=timezone.utc)
    assert notifier.is_in_quiet_hours(prof_on, now_utc=utc_inside_early) is True

    # 14:00 IST = 08:30 UTC -> outside quiet hours
    utc_outside = datetime(2026, 11, 30, 8, 30, tzinfo=timezone.utc)
    assert notifier.is_in_quiet_hours(prof_on, now_utc=utc_outside) is False

    # Disabled -> always False
    assert notifier.is_in_quiet_hours({"quiet_hours_enabled": False}, now_utc=utc_inside_late) is False


def test_prepare_resume_tracks_caps_and_fallback():
    tracks = [
        {"id": "t1", "name": "Java Backend", "text": ("Java Spring Boot Kafka Docker " * 70).strip()},
        {"id": "t2", "name": "Python AI", "text": "Python FastAPI PyTorch LangChain"},
        {"id": "t3", "name": "Full Stack", "text": "Next.js TypeScript React Tailwind"},
        {"id": "t4", "name": "Extra Ignored", "text": "Should be capped at 3"},
    ]
    prepared = services.prepare_resume_tracks(tracks)
    assert len(prepared) == 3
    assert [t["name"] for t in prepared] == ["Java Backend", "Python AI", "Full Stack"]
    assert len(prepared[0]["summary"].split()) <= 150
    assert len(prepared[0]["summary"]) <= 900
    assert services.prepare_resume_tracks([]) == []


def test_opportunities_insights_funnel_and_skills():
    now = datetime.now(timezone.utc)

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
                "opportunities": [
                    {
                        "user_id": "u1",
                        "status": "APPLIED",
                        "pipeline_stage": "APPLIED",
                        "match_score": 80,
                        "created_at": now.isoformat(),
                        "prep_analysis": {"missing_skills_or_topics": ["Docker", "Kubernetes"]},
                    },
                    {
                        "user_id": "u1",
                        "status": "APPLIED",
                        "pipeline_stage": "OA",
                        "match_score": 85,
                        "created_at": now.isoformat(),
                        "prep_analysis": {"missing_skills_or_topics": ["Docker", "Redis"]},
                    },
                    {
                        "user_id": "u1",
                        "status": "APPLIED",
                        "pipeline_stage": "INTERVIEW",
                        "match_score": 90,
                        "created_at": now.isoformat(),
                        "prep_analysis": {"missing_skills_or_topics": ["Docker"]},
                    },
                    {
                        "user_id": "u1",
                        "status": "APPLIED",
                        "pipeline_stage": "OFFER",
                        "match_score": 92,
                        "created_at": now.isoformat(),
                        "prep_analysis": None,
                    },
                    {
                        "user_id": "u1",
                        "status": "INBOX",
                        "match_score": 40,  # < 60, should be excluded from top_missing_skills
                        "created_at": now.isoformat(),
                        "prep_analysis": {"missing_skills_or_topics": ["PHP"]},
                    },
                ]
            }

        def table(self, name):
            return FakeQuery(name, self.storage)

    fake_db = FakeDB()
    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    client = TestClient(main.app)
    try:
        with patch("main.get_db", return_value=fake_db):
            resp = client.get("/opportunities/insights")
            assert resp.status_code == 200
            data = resp.json()
            assert data["funnel"] == {
                "total_applied": 4,
                "applied": 1,
                "oa": 1,
                "interview": 1,
                "offer": 1,
                "rejected": 0,
            }
            skills = data["top_missing_skills"]
            assert skills[0] == {"keyword": "Docker", "count": 3}
            assert all(s["keyword"] != "PHP" for s in skills)
    finally:
        main.app.dependency_overrides.clear()
