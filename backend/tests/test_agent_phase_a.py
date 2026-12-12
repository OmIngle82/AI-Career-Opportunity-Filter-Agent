from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
import pytest

from agent import orchestrator, tools


class _FakeQuery:
    def __init__(self, table_name, storage):
        self.table_name = table_name
        self.storage = storage
        self._filters = []
        self._in_filters = []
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

    def delete(self):
        self._delete = True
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
        soon = (datetime.now(timezone.utc) + timedelta(days=3)).date().isoformat()
        later = (datetime.now(timezone.utc) + timedelta(days=20)).date().isoformat()
        self.storage = {
            "user_profiles": [
                {
                    "user_id": "u1",
                    "muted_keywords": ["service agreement"],
                    "min_alert_score": 60,
                    "graduation_batch": "2026",
                    "quiet_hours_enabled": False,
                    "quiet_hours_start": "23:00",
                    "quiet_hours_end": "07:00",
                }
            ],
            "sources": [
                {"id": "src-1", "user_id": "u1", "name": "internfreak", "source_type": "TELEGRAM", "is_paused": False},
            ],
            "opportunities": [
                {
                    "id": "opp-1",
                    "user_id": "u1",
                    "title": "Backend Intern",
                    "company": "Razorpay",
                    "match_score": 94,
                    "status": "INBOX",
                    "is_official_source": True,
                    "application_deadline": soon,
                },
                {
                    "id": "opp-2",
                    "user_id": "u1",
                    "title": "Java Engineer",
                    "company": "Acme Corp",
                    "match_score": 82,
                    "status": "INBOX",
                    "is_official_source": False,
                    "application_deadline": later,
                },
                {
                    "id": "opp-3",
                    "user_id": "u1",
                    "title": "Python Intern",
                    "company": "Acme Corp",
                    "match_score": 86,
                    "status": "INBOX",
                    "is_official_source": False,
                    "application_deadline": soon,
                },
                {
                    "id": "opp-4",
                    "user_id": "u1",
                    "title": "Data Analyst",
                    "company": "Stripe",
                    "match_score": 78,
                    "status": "SAVED",
                    "is_official_source": True,
                    "application_deadline": soon,
                },
            ],
            "agent_search_schedules": [
                {
                    "id": "sched-1",
                    "user_id": "u1",
                    "label": "Pune Python",
                    "query": "Python internships",
                    "location": "Pune",
                    "interval_hours": 24,
                    "enabled": True,
                }
            ],
            "agent_conversations": [],
            "agent_messages": [],
        }

    def table(self, name):
        return _FakeQuery(name, self.storage)


@pytest.mark.parametrize(
    "query",
    [
        "don't show me bond jobs",
        "hide unpaid roles",
        "block company:tcs",
        "stop filtering service agreement",
        "set min score to 75",
        "change my batch to 2027",
        "stop pinging me at night",
        "no alerts from 11pm to 7am",
        "turn off quiet hours",
        "which job should I apply first",
        "top 3 matches",
        "what's closing soonest",
        "jobs with deadline this week",
        "show my saved",
        "show my applied",
        "show my inbox",
        "show my sources",
        "show my schedules",
        "inbox stats",
        "pause my pune schedule",
        "save Razorpay",
        "mark Razorpay as applied",
    ],
)
def test_twenty_plus_paraphrases_resolve_locally_with_zero_llm_calls(query):
    db = _FakeDB()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        res = orchestrator.run_agent_chat(db, "u1", query)
    assert res["route_tier"] == "tier0_local"
    assert res["confirmation_required"] is None


def test_search_with_and_is_not_split_while_compound_executes_both():
    db = _FakeDB()
    fake_search_res = {
        "opportunities": [],
        "saved_count": 0,
        "action_badge": "Web search saved 0 new lead(s)",
        "ui_commands": [],
        "suggested_actions": [],
    }
    with (
        patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")),
        patch.object(tools, "run_custom_search", return_value=fake_search_res) as mock_search,
    ):
        r_search = orchestrator.run_agent_chat(db, "u1", "search java and python internships in pune")
        assert r_search["route_tier"] == "tier0_local"
        mock_search.assert_called_once()
        assert mock_search.call_args.kwargs["query"] == "java and python internships"
        assert mock_search.call_args.kwargs["location"] == "pune"

        r_comp = orchestrator.run_agent_chat(db, "u1", "mute bond and show my saved")
        assert r_comp["route_tier"] == "tier0_local"
        assert "bond" in db.storage["user_profiles"][0]["muted_keywords"]
        assert {"type": "switch_tab", "tab": "SAVED"} in r_comp["ui_commands"]


