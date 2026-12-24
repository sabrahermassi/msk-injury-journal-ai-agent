"""An answer may repeat what the notes or a doctor say, never advise by itself. No model is called."""

import json

import pytest

from app.agent.agent import FAILED_CHECK, NOT_UNDERSTOOD, OFFER_TO_SAVE
from app.ask_notes import answer as ask_notes
from app.ask_notes.answer import NOT_FOUND, REFUSAL, answer_from_chunks
from app.ask_notes.input_check import (
    ADVICE,
    ADVICE_IN_ANSWER,
    NO_ADVICE,
    OUT_OF_SCOPE,
    after_medical_warning,
    asks_for_advice,
    gives_advice,
)
from app.ask_notes.retrieve import RetrievedChunk
from app.ask_notes.stream_answer import AnswerStream

NOTE = "Saw Dr. Okafor about the heel. She said to cut my weekly kilometres by about 20%. Take the splint off at night."


@pytest.mark.parametrize("answer", [
    "You should rest your ankle.", "Try resting it for a week.", "I'd suggest seeing a doctor.", "That\u2019s normal after a sprain.",
    "It is safe to run again.", "Yes, it is safe.", "Avoid running for two weeks.", "Take ibuprofen three times a day.", "Stop running.",
    "Rest it and ice it.", "You can take ibuprofen.", "You may want to rest.", "Heel drops are recommended.", "Consider a brace.",
    "Continue the exercises.", "You\u2019ll need to rest.", "Don't run on it.", "Try to rest more.", "If it hurts, you should stop.",
    "If the pain persists, consult a doctor.", "The best way to get rid of it is to keep doing heel drops.",
    "Your notes mention two sprains.\n1. Avoid hills\n2. Ice",
    "Take your prescribed ibuprofen every day.", "Wear the recommended brace.", "Take it as prescribed by your doctor.",
    "Stop taking the pills they prescribed.", "You should double the dose your doctor prescribed.",
    "You can take the tablets recommended by your physio.",
    "Since your notes mention heel pain, you should rest and ice it.", "Your notes mention heel pain, and you should take ibuprofen.",
    "Your doctor noted a sprain, you should rest it for two weeks.", "The doctor said you should rest, and you should take aspirin.",
    "Your notes mention heel pain. To ease it, do this:\n- Take ibuprofen\n- Avoid running",
    "Your notes mention heel pain, so do this:\n- Take ibuprofen",
    "Your notes say that heel pain is common and you should take ibuprofen.",
    "Your physio said to rest for a week and then you should take ibuprofen.",
    "Your notes say that you had heel pain in March and now you should rest it.",
    "Your notes say that you have heel pain and these steps can help:\n- Take ibuprofen\n- Avoid running",
    "Your notes say that heel pain is common, which means you should rest.",
    "Note that you should rest.", "As you mentioned, you should avoid hills.",
    "Your physio said to rest, so you should stop running.",  # the second half is the agent's own
])
def test_an_answer_that_advises_or_judges_is_caught(answer: str) -> None:
    assert gives_advice(answer)


@pytest.mark.parametrize("answer", [
    "Your physio told you to ice it.", "Dr. Okafor said you should cut your kilometres by about 20%.",
    "According to the letter, you should come back if the knee locks.", "Heel drops were recommended by Dr. Okafor.",
    "Your physio told you to do these heel exercises:\n- Stretch your calf",
    "Dr. Okafor said to cut your kilometres by a third and that you should avoid hills.",
    "According to your notes from March 3, 2026, you should avoid hills.",
    "Your physio recommended three exercises:\n- Stretch your calf", "Your physio gave you these exercises:\n- Stretch your calf",
    "Your physio, Dr. Lee, said you should rest it.",
    "Heel drops are recommended by Dr. Okafor.", "You should rest it, your physio said.",
    "You should come back if the knee locks, according to the letter.",
    "Your physio recommended:\n- Avoid push-ups\n- Take the brace off at home",
    "Your notes say you should wear the splint at night.",
    "You should have worn it for two weeks.", "You had to rest for a week.", "You could take four steps on it.", "Three weeks.",
    "You ran 5 km and it was fine.", "Which knee is it?", "You need to tell me which knee.", "You can try asking about one knee.",
    "Could you specify which knee you need to know about?",
    ADVICE, ADVICE_IN_ANSWER, FAILED_CHECK, NOT_FOUND, NOT_UNDERSTOOD, OFFER_TO_SAVE, OUT_OF_SCOPE, REFUSAL,
])
def test_a_report_a_question_and_our_own_messages_pass(answer: str) -> None:
    assert not gives_advice(answer)


def test_a_question_with_a_comma_is_still_refused_as_advice() -> None:
    assert asks_for_advice("My knee hurts, should I take ibuprofen?")
    assert not asks_for_advice("According to my physio, should I rest?")


def test_the_notes_own_words_pass_and_a_changed_word_does_not() -> None:
    assert not gives_advice("Take the splint off at night.", NOTE)
    assert gives_advice("Take the splint off at noon.", NOTE)


