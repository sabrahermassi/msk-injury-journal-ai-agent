"""PII redaction: names, emails and phone numbers become placeholders; ordinary medical text is left alone."""

import logging
import time
from collections.abc import Iterator

import pytest

from app.core import redact
from app.core.redact import redact as clean


@pytest.mark.parametrize("text, expected", [
    ("Email me at alex.sample@example.com please", "Email me at [EMAIL] please"),
    ("write to A_B+tag@mail.co.uk or c@d.io", "write to [EMAIL] or [EMAIL]"),
    ("a" * 64 + "@example.com", "[EMAIL]"),  # the longest part before the "@" that an address allows
    ("call 555-123-4567 today", "call [PHONE] today"),
    ("call (555) 123-4567 today", "call [PHONE] today"),
    ("my number is +44 20 7946 0958.", "my number is [PHONE]."),
    ("07911 123456", "[PHONE]"),
    ("555.123.4567", "[PHONE]"),
    ("+1 555 123 4567", "[PHONE]"),
    ("0612345678", "[PHONE]"),
])
def test_emails_and_phone_numbers_are_replaced(text: str, expected: str) -> None:
    assert clean(text) == expected


@pytest.mark.parametrize("text", [
    "Seen on 2024-03-12 and 12/03/2024 and 3.4.2025.",
    "Pain was 5/10, then 3 out of 10.",
    "Calf raises, 3 sets of 12 with 400 mg ibuprofen.",
    "Disc bulge at L4/L5, 120 degrees of flexion.",
    "C-reactive protein 8.2 mg/L 0.0 - 5.0 and vitamin D 41 nmol/L 50 - 125.",
    "Half marathon 1:52:40 after 21.1 km.",
    "Return in four weeks. Start physiotherapy twice a week.",
    "What was my C-reactive protein result in the blood panel?",
    "How is my Left Knee in March, and on Monday?",
    "document 12 saved with 40 chunks (created: True)",
    "body of 1048576 bytes refused",
    "started at 1734400000",
    "client 192.168.100.200 connected",
])
def test_ordinary_medical_text_is_left_alone(text: str) -> None:
    assert clean(text) == text


@pytest.mark.parametrize("text, expected", [
    ("What did Dr. Sarah Lee say about my hip?", "What did [NAME] say about my hip?"),
    ("Mr Okafor called", "[NAME] called"),
    ("Prof. Ines Marlow Brandt advised rest", "[NAME] advised rest"),
    ("My name is Alex Sample.", "My name is [NAME]."),
    ("I'm Alex and my knee hurts", "I'm [NAME] and my knee hurts"),
    ("what did my physio Ines say", "what did my physio [NAME] say"),
    ("Sarah Lee said no X-ray was needed", "[NAME] said no X-ray was needed"),
])
def test_names_are_replaced(text: str, expected: str) -> None:
    assert clean(text) == expected


def test_a_very_long_line_does_not_block_the_service() -> None:
    line = "a" * 64_000
    started = time.monotonic()
    assert clean(line) == line
    assert time.monotonic() - started < 1


def test_one_text_with_all_three_keeps_the_rest_of_the_sentence() -> None:
    assert clean("Ask Dr. Priya Venn (priya@clinic.org, 020 7946 0958) about my ankle") == (
        "Ask [NAME] ([EMAIL], [PHONE]) about my ankle")


@pytest.fixture
def log_redaction() -> Iterator[None]:
    original = logging.getLogRecordFactory()
    redact._installed = False
    redact.install_log_redaction()
    yield
    logging.setLogRecordFactory(original)
    redact._installed = False


def test_a_log_line_with_pii_is_written_redacted(log_redaction: None, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        logging.getLogger("x").warning("question: %s from %s", "Did Dr. Sarah Lee call 555-123-4567?", "a@b.com")
        logging.getLogger("uvicorn.access").info('GET /search?q=%s HTTP/1.1 %d', "alex.sample@example.com", 200)
    assert [r.getMessage() for r in caplog.records] == [
        "question: Did [NAME] call [PHONE]? from [EMAIL]",
        "GET /search?q=[EMAIL] HTTP/1.1 200",
    ]


def test_installing_twice_redacts_once(log_redaction: None, caplog: pytest.LogCaptureFixture) -> None:
    redact.install_log_redaction()
    with caplog.at_level(logging.INFO):
        logging.getLogger("x").info("plain %s", "a@b.com")
    assert [r.getMessage() for r in caplog.records] == ["plain [EMAIL]"]


def test_a_bad_format_string_leaves_the_record_as_it_is_so_logging_never_breaks_the_app(log_redaction: None) -> None:
    make = logging.getLogRecordFactory()
    record = make("x", logging.INFO, __file__, 1, "no placeholder here", ("extra argument",), None)
    assert record.msg == "no placeholder here" and record.args == ("extra argument",)


def test_the_arguments_stay_a_tuple_of_the_same_size_and_numbers_stay_numbers(log_redaction: None) -> None:
    make = logging.getLogRecordFactory()
    record = make("x", logging.INFO, __file__, 1, "%s asked %d times, %.1f s, ok=%s, %s", (
        "a@b.com", 3, 1.5, True, ValueError("call 555-123-4567")), None)
    assert isinstance(record.args, tuple) and len(record.args) == 5
    assert record.args[1:4] == (3, 1.5, True)
    assert record.getMessage() == "[EMAIL] asked 3 times, 1.5 s, ok=True, call [PHONE]"


def test_a_dict_argument_is_redacted_value_by_value(log_redaction: None) -> None:
    make = logging.getLogRecordFactory()
    record = make("x", logging.INFO, __file__, 1, "%(who)s count %(n)d", ({"who": "Dr. Sarah Lee", "n": 4},), None)
    assert record.getMessage() == "[NAME] count 4"


def test_uvicorns_access_log_still_formats_and_its_query_string_is_redacted(
    log_redaction: None, capsys: pytest.CaptureFixture[str]
) -> None:
    from uvicorn.logging import AccessFormatter

    handler = logging.StreamHandler()
    handler.setFormatter(AccessFormatter('%(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False))
    logger = logging.getLogger("test.uvicorn.access")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1:5000", "GET", "/search?q=alex@example.com", "1.1", 200)
    finally:
        logger.removeHandler(handler)
    err = capsys.readouterr().err
    assert 'GET /search?q=[EMAIL] HTTP/1.1" 200 OK' in err and "Logging error" not in err
