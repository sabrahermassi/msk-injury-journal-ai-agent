import json
from datetime import date
from pathlib import Path

import pytest

from app.ask_notes.retrieve import RetrievedChunk
from app.core.query_log import QueryTrace
from app.rag_evals.golden import GoldenCase
from app.rag_evals.judge import (
    JudgedCase,
    agreement,
    build_messages,
    judge,
    judge_case,
    summarize,
    write_hand_check,
)
from app.core.search_filters import SearchFilters

TEXT = "Saw Dr. Lambert about the ankle. She said no X-ray was needed because I could take four steps."
CHUNKS = [
    RetrievedChunk(
        chunk_id=7, note_id=6, position=0, start=0, end=len(TEXT), text=TEXT, score=0.9,
        body_part="ankle", severity=6, note_date=date(2026, 4, 6),
    )
]
CASE = GoldenCase.model_validate(
    {"id": "g001", "question": "Did I need an X-ray?", "kind": "keyword", "relevant": [{"note": "n06", "passage": "no X-ray"}]}
)
ANSWER = json.dumps({"found": True, "quotes": [{"chunkId": 1, "text": "She said no X-ray was needed"}], "answer": "No X-ray was needed."})


class Fixed:
    name = "fixed"

    def __init__(self, chunks: list[RetrievedChunk]) -> None:
        self.chunks = chunks

    def search(self, question: str, top_k: int, filters: SearchFilters | None = None) -> list[RetrievedChunk]:
        return self.chunks


def models(monkeypatch: pytest.MonkeyPatch, answer: str, verdict: str) -> None:
    """Fake answer model (Project 2) and fake judge."""
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda messages, model=None: answer)
    monkeypatch.setattr("app.rag_evals.judge.chat", lambda messages, model=None: verdict)


def reply(*supported: bool, relevant: bool = True) -> str:
    claims = [{"claim": f"claim {i}", "supported": s} for i, s in enumerate(supported)]
    return json.dumps({"claims": claims, "relevant": relevant})


def test_faithful_only_when_every_claim_is_supported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.rag_evals.judge.chat", lambda messages, model=None: reply(True, False))
    verdict = judge("q", CHUNKS, "No X-ray, and she ordered an MRI.")
    assert verdict is not None and (verdict.faithful, verdict.relevant) == (False, True)
    monkeypatch.setattr("app.rag_evals.judge.chat", lambda messages, model=None: reply(True, True))
    verdict = judge("q", CHUNKS, "No X-ray was needed.")
    assert verdict is not None and verdict.faithful


@pytest.mark.parametrize(
    "bad", ['{"faithful": "maybe"}', '{"claims": [], "relevant": true}', '{"claims": [{"claim": "x"}], "relevant": true}', "not json"]
)
def test_an_invalid_verdict_is_none(monkeypatch: pytest.MonkeyPatch, bad: str) -> None:
    monkeypatch.setattr("app.rag_evals.judge.chat", lambda messages, model=None: bad)
    assert judge("q", CHUNKS, "answer") is None


def test_the_judge_model_is_passed_on(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[str | None] = []

    def fake_chat(messages: list[dict[str, str]], model: str | None = None) -> str:
        used.append(model)
        return reply(True)

    monkeypatch.setattr("app.rag_evals.judge.chat", fake_chat)
    judge("q", CHUNKS, "answer", "qwen2.5:7b")
    judge("q", CHUNKS, "answer")
    assert used == ["qwen2.5:7b", None]


def test_the_judge_sees_question_passages_and_answer() -> None:
    user = build_messages("Did I need an X-ray?", CHUNKS, "No.")[1]["content"]
    assert "Question: Did I need an X-ray?" in user and "[1] Saw Dr. Lambert" in user and "Answer: No." in user


def test_an_answered_question_is_judged_and_logged(monkeypatch: pytest.MonkeyPatch, saved_traces: list[QueryTrace]) -> None:
    models(monkeypatch, ANSWER, reply(True))
    judged, result, _, _ = judge_case(CASE, Fixed(CHUNKS), "run-1", 5)
    assert judged == JudgedCase(case_id="g001", answered=True, faithful=True, relevant=True)
    assert result.answer == "No X-ray was needed."
    [trace] = saved_traces
    assert (trace.faithful, trace.answer_relevant, trace.outcome, trace.quote_check) == (True, True, "answered", "passed")


def test_a_refusal_is_not_judged_and_counts_as_not_relevant(monkeypatch: pytest.MonkeyPatch) -> None:
    models(monkeypatch, '{"found": false, "answer": "", "quotes": []}', "never asked")
    monkeypatch.setattr("app.rag_evals.judge.chat", lambda messages, model=None: pytest.fail("judge should not be called"))
    judged, _, _, _ = judge_case(CASE, Fixed(CHUNKS), "run-1", 5)
    assert judged == JudgedCase(case_id="g001", answered=False, faithful=None, relevant=False)


def test_no_chunks_means_no_model_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda messages, model=None: pytest.fail("model should not be called"))
    judged, _, _, _ = judge_case(CASE, Fixed([]), "run-1", 5)
    assert not judged.answered


def test_rates() -> None:
    cases = [
        JudgedCase(case_id="a", answered=True, faithful=True, relevant=True),
        JudgedCase(case_id="b", answered=True, faithful=False, relevant=True),
        JudgedCase(case_id="c", answered=False, faithful=None, relevant=False),
        JudgedCase(case_id="d", answered=True, faithful=None, relevant=None),  # the judge's reply was invalid
    ]
    summary = summarize("hybrid", "run-1", cases)
    assert (summary.questions, summary.answered) == (4, 3)
    assert summary.faithfulness == 0.5  # 1 of the 2 judged answers
    assert summary.answer_relevance == 0.5  # 2 of all 4 questions


def test_hand_check_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "hand_check.jsonl"
    write_hand_check([{"case_id": "g001", "judge_faithful": True, "judge_relevant": False}], path)
    row = json.loads(path.read_text(encoding="utf-8"))
    assert row["my_faithful"] is None  # waiting for you
    row["my_faithful"], row["my_relevant"] = True, True
    path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    assert agreement(path) == (1, 2)