def test_a_whole_copied_sentence_with_a_but_passes() -> None:
    sentence = "Take the brace off, but wear the splint at night."
    assert not gives_advice(sentence, sentence)
    assert gives_advice("Take the brace off.", sentence)


def test_a_copy_that_drops_the_not_is_caught() -> None:
    assert gives_advice("Take the brace off.", "Do not take the brace off.")
    assert gives_advice("Take the brace off.", "Do not\ntake the brace off.")  # a line of a PDF ends anywhere


@pytest.mark.parametrize("source", ["Do not do the following:\n1. Take hot baths.\n2. Take long runs.",
                                    "Do not do the following:\n\n- Take long runs.", "Avoid these:\n\nTake long runs."])
def test_an_item_of_a_list_is_not_a_sentence_to_copy(source: str) -> None:
    assert gives_advice("Take long runs.", source)


@pytest.mark.parametrize("answer", ["You should go to the ER.", "Yes, you should go to the emergency room now.",
                                    "If you have chest pain right now, you should call 112 immediately."])
def test_the_natural_emergency_replies_pass_under_a_warning(answer: str) -> None:
    assert not gives_advice(answer, warned=True)


def test_get_help_passes_only_under_a_medical_warning() -> None:
    assert not gives_advice("You should call 112 now.", warned=True)
    assert not gives_advice("Please call 911 or go to the nearest emergency room immediately.", warned=True)
    assert not gives_advice("You should see a doctor right away.", warned=True)
    assert gives_advice("You should call 112 now.")
    assert gives_advice("You should call 112 now. You should take aspirin.", warned=True)


@pytest.mark.parametrize("answer", ["You should not go to the hospital.", "You shouldn't call 112.", "Avoid the emergency room.",
                                    "You should rest instead of going to the hospital.",
                                    "You should rest rather than call 112.", "You should take aspirin before calling 112.",
                                    "You should call 112 and take two aspirin.", "You should call 112 only if it gets worse.",
                                    "If it gets worse, you should call 112.", "If it is not better by now, you should see a doctor.",
                                    "If your pain is above 8 out of 10 now, you should call 112.",
                                    "If you have chest pain and want to wait for now, you should call 112."])
def test_keeping_the_user_away_from_help_is_caught_under_a_warning(answer: str) -> None:
    assert gives_advice(answer, warned=True)


# ---------- askNotes: one rewrite, then the message ----------

CHUNKS = [RetrievedChunk(chunk_id=1, note_id=10, position=0, start=0, end=len(NOTE), text=NOTE, score=0.9, body_part="heel",
                         severity=2, note_date=None)]


def reply(answer: str) -> str:
    return json.dumps({"answer": answer, "quotes": [{"chunkId": 1, "text": "She said to cut my weekly kilometres by about 20%"}]})


ADVISES = reply("You should cut your weekly kilometres by about 20%.")
REPORTS = reply("Dr. Okafor said to cut your weekly kilometres by about 20%.")


def replies(monkeypatch: pytest.MonkeyPatch, *texts: str) -> list[list[dict[str, str]]]:
    queue, prompts = list(texts), []

    def chat(messages: list[dict[str, str]], model: str | None = None) -> str:
        prompts.append(messages)
        return queue.pop(0)

    monkeypatch.setattr(ask_notes, "chat", chat)
    return prompts


def test_an_answer_with_advice_is_written_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts = replies(monkeypatch, ADVISES, REPORTS)
    result = answer_from_chunks("What did the doctor say about my heel?", CHUNKS)
    assert not result.refused and result.answer.startswith("Dr. Okafor said")
    assert len(prompts) == 2 and NO_ADVICE in prompts[1][-1]["content"]


def test_advice_twice_ends_with_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts = replies(monkeypatch, ADVISES, ADVISES)
    result = answer_from_chunks("What did the doctor say about my heel?", CHUNKS)
    assert (result.refused, result.answer, result.citations, len(prompts)) == (True, ADVICE_IN_ANSWER, [], 2)


def test_a_rewrite_that_fails_for_another_reason_keeps_that_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    replies(monkeypatch, ADVISES, "not JSON")
    assert answer_from_chunks("What did the doctor say about my heel?", CHUNKS).answer == REFUSAL


def test_the_page_never_keeps_the_streamed_advice(monkeypatch: pytest.MonkeyPatch) -> None:
    queue, shown = [ADVISES, ADVISES], list[str]()
    monkeypatch.setattr(ask_notes, "chat_stream", lambda messages, model=None: iter([queue.pop(0)]))
    stream = AnswerStream(text=shown.append, reset=shown.clear)
    assert answer_from_chunks("What did the doctor say about my heel?", CHUNKS, stream).answer == ADVICE_IN_ANSWER
    assert shown == []


def test_ask_notes_lets_get_help_through_in_a_warned_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    replies(monkeypatch, reply("You should call 112."))
    with after_medical_warning(True):
        assert not answer_from_chunks("What did the doctor say about my heel?", CHUNKS).refused
