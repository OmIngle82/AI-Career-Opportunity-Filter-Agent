from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
import pytest

import main
from agent import local_classifier, orchestrator


class _FakeQuery:
    def __init__(self, table_name, storage):
        self.table_name = table_name
        self.storage = storage
        self._filters = []
        self._in_filters = []
        self._insert_data = None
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
                    "user_id": "u_c",
                    "muted_keywords": [],
                    "min_alert_score": 60,
                    "quiet_hours_enabled": False,
                    "raw_resume_text": "Python FastAPI",
                }
            ],
            "sources": [
                {"id": "src-1", "user_id": "u_c", "name": "internfreak", "source_type": "TELEGRAM", "is_paused": False},
            ],
            "opportunities": [
                {
                    "id": "opp-1",
                    "user_id": "u_c",
                    "title": "Backend Intern",
                    "company": "Razorpay",
                    "match_score": 92,
                    "status": "INBOX",
                    "is_official_source": True,
                },
                {
                    "id": "opp-low",
                    "user_id": "u_c",
                    "title": "Low Match",
                    "company": "Acme",
                    "match_score": 30,
                    "status": "INBOX",
                    "is_official_source": False,
                },
            ],
            "agent_search_schedules": [
                {"id": "sch-1", "user_id": "u_c", "label": "Pune Python", "interval_hours": 24, "enabled": True}
            ],
            "agent_conversations": [],
            "agent_messages": [],
            "agent_routing_examples": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


@pytest.mark.parametrize(
    "query",
    [
        "which career boards am i following",
        "what feeds are connected right now",
        "what automated searches are running",
        "show my recurring web hunts",
        "keep alerts silent overnight",
        "silence bot pings late at night",
        "how many leads are sitting in my dashboard",
        "give me tracker overview numbers",
        "avoid postings that mention bond",
        "exclude listings mentioning unpaid",
        "recommend my best job right now",
        "where should i send my resume first",
    ],
)
def test_held_out_queries_resolve_via_tier07_local_ml_zero_llm(query):
    db = _FakeDB()
    local_classifier.invalidate_user_classifier("u_c")
    orchestrator._RESPONSE_CACHE.clear()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        res = orchestrator.run_agent_chat(db, "u_c", query)
    assert res["route_tier"] == "tier07_local_ml"
    assert res["confirmation_required"] is None


@pytest.mark.parametrize(
    "query",
    [
        "Compare Razorpay vs PhonePe for my backend resume",
        "why is my match score low for this role",
        "help me prepare for system design interviews",
        "explain microservices vs monolith simply",
    ],
)
def test_open_ended_queries_escalate_to_cloud_ai(query):
    db = _FakeDB()
    local_classifier.invalidate_user_classifier("u_c")
    clf = local_classifier.get_user_classifier(db, "u_c")
    label, conf = clf.predict(query)
    assert label == "open_ended_chat" or conf < local_classifier.CONFIDENCE_THRESHOLD

    res = local_classifier.route_tier07_local_ml(db, "u_c", query)
    assert res is None


def test_tier07_destructive_intents_require_confirmation():
    db = _FakeDB()
    local_classifier.invalidate_user_classifier("u_c")
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        r_clean = orchestrator.run_agent_chat(db, "u_c", "declutter expired listings from my feed")
        assert r_clean["route_tier"] == "tier07_local_ml"
        assert r_clean["confirmation_required"]["action"] == "cleanup_inbox"
        # Must NOT have silently archived
        assert db.storage["opportunities"][1]["status"] == "INBOX"

        r_pause = orchestrator.run_agent_chat(db, "u_c", "freeze all telegram sources")
        assert r_pause["route_tier"] == "tier07_local_ml"
        assert r_pause["confirmation_required"]["action"] == "set_source_type_paused"
        assert db.storage["sources"][0]["is_paused"] is False


def test_classifier_json_roundtrip_and_stats_include_tier07():
    clf = local_classifier.PurePythonTfidfClassifier().fit(local_classifier.SEED_DATASET)
    serialized = clf.to_json()
    restored = local_classifier.PurePythonTfidfClassifier.from_json(serialized)

    orig_lbl, orig_conf = clf.predict("which career boards am i following")
    rest_lbl, rest_conf = restored.predict("which career boards am i following")
    assert orig_lbl == rest_lbl == "list_sources"
    assert abs(orig_conf - rest_conf) < 1e-4

    orchestrator._USER_STATS.pop("u_c_stats", None)
    orchestrator._record_stat("u_c_stats", "tier07_local_ml")
    orchestrator._record_stat("u_c_stats", "tier1_cloud")

    main.app.dependency_overrides[main.get_current_user] = lambda: "u_c_stats"
    try:
        client = TestClient(main.app)
        resp = client.get("/agent/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert data["tier07_local_ml"] == 1
        assert data["local_hit_rate_pct"] == 50.0
        assert data["est_tokens_saved"] == 1000
    finally:
        main.app.dependency_overrides.clear()
