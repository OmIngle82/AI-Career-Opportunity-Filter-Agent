from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
from scraper import exam_radar
from services import sanitize_and_validate_apply_url


def test_exam_radar_queries_are_year_stamped_and_include_hackathons():
    profile = {"target_exam_tracks": ["GATE", "ISRO / DRDO / BARC", "Off-Campus Hackathons"]}
    queries = exam_radar.select_exam_queries_for_profile(profile)
    joined = " ".join(q for _, q in queries)
    assert "2027" in joined
    assert "unstop.com/hackathons" in joined
    assert "devpost.com" in joined
    # Hackathon URLs must pass validator under category='Hackathon'
    assert sanitize_and_validate_apply_url("https://unstop.com/hackathons/neural-nexus", category="Hackathon") is not None
    assert sanitize_and_validate_apply_url("https://devpost.com/hackathons", category="Hackathon") is not None


def test_exams_tracker_endpoint_filters_and_sorts():
    fake_db = MagicMock()
    prof_q = MagicMock()
    prof_q.select.return_value = prof_q
    prof_q.eq.return_value = prof_q
    prof_q.execute.return_value = MagicMock(data=[{"target_exam_tracks": ["GATE", "ISRO / DRDO / BARC"]}])
    fake_db.table.return_value = prof_q

    main.app.dependency_overrides[main.get_current_user] = lambda: "u_tr"
    try:
        with patch.object(main, "get_db", return_value=fake_db):
            client = TestClient(main.app)
            resp = client.get("/exams/tracker")
            assert resp.status_code == 200
            exams = resp.json()["exams"]
            assert len(exams) >= 3
            assert exams[0]["family"] == "barc oces"
            assert exams[0]["status_label"] == "OPENING_SOON"
            assert exams[0]["official_url"] == "https://www.barcocesexam.in"
    finally:
        main.app.dependency_overrides.clear()
