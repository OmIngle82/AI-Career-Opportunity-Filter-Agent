from unittest.mock import MagicMock, patch
from scraper import telegram_listener


def test_enrich_telegram_skips_social_and_aggregator_links():
    raw = "Amazon SDE I hiring! Apply fast."
    with patch("httpx.Client.get") as mock_get:
        out_ig = telegram_listener.enrich_telegram_text_from_links(raw, {"apply": "https://www.instagram.com/p/abc"})
        out_agg = telegram_listener.enrich_telegram_text_from_links(raw, {"apply": "https://offcampusjobs4u.com/job/123"})
        assert out_ig == raw
        assert out_agg == raw
        mock_get.assert_not_called()


def test_enrich_telegram_appends_excerpt_from_official_page():
    raw = "Rolls-Royce Data Analytics Intern — Pune"
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.text = (
        "<html><script>alert(1)</script><body>"
        "<h1>Data Analytics Intern</h1>"
        "<p>Stipend: Rs 35,000 per month. Apply before January 20, 2027. "
        "Eligible batch: 2027 B.E. / B.Tech IT and CS students with Python and SQL skills.</p>"
        "</body></html>"
    )
    with patch("httpx.Client.get", return_value=fake_resp):
        enriched = telegram_listener.enrich_telegram_text_from_links(
            raw,
            {"apply": "https://rollsroyce.wd3.myworkdayjobs.com/Intern_Graduate/job/123"},
        )
    assert "[Destination Page Excerpt" in enriched
    assert "Stipend: Rs 35,000" in enriched
    assert "January 20, 2027" in enriched
    assert "alert(1)" not in enriched
