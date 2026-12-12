from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
import pytest

import main
from agent import orchestrator, tools


class _FakeQuery:
    def __init__(self, table_name, storage):
        self.table_name = table_name
        self.storage = storage
        self._filters = []
        self._insert_data = None
        self._update_data = None
        self._delete = False
        self._limit = None

    def select(self, *args, **kwargs):
        return self

    def eq(self, k, v):
        self._filters.append((k, v))
        return self

    def in_(self, k, vals):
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

    def delete(self):
        self._delete = True
        return self

    def _matches(self, row):
        return all(str(row.get(k)) == str(v) for k, v in self._filters)

    def execute(self):
        res = MagicMock()
        if self._insert_data is not None:
            res.data = [self._insert_data]
            return res
        matched = [r for r in self.storage[self.table_name] if self._matches(r)]
        if self._delete:
            self.storage[self.table_name] = [r for r in self.storage[self.table_name] if not self._matches(r)]
            res.data = matched
            return res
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
            "user_profiles": [{"user_id": "u1", "min_alert_score": 60, "muted_keywords": []}],
            "opportunities": [],
            "agent_search_schedules": [],
            "agent_conversations": [],
            "agent_messages": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


def test_run_custom_search_deduplicates_and_returns_suggested_actions():
    db = _FakeDB()
    fake_cands = [
        {"title": "Python Intern", "url": "https://boards.greenhouse.io/acme/jobs/1?utm_source=x", "snippet": "Pune Python intern"},
        {"title": "Python Intern Dup", "url": "https://boards.greenhouse.io/acme/jobs/1", "snippet": "Duplicate URL"},
    ]
    fake_eval = [
        {
            "title": "Python Intern",
            "company": "Acme",
            "match_score": 88,
            "apply_url": "https://boards.greenhouse.io/acme/jobs/1",
            "summary": "Great fit",
            "tags": ["Python", "Pune"],
        }
    ]
    with (
        patch.object(tools, "_fetch_ddg_candidates", return_value=fake_cands),
        patch("services.is_fuzzy_duplicate", side_effect=[False, False]),
        patch("services.extract_and_evaluate_opportunities", return_value=fake_eval),
        patch("httpx.Client.get", side_effect=Exception("skip live fetch")),
    ):
        res = tools.run_custom_search(db, "u1", query="Python Intern", location="Pune")

    assert res["saved_count"] == 1
    assert len(db.storage["opportunities"]) == 1
    assert len(res["suggested_actions"]) == 2
    labels = [a["label"] for a in res["suggested_actions"]]
    assert "Schedule this search daily" in labels
    assert "Pause Telegram channels" in labels


def test_create_schedule_caps_at_five_and_tier0_lists_without_llm():
    db = _FakeDB()
    for i in range(5):
        tools.create_search_schedule(db, "u1", label=f"Search {i}", query=f"Python {i}", location="Pune")

    with pytest.raises(ValueError, match="5 active schedules"):
        tools.create_search_schedule(db, "u1", label="Extra", query="Java", location="Mumbai")

    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must not be called")):
        res = orchestrator.run_agent_chat(db, "u1", "show my schedules")
        assert res["handled_by"] == "tier0"
        assert "5" in res["reply"]
        assert "Search 0" in res["reply"]


def test_run_due_agent_search_schedules_skips_non_due_and_updates_last_run():
    db = _FakeDB()
    now = datetime.now(timezone.utc)
    db.storage["agent_search_schedules"] = [
        {
            "id": "sched-due",
            "user_id": "u1",
            "label": "Due Pune Python",
            "query": "Python Intern",
            "location": "Pune",
            "interval_hours": 24,
            "enabled": True,
            "last_run_at": (now - timedelta(hours=30)).isoformat(),
        },
        {
            "id": "sched-fresh",
            "user_id": "u1",
            "label": "Fresh Search",
            "query": "React Intern",
            "location": "Remote",
            "interval_hours": 24,
            "enabled": True,
            "last_run_at": (now - timedelta(hours=2)).isoformat(),
        },
    ]

    with (
        patch.object(main, "get_db", return_value=db),
        patch("agent.tools.run_custom_search", return_value={"saved_count": 0}) as mock_search,
    ):
        ran = main.run_due_agent_search_schedules()

    assert ran == 1
    mock_search.assert_called_once()
    assert mock_search.call_args.kwargs["query"] == "Python Intern"
    assert db.storage["agent_search_schedules"][0]["last_run_at"] > (now - timedelta(minutes=1)).isoformat()
