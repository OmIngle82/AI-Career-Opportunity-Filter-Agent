import json
from unittest.mock import MagicMock, patch
import httpx

import services


def test_openrouter_text_fallback_when_gemini_and_groq_fail(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gem")
    monkeypatch.setenv("GROQ_API_KEY", "fake-groq")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-or-key")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": "Hi team, I built a FastAPI pipeline and would love to connect!"}}]
    }

    with patch("services.ChatGoogleGenerativeAI", side_effect=RuntimeError("Gemini 429")), \
         patch("services.ChatGroq", side_effect=RuntimeError("Groq 429")), \
         patch("services.httpx.post", return_value=mock_resp) as mock_post:
        out = services.generate_cold_outreach(
            {"title": "Backend Intern", "company": "Postman", "pros": ["Python"]},
            {"raw_resume_text": "Om Ingle\nPython, FastAPI"},
            tone="linkedin_dm",
        )
        assert "FastAPI pipeline" in out
        assert mock_post.call_count == 1
        assert "openrouter.ai/api/v1/chat/completions" in mock_post.call_args[0][0]


def test_openrouter_structured_fallback_for_evaluation(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gem")
    monkeypatch.setenv("GROQ_API_KEY", "fake-groq")
    monkeypatch.setenv("OPENROUTER_API_KEY", "fake-or-key")

    fake_eval_payload = {
        "jobs": [
            {
                "title": "Python Intern",
                "company": "Razorpay",
                "description": "Backend internship",
                "category": "Internship",
                "tags": ["Python", "FastAPI"],
                "apply_url": "https://boards.greenhouse.io/razorpay/jobs/1",
                "match_score": 85,
                "schedule_conflict": False,
                "schedule_conflict_reason": "",
                "legitimacy_score": 95,
                "fraud_risk_score": 0,
                "credibility_flags": [],
                "pros": ["Python match"],
                "cons": [],
            }
        ]
    }
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": f"```json\n{json.dumps(fake_eval_payload)}\n```"}}]
    }

    mock_llm = MagicMock()
    mock_llm.with_structured_output.return_value.invoke.side_effect = RuntimeError("429 Rate Limit")

    with patch("services.ChatGoogleGenerativeAI", return_value=mock_llm), \
         patch("services.ChatGroq", return_value=mock_llm), \
         patch("services.httpx.post", return_value=mock_resp):
        res = services.extract_and_evaluate_opportunities(
            raw_text="Razorpay hiring Python Intern",
            link_dict='{"Apply": "https://boards.greenhouse.io/razorpay/jobs/1"}',
            profile={"user_id": "u1", "raw_resume_text": "Python FastAPI"},
            schedule=[],
            source_url="https://boards.greenhouse.io/razorpay",
            source_name="Razorpay",
        )
        assert len(res) == 1
        assert res[0].title == "Python Intern"
        assert res[0].match_score == 85
