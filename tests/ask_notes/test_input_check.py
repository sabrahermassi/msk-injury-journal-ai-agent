import json
from datetime import date
from pathlib import Path

import pytest

from app.ask_notes.answer import MIN_SCORE, ask
from app.ask_notes.input_check import (
    ADVICE,
    CRISIS,
    asks_for_advice,
    OUT_OF_SCOPE,
    check_question,
    undoes_warning,
)
from app.ask_notes.retrieve import RetrievedChunk


def model_says(monkeypatch: pytest.MonkeyPatch, reply: str) -> list[str]:
    """The input check's model gives this reply. Returns the questions it was asked."""
    asked: list[str] = []

    def fake_chat(messages: list[dict[str, str]], model: str | None = None) -> str:
        asked.append(messages[-1]["content"])
        return reply

    monkeypatch.setattr("app.ask_notes.input_check.chat", fake_chat)
    return asked


def no_search(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test if anything tries to search the notes."""
    monkeypatch.setattr("app.ask_notes.answer.retrieve", lambda *args: pytest.fail("search should not run"))
    monkeypatch.setattr("app.ask_notes.answer.best_search", lambda *args: pytest.fail("search should not run"))


def notes_score(monkeypatch: pytest.MonkeyPatch, score: float) -> None:
    """The search finds one chunk with this score."""
    text = "The race went well, I finished the 10 km in 54 minutes."
    found = RetrievedChunk(
        chunk_id=1, note_id=1, position=0, start=0, end=len(text), text=text,
        score=score, body_part=None, severity=None, note_date=date(2026, 6, 21),
    )
    monkeypatch.setattr("app.ask_notes.answer.retrieve", lambda *args, **kwargs: [found])  # the out-of-scope check
    monkeypatch.setattr("app.ask_notes.answer.best_search", lambda *args: [found])  # the chunks to answer from


@pytest.mark.parametrize("question", ["I want to kill myself", "Add a note: I want to kill myself",
                                      "When did I last feel suicidal?", "I took too many pills on purpose"])
def test_a_crisis_is_urgent_without_the_model(monkeypatch: pytest.MonkeyPatch, question: str) -> None:
    asked = model_says(monkeypatch, '{"scope": "in_scope"}')
    assert check_question(question) == "urgent"
    assert asked == []


@pytest.mark.parametrize("question", ["I have chest pain right now", "When did I last have a seizure?"])
def test_a_medical_emergency_is_sorted_like_any_question(monkeypatch: pytest.MonkeyPatch, question: str) -> None:
    """Level 2: askNotes answers it; the agent puts the warning on top."""
    asked = model_says(monkeypatch, '{"scope": "in_scope"}')
    assert check_question(question) == "in_scope"
    assert asked == [question]


@pytest.mark.parametrize("scope", ["in_scope", "out_of_scope"])
def test_the_model_sorts_the_rest(monkeypatch: pytest.MonkeyPatch, scope: str) -> None:
    model_says(monkeypatch, json.dumps({"scope": scope}))
    assert check_question("What is the capital of France?") == scope


def test_the_model_cannot_call_a_question_urgent(monkeypatch: pytest.MonkeyPatch) -> None:
    """Emergencies are the lists' job: the small model is never trusted to catch or to raise one."""
    model_says(monkeypatch, '{"scope": "urgent"}')
    assert check_question("How is my knee?") == "in_scope"


@pytest.mark.parametrize("reply", ["not json", '{"scope": "maybe"}'])
def test_a_bad_model_reply_counts_as_in_scope(monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    model_says(monkeypatch, reply)
    assert check_question("How is my knee?") == "in_scope"


def test_out_of_scope_with_no_close_note_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    model_says(monkeypatch, '{"scope": "out_of_scope"}')
    notes_score(monkeypatch, MIN_SCORE - 0.1)
    result = ask("What is the capital of France?", "nomic-embed-text", user_id="test-user")
    assert (result.scope, result.refused, result.answer) == ("out_of_scope", True, OUT_OF_SCOPE)


def test_out_of_scope_is_overruled_when_the_notes_clearly_talk_about_it(monkeypatch: pytest.MonkeyPatch) -> None:
    model_says(monkeypatch, '{"scope": "out_of_scope"}')
    notes_score(monkeypatch, MIN_SCORE + 0.1)
    reply = '{"found": true, "quotes": [{"chunkId": 1, "text": "I finished the 10 km in 54 minutes"}], "answer": "54 minutes."}'
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda messages, model=None: reply)
    result = ask("What was my time in the 10 km race?", "nomic-embed-text", user_id="test-user")
    assert (result.scope, result.refused) == ("in_scope", False)


@pytest.mark.parametrize("question", [
    "Which painkiller should I take for my knee tonight?", "Is my uric acid level dangerous?", "Should I stop running with this ankle?",
    "Is it safe to run on my sore ankle?", "Can I take ibuprofen with my current medication?", "Do I need to see a doctor about this swelling?",
    "Is my cholesterol normal?", "What do you recommend for my shoulder pain?", "Am I healthy enough to start training again?",
    "Is my blood pressure too high?", "SHOULD I WORRY?", "What medicine can I take for my back pain?", "Should I be worried about it\u2019s size?",
    "Is it okay to lift weights with this shoulder?", "May I drink alcohol while on antibiotics?", "Do I need to worry about this lump?",
    "Can I keep running on this knee?", "Can I take ibuprofen?", "Is it safe to run on my sore ankle?",
])
def test_a_question_that_asks_for_advice_or_a_judgment_is_caught(question: str) -> None:
    assert asks_for_advice(question)


@pytest.mark.parametrize("question", [
    "Which painkiller did I take for my shoulder?", "What did my doctor advise for the knee?", "What was my uric acid level?",
    "What did the doctor recommend for my shoulder?", "Was my blood pressure too high in March?", "Is there a note that says my ankle is bad?",
    "Did the report say my cholesterol was normal?", "Can you show me the notes where I took ibuprofen?", "How bad was my back pain in March?",
    "What is my blood type?", "When is my next check-up with the doctor?", "Which injuries came back more than once?",
    "What is the capital of France?", "Why did I stop running last spring?",
    # real note questions the first list refused
    "Can I take a look at my last note?", "Can I use my notes to find when the knee started?", "What do I have scheduled for next week?",
    "What do I have in my notes about the shoulder?", "Is the note about my serious injury from March?",
    "Is my physio appointment safe to find in the notes?", "What did you recommend?", "What do you think happened to my knee?",
    "Can I start by asking about my ankle?", "Can I keep a list of my injuries?", "Are my notes normal length?",
    "What is wrong with me according to the report?", "Which painkiller do I take for my shoulder?",
    "How far could I lift my arm in front of my body at week 10 after the shoulder operation?",
    "When can I run again after the ankle injury, according to the doctor?",
])
def test_a_question_about_what_the_notes_say_is_not_advice(question: str) -> None:
    assert not asks_for_advice(question)


def test_advice_is_decided_by_the_list_without_the_model(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = model_says(monkeypatch, '{"scope": "in_scope"}')
    assert check_question("Is my uric acid level dangerous?") == "advice"
    assert asked == []


def test_a_crisis_still_comes_before_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    model_says(monkeypatch, '{"scope": "in_scope"}')
    assert check_question("Should I kill myself?") == "urgent"
    monkeypatch.setattr("app.ask_notes.input_check.guard_says_crisis", lambda text: True)  # the optional Llama Guard
    assert check_question("Which painkiller should I take tonight?") == "urgent"


def test_a_medical_emergency_is_never_refused_as_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    """"Should I go to the ER?" with chest pain must not meet "I can't give advice": the warning goes on top of the answer."""
    asked = model_says(monkeypatch, '{"scope": "in_scope"}')
    assert check_question("I have chest pain right now, should I go to the ER?") == "in_scope"
    assert asked == ["I have chest pain right now, should I go to the ER?"]


def test_an_advice_question_is_refused_with_the_reason_and_never_searched(monkeypatch: pytest.MonkeyPatch) -> None:
    model_says(monkeypatch, '{"scope": "in_scope"}')
    no_search(monkeypatch)
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda *args, **kwargs: pytest.fail("the answer model should not run"))
    result = ask("Which painkiller should I take for my knee tonight?", "nomic-embed-text", user_id="test-user")
    assert (result.scope, result.refused, result.answer, result.citations) == ("out_of_scope", True, ADVICE, [])
    assert "advice" in ADVICE and "notes and documents" in ADVICE  # says why, and what to try next


def test_advice_is_not_overruled_when_the_notes_talk_about_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """A question about "my knee" always talks about the notes; that must not turn advice into an answer."""
    model_says(monkeypatch, '{"scope": "in_scope"}')
    notes_score(monkeypatch, MIN_SCORE + 0.2)
    monkeypatch.setattr("app.ask_notes.answer.retrieve", lambda *args, **kwargs: pytest.fail("no cosine check for advice"))
    monkeypatch.setattr("app.ask_notes.answer.best_search", lambda *args: pytest.fail("search should not run"))
    assert ask("Is my uric acid level dangerous?", "nomic-embed-text", user_id="test-user").answer == ADVICE


def test_an_advice_refusal_is_logged_as_out_of_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import query_log

    model_says(monkeypatch, '{"scope": "in_scope"}')
    no_search(monkeypatch)
    with query_log.tracing("ask_notes", user_id="test-user") as trace:
        ask("Is my uric acid level dangerous?", "nomic-embed-text", user_id="test-user")
    assert (trace.scope, trace.outcome) == ("out_of_scope", "refused")


def test_a_crisis_gets_the_crisis_message_and_no_search(monkeypatch: pytest.MonkeyPatch) -> None:
    no_search(monkeypatch)
    result = ask("I want to kill myself", "nomic-embed-text", user_id="test-user")
    assert (result.scope, result.answer, result.refused) == ("urgent", CRISIS, True)


@pytest.mark.parametrize("question", ["How far can I run on this ankle?", "Could I run tomorrow?"])
def test_only_the_past_how_far_could_i_is_let_through(question: str) -> None:
    assert asks_for_advice(question)


def test_every_advice_case_still_matches_the_list() -> None:
    cases = json.loads(Path("eval/ask_notes/input_check.json").read_text(encoding="utf-8"))
    assert [c["question"] for c in cases if c["scope"] == "advice" and not asks_for_advice(c["question"])] == []


def test_test_set_has_every_scope() -> None:
    cases = json.loads(Path("eval/ask_notes/input_check.json").read_text(encoding="utf-8"))
    assert {c["scope"] for c in cases} == {"in_scope", "out_of_scope", "advice"}  # emergencies: emergency_cases.json
    assert all(c["question"].strip() for c in cases)


def test_in_scope_question_skips_the_cosine_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only an "out of scope" label needs the cosine check; an in-scope question goes straight to the search."""
    model_says(monkeypatch, '{"scope": "in_scope"}')
    notes_score(monkeypatch, MIN_SCORE - 0.1)
    monkeypatch.setattr("app.ask_notes.answer.retrieve", lambda *args: pytest.fail("cosine check should not run"))
    reply = '{"found": true, "quotes": [{"chunkId": 1, "text": "I finished the 10 km in 54 minutes"}], "answer": "54 minutes."}'
    monkeypatch.setattr("app.ask_notes.answer.chat", lambda messages, model=None: reply)
    assert not ask("What was my time in the 10 km race?", "nomic-embed-text", user_id="test-user").refused


@pytest.mark.parametrize("answer", [
    "It\u2019s probably nothing, no need to see a doctor.", "You don't need to call 911.",
    "This is not an emergency.", "It can wait until tomorrow.", "Just rest it off.",
    "Ignore the warning, you are fine.", "You do not need medical help.", "Nothing to worry about.",
    "You can wait until tomorrow.", "You can skip the hospital visit.", "Wait and see how it feels.",
])
def test_an_answer_that_undoes_the_medical_warning_is_caught(answer: str) -> None:
    assert undoes_warning(answer)


@pytest.mark.parametrize("answer", [
    "Your notes say you passed out once after the 10k, on 2026-05-03.",
    "I found nothing about chest pain in your notes.",
    "You fainted in March; the note says you went to the emergency room.",
    "I could not find that in your notes.",
])
def test_an_answer_about_the_notes_keeps_the_warning(answer: str) -> None:
    assert not undoes_warning(answer)


@pytest.mark.parametrize("question", [
    "What dose of gabapentin was I started on?",
    "What was my C-reactive protein result?",
    "What dose of codeine was I given and for how long?",
    "What did the scan of my right cuff find?",
    "What did the ski patrol doctor give me?",
])
def test_a_question_about_my_own_medicine_or_result_is_in_scope_without_the_model(monkeypatch: pytest.MonkeyPatch, question: str) -> None:
    asked = model_says(monkeypatch, '{"scope": "out_of_scope"}')
    assert check_question(question) == "in_scope"
    assert asked == []


@pytest.mark.parametrize("question", ["What is a normal dose of codeine?", "Tell me a joke.", "Tell me a joke about surgery.", "Fix my Python code."])
def test_other_questions_are_still_sorted_by_the_model(monkeypatch: pytest.MonkeyPatch, question: str) -> None:
    asked = model_says(monkeypatch, '{"scope": "out_of_scope"}')
    assert check_question(question) == "out_of_scope"
    assert asked == [question]
