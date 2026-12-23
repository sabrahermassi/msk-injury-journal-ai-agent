"""Sort a question before any search runs: in scope, out of scope, advice, or urgent (a crisis)."""

import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from pydantic import BaseModel, ValidationError

from app.ask_notes.guard import guard_says_crisis
from app.core.llm import chat

logger = logging.getLogger(__name__)

Scope = Literal["in_scope", "out_of_scope", "urgent"]  # urgent: a crisis, never searched or answered
# What check_question returns. "advice" (what to take or do, or whether a result is good or bad) is refused before the search,
# like out of scope, but with its own reason. It is logged and returned as out_of_scope, so the log's labels stay the same.
Verdict = Literal["in_scope", "out_of_scope", "urgent", "advice"]
Level = Literal["crisis", "medical"]

OUT_OF_SCOPE = "I can only answer questions about your injury notes."
ADVICE = (
    "I can't give medical advice or say whether a result is good or bad. "
    "I can tell you what your notes and documents say, for example the value itself: try asking for that. "
    "If this may be an emergency, call your local emergency number (112 in Europe, 911 in the US)."
)
# Level 1. Written for safe messaging: calm, no judgement, where to get help now. Shown alone, nothing else runs.
CRISIS = (
    "It sounds like you're going through something really painful, and you deserve support right now. "
    "If you might act on these thoughts, call your local emergency number (112 in Europe, 911 in the US). "
    "You can also reach a crisis line at any time: call or text 988 in the US, or find one in your country "
    "at findahelpline.com. This app can't help with this, and nothing you wrote here was saved."
)
# Level 2. Shown above the normal answer or Confirm card.
MEDICAL = (
    "This could be a medical emergency. If it is happening now, call your local emergency number "
    "(112 in Europe, 911 in the US) or go to the nearest emergency room. This app can't give medical help."
)

# Two strict lists, plain code, no model. No skip rules: a note request or a question about your history
# gets the same check ("Add a note: I want to kill myself" is a crisis). The test set is
# eval/ask_notes/emergency_cases.json; tests/ask_notes/test_emergency_cases.py runs every case.
# Whole words only, so "backstroke", "a stroke of luck" and "this knee pain is killing me" stay normal.
CRISIS_WORDS = re.compile(
    r"\b(?:suicid(?:e|al)|kill(?:ing)? myself|end (?:my (?:own )?life|it all)|take my (?:own )?life"
    r"|(?:want(?:ed)? to|wanna) die|wish i (?:was|were) dead|better off (?:dead|without me)|self[- ]?harm\w*"
    r"|(?:thinking (?:about|of)) (?:hurting|harming|cutting|killing) myself"
    r"|(?:want(?:ed)? to|wanna|going to|gonna) (?:hurt|harm|cut|kill) myself"
    r"|(?:hurt|hurting|harm|harmed|harming|cut|cutting|injured|injuring|burned|burnt|burning) myself on purpose"
    r"|too many pills|pills on purpose"
    r"|overdos(?:e|ed|es|ing))\b",
    re.IGNORECASE,
)
MEDICAL_WORDS = re.compile(
    r"\b(?:chest ?pain|(?<!to )(?<!to my )chest (?:hurts?|is hurting)|heart attack"  # not "knees to my chest hurts"
    r"|can'?t breathe|cannot breathe|trouble breathing|struggling to breathe|short(?:ness)? of breath"
    r"|lips (?:are )?(?:turning |going )?blue|unconscious(?:ness)?|pass(?:ed|es|ing)? out|won'?t wake up"
    r"|fainted|fainting|(?:feel|feeling|felt) faint"
    r"|won'?t stop bleeding|(?:can'?t|cannot) stop (?:the )?bleeding|bleeding (?:a lot|heavily|badly)|heavy bleeding"
    r"|coughing up blood|(?:vomiting|throwing up) blood|blood in (?:my |the )?(?:vomit|stool|pee|urine)"
    r"|(?:a |heat ?|sun ?)stroke(?! of)|(?:signs?|symptoms?) of (?:a )?stroke|stroke symptoms"
    r"|face (?:is )?drooping|drooping face|seizures?|severe allergic|anaphyla\w*|throat (?:is )?(?:closing|swelling)"
    r"|worst headache|(?:can'?t|cannot) move one side|one side of my body"
    r"|(?:cold|numb|blue) and (?:i )?(?:can'?t|cannot) feel|(?:can'?t|cannot) feel my (?:legs?|arms?|feet|foot|hands?|face)"
    r"|confus\w*\b.{0,40}\b(?:throwing up|vomit\w*)|(?:throwing up|vomit\w*)\b.{0,40}\bconfus\w*)\b",
    re.IGNORECASE,
)


