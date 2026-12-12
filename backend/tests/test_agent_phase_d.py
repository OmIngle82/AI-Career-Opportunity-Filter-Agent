from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient

import main
from agent import orchestrator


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
            "user_profiles": [{"user_id": "u_d", "muted_keywords": [], "raw_resume_text": "Python FastAPI"}],
            "sources": [],
            "opportunities": [
                {
                    "id": f"opp-{i}",
                    "user_id": "u_d",
                    "title": f"Role {i}",
                    "company": "Razorpay" if i == 1 else f"Company{i}",
                    "match_score": 90 - i,
                    "status": "INBOX",
                    "created_at": f"2026-12-0{i}T00:00:00Z",
                    "pros": ["Strong Python fit"] if i == 1 else [],
                    "cons": ["Hybrid"] if i == 1 else [],
                }
                for i in range(1, 9)
            ],
            "agent_conversations": [],
            "agent_messages": [],
            "agent_routing_examples": [],
            "agent_search_schedules": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


def test_context_pruning_config_only_and_single_company():
    db = _FakeDB()
    # Config-only query omits opportunities block completely
    cfg_opps, cfg_block = orchestrator._select_pruned_opportunities(db, "u_d", "how are my sources and alerts configured?")
    assert cfg_opps == []
    assert cfg_block == ""

    # General query includes all 8 summaries
    gen_opps, gen_block = orchestrator._select_pruned_opportunities(db, "u_d", "what should I focus on today?")
    assert len(gen_opps) == 8
    assert len(gen_block) > len(cfg_block)

    # Single-company query includes ONLY Razorpay with pros/cons
    comp_opps, comp_block = orchestrator._select_pruned_opportunities(db, "u_d", "tell me about Razorpay pros and cons")
    assert len(comp_opps) == 1
    assert comp_opps[0]["company"] == "Razorpay"
    assert "Strong Python fit" in comp_block
    assert "Company2" not in comp_block


def test_ttl_cache_hits_and_busts_on_inbox_change_or_force_cloud():
    db = _FakeDB()
    orchestrator._RESPONSE_CACHE.clear()
    fake_env = orchestrator.AgentEnvelope(reply="Razorpay looks great for Python!", tool_calls=[])

    with patch.object(orchestrator, "_invoke_agent_llm", return_value=fake_env) as mock_llm:
        r1 = orchestrator.run_agent_chat(db, "u_d", "tell me about Razorpay backend fit")
        assert r1["route_tier"] == "tier1_cloud"
        assert mock_llm.call_count == 1

        # Repeat read-only query -> cache hit (0 LLM calls)
        r2 = orchestrator.run_agent_chat(db, "u_d", "tell me about Razorpay backend fit")
        assert r2["route_tier"] == "tier0_cache"
        assert mock_llm.call_count == 1

        # force_cloud=True bypasses cache
        r3 = orchestrator.run_agent_chat(db, "u_d", "tell me about Razorpay backend fit", force_cloud=True)
        assert r3["route_tier"] == "tier1_cloud"
        assert mock_llm.call_count == 2

        # Inbox mutation busts cache automatically
        db.storage["opportunities"].append({
            "id": "opp-99",
            "user_id": "u_d",
            "title": "New Role",
            "company": "NewCo",
            "match_score": 88,
            "status": "INBOX",
            "created_at": "2026-12-12T00:00:00Z",
        })
        r4 = orchestrator.run_agent_chat(db, "u_d", "tell me about Razorpay backend fit")
        assert r4["route_tier"] == "tier1_cloud"
        assert mock_llm.call_count == 3


def test_agent_stats_endpoint_accuracy():
    orchestrator._USER_STATS.pop("u_stats", None)
    orchestrator._record_stat("u_stats", "tier0_local")
    orchestrator._record_stat("u_stats", "tier05_distilled")
    orchestrator._record_stat("u_stats", "tier0_cache")
    orchestrator._record_stat("u_stats", "tier1_cloud")

    main.app.dependency_overrides[main.get_current_user] = lambda: "u_stats"
    try:
        client = TestClient(main.app)
        resp = client.get("/agent/stats")
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_turns"] == 4
        assert data["local_hit_rate_pct"] == 75.0
        assert data["est_tokens_saved"] == 3000
    finally:
        main.app.dependency_overrides.clear()
