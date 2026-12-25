from pathlib import Path

import pytest
from pydantic import BaseModel, ValidationError

from app.agent import tools
from app.agent.tools import (
    AddNoteArgs,
    CALCULATOR,
    NeedsConfirmationError,
    Tool,
    ToolRegistry,
    UnknownToolError,
    default_registry,
)
from app.ask_notes.ingest import IngestResult


def test_default_registry_has_the_seven_tools() -> None:
    names = ["addNote", "askDatabase", "askNotes", "askUser", "calculator", "rememberFact", "searchNotes"]
    assert default_registry("test-user").names() == names


def test_schema_is_in_the_format_ollama_expects() -> None:
    (schema,) = [s for s in default_registry("test-user").schemas() if s["function"]["name"] == "calculator"]
    assert schema["type"] == "function"
    function = schema["function"]
    assert function["name"] == "calculator"
    assert "arithmetic" in function["description"]
    params = function["parameters"]
    assert params["type"] == "object"
    assert set(params["required"]) == {"a", "op", "b"}
    assert params["properties"]["op"]["enum"] == ["+", "-", "*", "/"]


@pytest.mark.parametrize(
    ("a", "op", "b", "expected"),
    [
        (6, "+", 2, "8"),
        (6, "-", 2, "4"),
        (6, "*", 2, "12"),
        (7, "/", 2, "3.5"),
        (1234567, "+", 1, "1234568"),  # large number keeps every digit, no "1.23457e+06"
        (10, "/", 3, "3.3333333333333335"),  # non-terminating division keeps full precision
        (0.1, "+", 0.2, "0.30000000000000004"),  # the honest float answer, not rounded
        (-6, "*", 0, "0"),  # whole result has no ".0" and no "-0"
    ],
)
def test_calculator_does_exact_arithmetic(a: float, op: str, b: float, expected: str) -> None:
    assert default_registry("test-user").run("calculator", {"a": a, "op": op, "b": b}) == expected


def test_numbers_sent_as_text_are_converted() -> None:
    # small models often send "6" instead of 6; Pydantic converts it
    assert default_registry("test-user").run("calculator", {"a": "6", "op": "+", "b": "2"}) == "8"


def test_divide_by_zero_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="divide by zero"):
        default_registry("test-user").run("calculator", {"a": 1, "op": "/", "b": 0})


@pytest.mark.parametrize("bad_number", ["inf", "-inf", "nan", float("inf"), float("nan")])
def test_non_finite_numbers_are_rejected(bad_number: object) -> None:
    with pytest.raises(ValidationError):
        default_registry("test-user").run("calculator", {"a": bad_number, "op": "+", "b": 1})


def test_overflow_is_a_clear_error_not_inf() -> None:
    with pytest.raises(ValueError, match="too large"):
        default_registry("test-user").run("calculator", {"a": 1e308, "op": "*", "b": 10})


