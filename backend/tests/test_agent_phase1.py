from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
from agent import orchestrator, tools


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
            "user_profiles": [{"user_id": "u1", "muted_keywords": [], "raw_resume_text": "Python FastAPI"}],
            "sources": [],
            "opportunities": [
                {
                    "id": "opp-1",
                    "user_id": "u1",
                    "title": "Backend Intern",
                    "company": "Razorpay",
                    "match_score": 92,
                    "status": "INBOX",
                    "is_official_source": True,
                    "application_deadline": "2026-12-25",
                    "tags": ["Python"],
                },
                {
                    "id": "opp-2",
                    "user_id": "u1",
                    "title": "Frontend Intern",
                    "company": "Postman",
                    "match_score": 85,
                    "status": "SAVED",
                    "is_official_source": True,
                    "tags": ["Next.js"],
                },
            ],
            "agent_conversations": [],
            "agent_messages": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


def test_tier0_router_handles_routine_commands_without_llm():
    db = _FakeDB()
    with patch("agent.orchestrator._invoke_agent_llm") as mock_llm:
        r_mute = orchestrator.run_agent_chat(db, "u1", "mute bond")
        assert r_mute["handled_by"] == "tier0"
        assert "bond" in db.storage["user_profiles"][0]["muted_keywords"]

        r_src = orchestrator.run_agent_chat(db, "u1", "add https://t.me/internfreak")
        assert r_src["handled_by"] == "tier0"
        assert len(db.storage["sources"]) == 1
        assert db.storage["sources"][0]["source_type"] == "TELEGRAM"

        r_saved = orchestrator.run_agent_chat(db, "u1", "show saved")
        assert r_saved["handled_by"] == "tier0"
        assert r_saved["ui_commands"] == [{"type": "switch_tab", "tab": "SAVED"}]

        mock_llm.assert_not_called()


def test_tool_whitelist_and_max_two_tools_per_turn():
    db = _FakeDB()
    try:
        tools.execute_safe_tool(db, "u1", "drop_database", {})
        assert False, "Expected ValueError for non-whitelisted tool"
    except ValueError:
        pass

    env = orchestrator.AgentEnvelope(
        reply="Checking your top options and sources.",
        tool_calls=[
            orchestrator.AgentToolCall(name="list_sources", args={}),
            orchestrator.AgentToolCall(name="recommend_apply_first", args={}),
            orchestrator.AgentToolCall(name="update_muted_keywords", args={"add": ["should_not_run"]}),
        ],
    )
    with patch("agent.orchestrator._invoke_agent_llm", return_value=env):
        res = orchestrator.run_agent_chat(db, "u1", "Summarize everything for me")
        assert res["handled_by"] == "tier1_llm"
        assert len(res["actions_taken"]) == 2
        assert "should_not_run" not in db.storage["user_profiles"][0]["muted_keywords"]


def test_graceful_sql_fallback_when_all_llms_fail():
    db = _FakeDB()
    with patch("agent.orchestrator._invoke_agent_llm", side_effect=RuntimeError("429 all providers")):
        res = orchestrator.run_agent_chat(db, "u1", "Compare Razorpay and Stripe for my backend resume")
        assert res["handled_by"] == "sql_fallback"
        assert "Razorpay" in res["reply"]
        assert any(c["type"] == "highlight_opportunity" and c["id"] == "opp-1" for c in res["ui_commands"])


def test_agent_chat_endpoint_persists_messages_and_ui_commands():
    db = _FakeDB()
    main.app.dependency_overrides[main.get_current_user] = lambda: "u1"
    client = TestClient(main.app)
    try:
        with patch("main.get_db", return_value=db), \
             patch("agent.orchestrator._invoke_agent_llm", side_effect=RuntimeError("429")):
            resp = client.post("/agent/chat", json={"message": "which job should I apply first?"})
            assert resp.status_code == 200
            data = resp.json()
            assert data["ui_commands"][0]["type"] == "highlight_opportunity"
            assert len(db.storage["agent_messages"]) == 2
    finally:
        main.app.dependency_overrides.clear()