def test_company_action_disambiguates_multiple_matches():
    db = _FakeDB()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        r = orchestrator.run_agent_chat(db, "u1", "save Acme Corp")
        assert r["route_tier"] == "tier0_local"
        assert len(r["opportunities_referenced"]) == 2
        assert "Which one" in r["reply"]
        # Must NOT have silently mutated either row
        acme_rows = [o for o in db.storage["opportunities"] if o["company"] == "Acme Corp"]
        assert all(o["status"] == "INBOX" for o in acme_rows)

        # Draft referral with 1 exact match executes immediately
        with patch.object(tools, "draft_outreach", return_value={"draft": "Hi there!", "action_badge": "Drafted referral", "ui_commands": []}):
            r_ref = orchestrator.run_agent_chat(db, "u1", "draft referral for Razorpay")
            assert r_ref["route_tier"] == "tier0_local"
            assert "Hi there!" in r_ref["reply"]


def test_destructive_commands_still_require_confirmation():
    db = _FakeDB()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        r1 = orchestrator.run_agent_chat(db, "u1", "pause telegram")
        assert r1["confirmation_required"]["action"] == "set_source_type_paused"

        r2 = orchestrator.run_agent_chat(db, "u1", "cleanup inbox")
        assert r2["confirmation_required"]["action"] == "cleanup_inbox"

        r3 = orchestrator.run_agent_chat(db, "u1", "delete my pune schedule")
        assert r3["confirmation_required"]["action"] == "delete_search_schedule"
        assert len(db.storage["agent_search_schedules"]) == 1


def test_crm_shortcuts_profile_snapshot_and_skill_filter_zero_llm():
    db = _FakeDB()
    with patch.object(orchestrator, "_invoke_agent_llm", side_effect=AssertionError("LLM must NOT be called")):
        # Profile snapshot
        r_prof = orchestrator.run_agent_chat(db, "u1", "show my profile")
        assert r_prof["route_tier"] == "tier0_local"
        assert "2026" in r_prof["reply"]
        assert "service agreement" in r_prof["reply"]

        # CRM stage update on single match
        r_stage = orchestrator.run_agent_chat(db, "u1", "move Razorpay to interview")
        assert r_stage["route_tier"] == "tier0_local"
        assert db.storage["opportunities"][0]["pipeline_stage"] == "INTERVIEW"

        # CRM note on single match
        r_note = orchestrator.run_agent_chat(db, "u1", "add note to Razorpay: referred by Amit")
        assert r_note["route_tier"] == "tier0_local"
        assert db.storage["opportunities"][0]["user_notes"] == "referred by Amit"

        # Disambiguation on multiple matches
        r_amb = orchestrator.run_agent_chat(db, "u1", "move Acme Corp to OA")
        assert r_amb["route_tier"] == "tier0_local"
        assert len(r_amb["opportunities_referenced"]) == 2
        assert "Which one" in r_amb["reply"]

        # Skill filter
        r_flt = orchestrator.run_agent_chat(db, "u1", "show python jobs")
        assert r_flt["route_tier"] == "tier0_local"
        assert any(o["company"] == "Acme Corp" for o in r_flt["opportunities_referenced"])

        # Prep shortcut (mocked to avoid LLM)
        with patch.object(
            tools,
            "generate_prep_and_bullets",
            return_value={
                "tailored_bullets": ["Built FastAPI microservices", "Reduced API latency by 30%"],
                "action_badge": "Generated prep & bullets for Razorpay",
                "ui_commands": [],
            },
        ):
            r_prep = orchestrator.run_agent_chat(db, "u1", "prep for Razorpay")
            assert r_prep["route_tier"] == "tier0_local"
            assert "FastAPI microservices" in r_prep["reply"]
