from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
import services


def test_compute_resume_rule_checks_pass_and_fail():
    strong_resume = (
        "Om Ingle\nom@example.com | +91 9876543210 | https://github.com/om | https://linkedin.com/in/om\n"
        "EDUCATION\nB.E. Computer Engineering, CGPA 8.9\n"
        "EXPERIENCE & PROJECTS\n"
        "- Built FastAPI backend reducing latency by 40% for 500 users.\n"
        "- Engineered React dashboard and automated CI pipelines saving 5 hours weekly.\n"
        "- Designed PostgreSQL schema and deployed Docker containers with 99% uptime.\n"
        "- Implemented Redis caching improving throughput by 3x.\n"
        "TECHNICAL SKILLS\nPython, FastAPI, TypeScript, Next.js, PostgreSQL, Docker\n"
    ) + ("project experience python fastapi react sql " * 35)

    checks = {c["rule"]: c for c in services.compute_resume_rule_checks(strong_resume)}
    assert checks["Contact & Links"]["status"] == "pass"
    assert checks["Standard ATS Sections"]["status"] == "pass"
    assert checks["Quantified Impact"]["status"] == "pass"
    assert checks["Action Verbs"]["status"] == "pass"
    assert checks["Length & Density"]["status"] == "pass"

    weak_checks = {c["rule"]: c for c in services.compute_resume_rule_checks("Just a short note without contact")}
    assert weak_checks["Contact & Links"]["status"] == "fail"
    assert weak_checks["Quantified Impact"]["status"] == "fail"
    assert weak_checks["Length & Density"]["status"] == "fail"


def test_resume_audit_endpoint_caching_and_validation():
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
                "user_profiles": [
                    {
                        "user_id": "u1",
                        "raw_resume_text": "Om Ingle | om@example.com | Built FastAPI + Next.js ATS system",
                        "resume_ats_audit": None,
                    },
                    {
                        "user_id": "u_empty",
                        "raw_resume_text": "",
                        "resume_ats_audit": None,
                    },
                ]
            }

        def table(self, name):
            return FakeQuery(name, self.storage)

    fake_db = FakeDB()
    client = TestClient(main.app)

    # 1. Empty resume returns 400
    main.app.dependency_overrides[main.get_current_user] = lambda: "u_empty"
    try:
        with patch("main.get_db", return_value=fake_db):
            r_empty = client.post("/profile/resume-audit", json={})
            assert r_empty.status_code == 400
    finally:
        main.app.dependency_overrides.clear()

    # 2. Valid resume audits once and caches on second call
    import hashlib
    expected_hash = hashlib.sha256(fake_db.storage["user_profiles"][0]["raw_resume_text"].encode()).hexdigest()[:16]
    mock_audit = {
        "ats_score": 78,
        "verdict": "Solid Base, Add Metrics",
        "pros": ["Clear tech stack", "Relevant full-stack project"],
        "cons": ["Missing quantified metrics", "Add GitHub link"],
        "missing_sections": ["GitHub Link"],
        "top_improvements": ["Add % latency improvement to FastAPI bullet"],
        "rule_checks": [],
        "resume_hash": expected_hash,
    }

    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    try:
        with patch("main.get_db", return_value=fake_db), \
             patch("main.audit_resume_ats", return_value=mock_audit) as mock_fn:
            r1 = client.post("/profile/resume-audit", json={"force_refresh": False})
            assert r1.status_code == 200
            assert r1.json()["cached"] is False
            assert r1.json()["audit"]["ats_score"] == 78
            assert mock_fn.call_count == 1

            r2 = client.post("/profile/resume-audit", json={"force_refresh": False})
            assert r2.status_code == 200
            assert r2.json()["cached"] is True
            assert mock_fn.call_count == 1
    finally:
        main.app.dependency_overrides.clear()
