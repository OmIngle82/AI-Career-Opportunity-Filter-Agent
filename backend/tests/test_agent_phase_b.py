from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
from agent import distillation, orchestrator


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
            "user_profiles": [{"user_id": "u1", "muted_keywords": [], "min_alert_score": 60, "raw_resume_text": "Python"}],
            "sources": [{"id": "src-1", "user_id": "u1", "name": "Razorpay", "source_type": "ATS", "url_or_identifier": "https://boards.greenhouse.io/razorpay", "is_paused": False}],
            "opportunities": [
                {"id": "opp-1", "user_id": "u1", "title": "SDE Intern", "company": "Razorpay", "match_score": 90, "status": "INBOX", "is_official_source": True}
            ],
            "agent_search_schedules": [],
            "agent_conversations": [],
            "agent_messages": [],
            "agent_routing_examples": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


def test_cloud_single_tool_logs_and_promotes_on_second_hit():
    db = _FakeDB()
    fake_env = orchestrator.AgentEnvelope(
        reply="Here are the boards you are tracking.",
        tool_calls=[orchestrator.AgentToolCall(name="list_sources", args={})],
    )
    with (
        patch.object(orchestrator, "_invoke_agent_llm", return_value=fake_env),
        patch.object(orchestrator.local_classifier, "route_tier07_local_ml", return_value=None),
    ):
        # 1st hit -> logged, not yet promoted
        r1 = orchestrator.run_agent_chat(db, "u1", "what boards am i watching right now")
        assert r1["route_tier"] == "tier1_cloud"
        assert len(db.storage["agent_routing_examples"]) == 1
        assert db.storage["agent_routing_examples"][0]["hit_count"] == 1
        assert db.storage["agent_routing_examples"][0]["promoted_to_local"] is False

        # 2nd hit (after cache expiry) -> auto-promoted to local
        orchestrator._RESPONSE_CACHE.clear()
        r2 = orchestrator.run_agent_chat(db, "u1", "what boards am i watching right now")
        assert r2["route_tier"] == "tier1_cloud"
        assert db.storage["agent_routing_examples"][0]["hit_count"] == 2
        assert db.storage["agent_routing_examples"][0]["promoted_to_local"] is True

    # 3rd hit -> MUST execute via Tier-0.5 with 0 LLM calls
    orchestrator._RESPONSE_CACHE.clear()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        r3 = orchestrator.run_agent_chat(db, "u1", "what boards am i watching right now")
        assert r3["route_tier"] == "tier05_distilled"
        assert r3["handled_by"] == "tier05_distilled"
        assert "Razorpay" in r3["reply"]


def test_thumbs_feedback_promotes_and_demotes_and_force_cloud_logs_correction():
    db = _FakeDB()
    fake_env = orchestrator.AgentEnvelope(
        reply="Listed your feeds.",
        tool_calls=[orchestrator.AgentToolCall(name="list_sources", args={})],
    )
    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    try:
        with (
            patch.object(main, "get_db", return_value=db),
            patch.object(orchestrator, "_invoke_agent_llm", return_value=fake_env),
            patch.object(orchestrator.local_classifier, "route_tier07_local_ml", return_value=None),
        ):
            client = TestClient(main.app)
            r_chat = client.post("/agent/chat", json={"message": "check my tracked boards please"})
            assert r_chat.status_code == 200
            msg_id = r_chat.json()["message_id"]
            assert db.storage["agent_routing_examples"][0]["promoted_to_local"] is False

            # Thumbs up -> promotes immediately
            r_up = client.post("/agent/feedback", json={"message_id": msg_id, "feedback": 1})
            assert r_up.status_code == 200
            assert r_up.json()["promoted_to_local"] is True

            # Thumbs down -> immediately demotes
            r_dn = client.post("/agent/feedback", json={"message_id": msg_id, "feedback": -1})
            assert r_dn.status_code == 200
            assert r_dn.json()["promoted_to_local"] is False
            assert db.storage["agent_routing_examples"][0]["user_feedback"] == -1

            # force_cloud=True bypasses Tier-0 & Tier-0.5 and logs source='user_correction'
            r_force = client.post(
                "/agent/chat",
                json={"message": "check my tracked boards please", "force_cloud": True},
            )
            assert r_force.status_code == 200
            assert r_force.json()["route_tier"] == "tier1_cloud"
            assert db.storage["agent_routing_examples"][0]["source"] == "user_correction"
    finally:
        main.app.dependency_overrides.clear()


def test_destructive_tools_are_never_auto_promoted():
    db = _FakeDB()
    res = distillation.log_cloud_routing_example(
        db,
        "u1",
        "wipe all my old leads",
        tool_name="cleanup_inbox",
        tool_args={},
    )
    assert res is None
    assert len(db.storage["agent_routing_examples"]) == 0
