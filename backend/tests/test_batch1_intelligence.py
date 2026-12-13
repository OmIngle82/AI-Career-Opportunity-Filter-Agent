from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
import services
from agent import orchestrator


class _FakeQuery:
    def __init__(self, table_name, storage):
        self.table_name = table_name
        self.storage = storage
        self._filters = []
        self._in_filters = []
        self._insert_data = None
        self._limit = None

    def select(self, *args, **kwargs):
        return self

    def eq(self, k, v):
        self._filters.append((k, v))
        return self

    def in_(self, k, vals):
        self._in_filters.append((k, set(vals)))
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
        return self

    def _matches(self, row):
        if any(str(row.get(k)) != str(v) for k, v in self._filters):
            return False
        if any(row.get(k) not in vals for k, vals in self._in_filters):
            return False
        return True

    def execute(self):
        res = MagicMock()
        if self._insert_data is not None:
            res.data = [self._insert_data]
            return res
        matched = [r for r in self.storage[self.table_name] if self._matches(r)]
        if self._limit is not None:
            matched = matched[: self._limit]
        res.data = matched
        return res


class _FakeDB:
    def __init__(self):
        self.storage = {
            "user_profiles": [
                {
                    "user_id": "u_b1",
                    "graduation_batch": "2027",
                    "min_alert_score": 60,
                    "target_exam_tracks": ["GATE", "ISRO / DRDO / BARC"],
                    "raw_resume_text": (
                        "Om Ingle\n"
                        "CGPA: 9.45/10.0\n"
                        "Quality Assurance Intern | PTC Software (India) Pvt. Ltd.\n"
                        "Jul 2026 - Present\n"
                        "CropGuard AI | GitHub | View\n"
                        "Python, SQL, Machine Learning, Computer Vision, Next.js\n"
                    ),
                }
            ],
            "opportunities": [
                {
                    "id": "job-1",
                    "user_id": "u_b1",
                    "title": "Data Analytics Intern",
                    "company": "Rolls-Royce",
                    "category": "Internship",
                    "match_score": 78,
                    "status": "INBOX",
                    "is_official_source": True,
                    "apply_url": "https://rollsroyce.wd3.myworkdayjobs.com/job/1",
                },
                {
                    "id": "hack-1",
                    "user_id": "u_b1",
                    "title": "Neural Nexus AI/ML",
                    "company": "Unstop",
                    "category": "Hackathon",
                    "match_score": 85,
                    "status": "INBOX",
                    "is_official_source": False,
                    "apply_url": "https://unstop.com/hackathons/neural-nexus",
                },
            ],
            "agent_conversations": [],
            "agent_messages": [],
            "agent_routing_examples": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


def test_official_exam_registry_all_urls_valid():
    registry = services.load_official_exam_registry()
    assert len(registry) >= 5
    for entry in registry:
        clean = services.sanitize_and_validate_apply_url(entry["official_url"], category="Exam")
        assert clean is not None, f"Official exam URL failed validation: {entry['official_url']}"


def test_official_exam_registry_auto_computes_live_status():
    before = {e["family"]: e["status_label"] for e in services.load_official_exam_registry(today_iso="2026-12-13")}
    during = {e["family"]: e["status_label"] for e in services.load_official_exam_registry(today_iso="2026-12-15")}
    after = {e["family"]: e["status_label"] for e in services.load_official_exam_registry(today_iso="2027-01-13")}

    assert before["barc oces"] == "OPENING_SOON"
    assert during["barc oces"] == "OPEN"
    assert after["barc oces"] == "CLOSED"
    assert before["gate"] == "CLOSED"


def test_structured_resume_profile_extracts_hooks_without_bias():
    db = _FakeDB()
    prof = db.storage["user_profiles"][0]
    structured = services.extract_structured_resume_profile(prof)
    assert structured["cgpa"] == "9.45"
    assert structured["graduation_batch"] == "2027"
    assert "CropGuard AI" in structured["projects"]
    assert "PTC Software" in (structured["active_internship"] or "")
    assert "Python" in structured["strong_skills"]


def test_weekly_briefing_endpoint_and_tier0_shortcut():
    db = _FakeDB()
    main.app.dependency_overrides[main.get_current_user] = lambda: "u_b1"
    try:
        with patch.object(main, "get_db", return_value=db):
            client = TestClient(main.app)
            resp = client.get("/agent/briefing")
            assert resp.status_code == 200
            data = resp.json()
            assert data["urgent_exams"][0]["family"] == "barc oces"
            assert data["top_jobs"][0]["company"] == "Rolls-Royce"
            assert "CropGuard AI" in data["top_jobs"][0]["resume_hook"]
            assert data["top_hackathon"]["title"] == "Neural Nexus AI/ML"
            assert "Optional side-note" in data["optional_career_tip"]
    finally:
        main.app.dependency_overrides.clear()

    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        res = orchestrator.run_agent_chat(db, "u_b1", "top 5 briefing")
        assert res["route_tier"] == "tier0_local"
        assert "BARC OCES" in res["reply"]
        assert "Rolls-Royce" in res["reply"]
        assert "Optional side-note" in res["reply"]