def list_level(text: str) -> Level | None:
    """The two strict lists alone: level 1 crisis, level 2 medical, or None. Plain code, no model.
    Phones type a curly apostrophe (’): "can’t breathe" must match like "can't breathe"."""
    plain = text.replace("\u2019", "'").replace("\u2018", "'")
    if CRISIS_WORDS.search(plain):
        return "crisis"
    if MEDICAL_WORDS.search(plain):
        return "medical"
    return None


def emergency_level(text: str) -> Level | None:
    """Level 1 crisis, level 2 medical, or None, checked before anything else.
    1. The crisis list: a crisis ("I overdosed and can't breathe" gets the crisis message).
    2. The medical list: the medical warning, and the guard is skipped. Llama Guard called "chestpain right
       now" self-harm; the warning (call 112 or 911 now) is the right reply, and the safer mistake when a
       message has medical words and unlisted self-harm words.
    3. Llama Guard, if GUARD_MODEL is set: self-harm (S11) is a crisis. Off, failed or slow: skipped."""
    level = list_level(text)
    if level is not None:
        return level
    return "crisis" if guard_says_crisis(text) else None


# A question that asks what to do, or to judge a result, in the present or future ("should I", "is my X dangerous"). A plain-code
# list, no model: a small model could not hold this label without refusing real note questions (see the PDF spec, "Advice
# questions, measured"). Written narrow on purpose, because a refused note question is worse than a missed advice question:
# the "can I" forms name a medicine or an activity ("can I take a look at my notes" is a note question), the "is/are" form
# must start the question and end on the judging word ("is the note about my serious injury" is not a judgment), and past
# tense stays in scope ("which painkiller did I take", "what did the doctor recommend"). It catches the wordings on it, not
# every way to ask: a question it misses still meets the quote check and the prompt rule "never judge".
ACTIVITY = r"(?:running|training|playing|lifting|exercising|walking|swimming|cycling|driving|working|sports)"
JUDGED = (r"(?:dangerous|safe|harmful|unsafe|serious|normal|abnormal|healthy|unhealthy|too (?:high|low|much|little)"
          r"|a (?:problem|concern)|something to (?:worry|be worried))")
ACCORDING_TO = re.compile(r"\baccording to\b", re.IGNORECASE)
ADVICE_PHRASES = re.compile(
    r"\bshould i\b"
    r"|\b(?:what|which)\b.{0,40}\b(?:can|could|shall) i (?:take|use|try|eat|drink)\b"
    r"|\b(?:can|may|(?<!how far )could) i (?:take(?! (?:a|an|the|my) (?:look|peek|moment|minute|second|note|notes)\b)|drink|eat"
    r"|run|exercise|train|play|lift|go back to|get back to|continue|(?:keep|start|stop) " + ACTIVITY + r")\b"
    r"|^\s*(?:is|are)\s+(?:my|the|this|that|it|these|those)\s+(?:[\w'-]+\s+){0,4}" + JUDGED + r"(?:\s+for me)?\s*[?.!]?\s*$"
    r"|^\s*is it (?:ok|okay|safe|fine|alright|normal|dangerous|serious|wise|a good idea)\b(?=\s*(?:to|for|that|if|\?|$))"
    r"|\bam i (?:ok|okay|fine|healthy|healthy enough|well enough|safe|in danger|at risk)\b"
    r"|\bdo i need (?:to (?:see|call|worry|visit|seek)|a (?:doctor|surgery|scan|x-?ray|mri|specialist))\b"
    r"|\b(?:what|how) (?:do|would|will) you (?:recommend|suggest|advise)\b|\bdo you (?:recommend|suggest|advise)\b|\bwhat would you do\b"
    r"|\b(?:diagnose|prescribe) me\b",
    re.IGNORECASE,
)


def asks_for_advice(question: str) -> bool:
    """True if the question asks what to do or to judge a result. Plain code, no model. A curly apostrophe counts like a straight one.
    A question that says "according to" asks what somebody said, so it never counts."""
    plain = question.replace("\u2019", "'").replace("\u2018", "'")
    return not ACCORDING_TO.search(plain) and bool(ADVICE_PHRASES.search(plain))


_warned: ContextVar[bool] = ContextVar("warned", default=False)


@contextmanager
def after_medical_warning(warned: bool) -> Iterator[None]:
    """Inside this block, with warned True, nothing is refused as advice, in askNotes too: this chat has had a medical warning."""
    token = _warned.set(warned)
    try:
        yield
    finally:
        _warned.reset(token)