@pytest.mark.parametrize(
    "bad_args",
    [
        {"a": 1, "op": "^", "b": 2},  # operation not allowed
        {"a": 1, "op": "+"},  # missing argument
        {"a": "six", "op": "+", "b": 2},  # not a number
        {"a": 1, "op": "+", "b": 2, "c": 3},  # unknown argument
    ],
)
def test_bad_arguments_are_rejected_before_the_tool_runs(bad_args: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        default_registry("test-user").run("calculator", bad_args)


def test_unknown_tool_names_the_available_tools() -> None:
    with pytest.raises(UnknownToolError, match="calculator"):
        default_registry("test-user").run("delete_everything", {})


def test_the_same_name_cannot_be_registered_twice() -> None:
    registry = ToolRegistry("test-user")
    registry.register(CALCULATOR)
    with pytest.raises(ValueError, match="already registered"):
        registry.register(CALCULATOR)


def test_any_tool_can_be_registered() -> None:
    class EchoArgs(BaseModel):
        text: str

    registry = ToolRegistry("test-user")
    registry.register(Tool("echo", "Repeat the text.", EchoArgs, lambda args: args.text))
    assert registry.run("echo", {"text": "hi"}) == "hi"
    assert CALCULATOR.writes is False


def test_only_add_note_and_remember_fact_write() -> None:
    registry = default_registry("test-user")
    assert [name for name in registry.names() if registry.get(name).writes] == ["addNote", "rememberFact"]


def test_run_refuses_a_tool_that_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    saved: list[str] = []
    monkeypatch.setattr(tools, "ingest_note", lambda text, model: saved.append(text))
    with pytest.raises(NeedsConfirmationError):
        default_registry("test-user").run("addNote", {"text": "My knee hurts."})
    assert saved == []  # refused before anything ran


def test_check_validates_without_running() -> None:
    assert default_registry("test-user").check("addNote", {"text": "My knee hurts."}) == AddNoteArgs(text="My knee hurts.")
    for bad in ({"text": ""}, {"text": "   "}, {"text": "a\x00b"}, {"text": "x" * 20_001}, {"text": "ok", "extra": 1}):
        with pytest.raises(ValidationError):
            default_registry("test-user").check("addNote", bad)


@pytest.mark.parametrize(
    ("created", "chunks", "expected"),
    [
        (True, 3, "Saved your note."),
        (True, 1, "Saved your note."),
        (False, 3, "This note was already saved."),
    ],
)
def test_add_note_saves_with_ingest_after_confirmation(
    monkeypatch: pytest.MonkeyPatch, created: bool, chunks: int, expected: str
) -> None:
    calls: list[tuple[str, str]] = []

    def fake_ingest(text: str, embed_model: str, user_id: str) -> IngestResult:
        calls.append((text, embed_model))
        return IngestResult(note_id=42, chunks=chunks, created=created)

    monkeypatch.setattr(tools, "ingest_note", fake_ingest)
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    assert default_registry("test-user").run_confirmed("addNote", {"text": "My knee hurts."}) == expected
    assert calls == [("My knee hurts.", "nomic-embed-text")]


def test_remember_fact_checks_its_argument() -> None:
    for bad in ({"fact": ""}, {"fact": "  "}, {"fact": "x" * 301}, {"fact": "a\x00b"}, {"text": "I am right-handed."}):
        with pytest.raises(ValidationError):
            default_registry("test-user").check("rememberFact", bad)


@pytest.mark.parametrize(
    ("created", "expected"), [(True, "Remembered."), (False, "I already remember this.")]
)
def test_remember_fact_saves_after_confirmation(monkeypatch: pytest.MonkeyPatch, created: bool, expected: str) -> None:
    calls: list[tuple[str, str]] = []

    def fake_save(fact: str, embed_model: str, user_id: str) -> tuple[int, bool]:
        calls.append((fact, embed_model))
        return 7, created

    monkeypatch.setattr(tools, "save_fact", fake_save)
    monkeypatch.setenv("EMBED_MODEL", "nomic-embed-text")
    with pytest.raises(NeedsConfirmationError):
        default_registry("test-user").run("rememberFact", {"fact": "I am right-handed."})
    assert default_registry("test-user").run_confirmed("rememberFact", {"fact": "I am right-handed."}) == expected
    assert calls == [("I am right-handed.", "nomic-embed-text")]


def test_a_confirmed_query_gives_a_plain_answer_and_details(monkeypatch: pytest.MonkeyPatch) -> None:
    """After Run, a plain sentence, with the SQL and rows (no body part hint) folded under it."""
    from app.agent.agent import PendingWrite
    from app.agent.database import QueryResult
    from app.agent.writes import WriteResult, confirm_write

    sql = "SELECT count(*) FROM journal WHERE body_part ILIKE '%knee%'"
    monkeypatch.setattr(tools, "run_query", lambda query, user_id: QueryResult(query, ["count"], [(4,)], False))
    request = PendingWrite("askDatabase", {"sql": sql, "confidence": "low"}, "k", writes=False)
    assert confirm_write(request, default_registry("test-user")) == WriteResult("4 notes about knee.", "ran", f"SQL: {sql}\n1 row:\ncount\n4")


def test_ask_database_description_has_examples_that_are_not_golden_questions() -> None:
    """Experiment 2: ranking without empty values, busiest month, average, arithmetic in SQL."""
    from app.agent.tools import ask_database_tool

    ask_database = ask_database_tool("test-user")
    text = ask_database.description
    needed_in_text = ("body_part IS NOT NULL", "extract(month FROM note_date)", "avg(severity)", "max(severity) - 3",
                      "arithmetic in SQL", "(SELECT max(severity) FROM journal", "a date can have two notes")
    for needed in needed_in_text:
        assert needed in text
    golden = Path("eval/agent/golden.json").read_text(encoding="utf-8")
    for used in ("'%wrist%'", "'%elbow%'", "2020-03-01", "'2020-01-01'"):
        assert used not in golden  # an example must never be a golden question


def test_the_month_example_is_not_blocked_by_the_unasked_filter_check() -> None:
    """Experiment 3: the model copied the example, and the check refused 'YYYY-MM' six times in a row."""
    from app.agent.agent import unasked_filters
    from app.agent.tools import ask_database_tool

    ask_database = ask_database_tool("test-user")
    start = ask_database.description.index("Busiest month of a year: ") + len("Busiest month of a year: ")
    example = ask_database.description[start:ask_database.description.index(" LIMIT 1.", start) + len(" LIMIT 1")]
    assert example.startswith("SELECT extract(month FROM note_date)")
    assert unasked_filters(example, "In which month of 2020 did I write the most notes?") == []


@pytest.mark.parametrize(("typed", "meant"), [
    ("wen did my ankel start hurting", "wen did my ankle start hurting"),
    ("my sholder last night", "my shoulder last night"),
    ("does my waist hurt", "does my waist hurt"),
    ("what helped my knee", "what helped my knee"),
    ("should I rest after my worst run", "should I rest after my worst run"),
    ("did I write one thing about a black mark", "did I write one thing about a black mark"),
])
def test_a_misspelled_body_part_is_spelled_as_in_the_notes(typed: str, meant: str) -> None:
    from app.agent.tools import spelled

    assert spelled(typed, ["ankle", "right shoulder", "left forearm, wrist", "knee", "thigh", "lower back"]) == meant


@pytest.mark.parametrize(("question", "named"), [
    ("what helped my shoulder", ["shoulder"]),
    ("is my knee or my hip worse", ["hip", "knee"]),
    ("do my knees hurt after running", ["knee"]),
    ("when did I get back to running", []),
    ("when was I back to normal", []),
    ("what helped my shoulder and back", ["back", "shoulder"]),
    ("did my knee or back get worse", ["back", "knee"]),
    ("did I get back pain", ["back"]),
    ("what helped my lower back", ["back"]),
    ("what helped the left side", []),
])
def test_the_body_parts_a_question_names(question: str, named: list[str]) -> None:
    from app.agent.tools import parts_named

    assert parts_named(question, ["right shoulder", "left hip, front of knee", "lower back"]) == named


@pytest.mark.parametrize(("question", "saved", "named"), [
    ("what helped my knee and ankle", ["knees", "ankle"], ["ankle", "knee"]),
    ("what helped my knees", ["knees"], ["knees"]),
    ("what helped my foot", ["feet"], ["feet", "foot"]),
    ("are my feet better", ["left foot"], ["feet", "foot"]),
])
def test_a_part_saved_as_a_plural_is_still_named(question: str, saved: list[str], named: list[str]) -> None:
    from app.agent.tools import parts_named

    assert parts_named(question, saved) == named
