import httpx
import pymupdf as fitz

from exam_radar import (
    _extract_pdf_bytes_safe,
    _fetch_pdf_text_safe,
    select_exam_queries_for_profile,
    MAX_PDF_BYTES,
)
from notifier import _build_telegram_payload
from bot_service import handle_bot_callback, handle_bot_command


def test_pdf_parser_caps_and_size_abort():
    doc = fitz.open()
    for i in range(1, 9):
        page = doc.new_page()
        page.insert_text((72, 72), f"OFFICIAL_CIRCULAR_PAGE_{i}")
    pdf_bytes = doc.tobytes()
    doc.close()

    extracted = _extract_pdf_bytes_safe(pdf_bytes, max_pages=6)
    assert "OFFICIAL_CIRCULAR_PAGE_1" in extracted
    assert "OFFICIAL_CIRCULAR_PAGE_6" in extracted
    assert "OFFICIAL_CIRCULAR_PAGE_7" not in extracted

    oversize_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, headers={"content-length": str(MAX_PDF_BYTES + 1024)}, content=b"%PDF-1.4...")
    )
    with httpx.Client(transport=oversize_transport) as client:
        assert _fetch_pdf_text_safe("https://isro.gov.in/huge.pdf", client=client) == ""

    big_chunk_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, content=b"x" * (MAX_PDF_BYTES + 500))
    )
    with httpx.Client(transport=big_chunk_transport) as client:
        assert _fetch_pdf_text_safe("https://isro.gov.in/stream_huge.pdf", client=client) == ""


def test_profile_driven_exam_queries():
    q_custom = select_exam_queries_for_profile({"target_exam_tracks": ["GATE", "TCS NQT"]})
    labels = [lbl for lbl, _ in q_custom]
    assert "GATE Official" in labels and "TCS NQT / CodeVita" in labels
    assert "ISRO ICRB" not in labels


def test_notifier_payload_has_applied_button():
    _, _, http_markup = _build_telegram_payload({
        "id": "opp-123",
        "title": "GATE 2027",
        "company": "IIT",
        "apply_url": "https://gate.ac.in",
        "match_score": 95,
    })
    cb_data_list = [b["callback_data"] for b in http_markup["inline_keyboard"][1]]
    assert cb_data_list == ["save:opp-123", "applied:opp-123", "dismiss:opp-123"]


def test_bot_callback_applied_and_search():
    class FakeResult:
        def __init__(self, data):
            self.data = data

    class FakeQuery:
        def __init__(self, table_name, store):
            self.table_name = table_name
            self.store = store
            self._update_payload = None
            self._filters = {}

        def select(self, *args):
            return self

        def update(self, payload):
            self._update_payload = payload
            return self

        def eq(self, col, val):
            self._filters[col] = val
            return self

        def in_(self, col, vals):
            self._filters[f"{col}__in"] = vals
            return self

        def order(self, *args, **kwargs):
            return self

        def limit(self, n):
            return self

        def execute(self):
            if self.table_name == "user_profiles":
                return FakeResult([{"user_id": "user-1"}])
            if self.table_name == "opportunities":
                if self._update_payload is not None:
                    for row in self.store:
                        if row["id"] == self._filters.get("id"):
                            row.update(self._update_payload)
                    return FakeResult(self.store)
                return FakeResult(list(self.store))
            return FakeResult([])

    class FakeDB:
        def __init__(self, store):
            self.store = store

        def table(self, name):
            return FakeQuery(name, self.store)

    mock_opps = [
        {"id": "1", "user_id": "user-1", "title": "Python SDE Intern", "company": "Amazon", "match_score": 95, "status": "INBOX", "tags": ["Python"], "apply_url": "https://amazon.jobs/1"},
        {"id": "2", "user_id": "user-1", "title": "GATE 2027", "company": "IIT", "match_score": 90, "status": "SAVED", "tags": ["GATE"], "apply_url": "https://gate.ac.in"},
    ]
    fake_db = FakeDB(mock_opps)
    toast, action_row = handle_bot_callback(fake_db, "applied:1", chat_id="1220500210")
    assert "Applied" in toast and mock_opps[0]["status"] == "APPLIED" and action_row is not None

    replies = handle_bot_command(fake_db, "/search gate", chat_id="1220500210")
    assert len(replies) == 2 and "GATE 2027" in replies[1]["text"]