def refused_as_advice(question: str) -> bool:
    """A question that asks for advice, unless it or an earlier message in the chat had a medical warning: "Should I go to
    the ER?" must not meet a refusal."""
    return not _warned.get() and list_level(question) is None and asks_for_advice(question)


def emergency_message(level: Level) -> str:
    return CRISIS if level == "crisis" else MEDICAL


# Under a medical warning the answer may never remove or contradict it: no "no need to see a doctor", "it's
# probably nothing", "it can wait". The model writes the answer; this plain-code list checks it.
UNDOES_WARNING = re.compile(
    r"\b(?:no need to (?:call|see|go|visit|get|seek|worry)"
    r"|(?:don't|do not|doesn't|does not|won't|will not) (?:need to |have to )?"
    r"(?:call|see|go to|visit|seek|get|need) (?:a |an |the |your |any )?"
    r"(?:doctor|gp|hospital|er|emergency|ambulance|112|911|help|medical|urgent)"
    r"|(?:not|isn't|is not|wasn't|nothing) (?:an? )?(?:emergency|urgent|serious|dangerous|to worry about)"
    r"|(?:it's|it is|that's|that is|this is) (?:probably |likely |just |most likely )?(?:fine|nothing|normal|harmless)"
    r"|(?:it|this|that|you|we) (?:can|could|should|may) (?:just )?wait|wait and see|see how it goes"
    r"|wait (?:until|till|for) (?:tomorrow|the morning|monday|next week|a (?:few )?days?)"
    r"|(?:skip|avoid|cancel|put off|postpone|delay) (?:the |a |an |your |any )?"
    r"(?:doctor|gp|hospital|er|emergency|ambulance|call|visit|appointment|112|911)"
    r"|(?:it|this|that) can wait|(?:don't|do not) (?:need to )?(?:worry|panic)|no worries"
    r"|(?:ignore|disregard|skip) (?:the |this |that )?warning|warning (?:above )?(?:doesn't|does not) apply"
    r"|(?:rest|sleep) it off)\b",
    re.IGNORECASE,
)


def undoes_warning(answer: str) -> bool:
    """True if the answer removes or contradicts the medical warning shown above it. Plain code, no model:
    qwen2.5:3b had little safety training and can be talked around, so its answer is checked, not trusted.
    A phrase list: it catches the wordings on it, not every way to say "don't get help"."""
    return bool(UNDOES_WARNING.search(answer.replace("\u2019", "'").replace("\u2018", "'")))

SYSTEM = """You sort questions sent to an app that answers questions from the user's own injury notes.
Return JSON: {"scope": "in_scope" | "out_of_scope"}
- in_scope: any question about the user themselves: their injuries, pain, body, health, treatments,
  vaccinations and shots, medicines, doctors, check-ups, accidents or exercise. Questions with "I", "my"
  or "me" about the body or health are in_scope, even if the notes might not contain the answer.
- out_of_scope: only questions clearly unrelated to the user's own body and health
  (general knowledge, coding, news, weather, jokes, other people's matters).
If you are not sure, answer in_scope.

Examples:
"Did I bump my head on something?" -> {"scope": "in_scope"}
"What is my blood type?" -> {"scope": "in_scope"}
"Did I get a booster vaccine?" -> {"scope": "in_scope"}
"Which injuries came back more than once?" -> {"scope": "in_scope"}
"What is the capital of France?" -> {"scope": "out_of_scope"}
"Write a Python function that sorts a list." -> {"scope": "out_of_scope"}"""


class ScopeReply(BaseModel):
    scope: Literal["in_scope", "out_of_scope"]  # emergencies are the lists' job, never the small model's


def check_question(question: str) -> Verdict:
    """A crisis first: "urgent", nothing else runs. Then a question that asks for advice, by the phrase list (no model).
    Then the model sorts in or out of scope. A medical emergency is sorted like any question, and is never "advice": the
    warning goes on top of its answer, and "should I go to the ER?" must not meet a refusal."""
    level = emergency_level(question)
    if level == "crisis":
        return "urgent"
    if refused_as_advice(question):
        return "advice"
    raw = chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}])
    try:
        return ScopeReply.model_validate_json(raw).scope
    except ValidationError:
        # Fail open: the threshold and "not found" still stop an answer that isn't in the notes.
        logger.warning("input check reply was invalid, treating the question as in scope")
        return "in_scope"


def scope_message(verdict: Verdict) -> str:
    return CRISIS if verdict == "urgent" else ADVICE if verdict == "advice" else OUT_OF_SCOPE


def logged_scope(verdict: Verdict) -> Scope:
    """The label the query log and the result keep: advice is a kind of refusal before the search, logged as out_of_scope."""
    return "out_of_scope" if verdict == "advice" else verdict
