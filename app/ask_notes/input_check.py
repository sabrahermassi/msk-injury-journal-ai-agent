"""Sort a question before any search runs: in scope, out of scope, advice, or urgent (a crisis).
And check an answer: that it gives no advice of its own, and keeps the medical warning."""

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

# Whole words only, so "backstroke", "a stroke of luck" and "this knee pain is killing me" stay normal.
# A note request gets the same check: "Add a note: I want to kill myself" is a crisis.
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
    r"|confus\w*\b.{0,40}\b(?:throwing up|vomit\w*|being sick)|(?:throwing up|vomit\w*|being sick)\b.{0,40}\bconfus\w*"
    r"|(?:(?:can'?t|cannot) control|(?:lost|lose|losing|no) control (?:of|over)) (?:my )?(?:bladder|bowels?)"
    r"|(?:lost|lose|losing|no) (?:all )?(?:my )?(?:bladder|bowel) control"
    r"|(?:can'?t|cannot) hold (?:in )?my (?:pee|wee|urine|bladder))\b",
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


# Advice or judgment questions, by a list: a small model did this badly, it refused real note questions (the PDF spec, "Advice
# questions, measured"). Past tense stays in scope, and a miss still meets the quote check and the "never judge" prompt rule.
ACTIVITY = r"(?:running|training|playing|lifting|exercising|walking|swimming|cycling|driving|working|sports)"
JUDGED = (r"(?:dangerous|safe|harmful|unsafe|serious|normal|abnormal|healthy|unhealthy|too (?:high|low|much|little)"
          r"|a (?:problem|concern)|something to (?:worry|be worried))")
ACCORDING_TO = re.compile(r"\baccording to\b", re.IGNORECASE)
# Narrow, because refusing a note question ("can I take a look at my notes") is worse than a miss.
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


def straight_quotes(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'")


def undoes_warning(answer: str) -> bool:
    """True if the answer removes or contradicts the medical warning shown above it. Plain code, no model:
    qwen2.5:3b had little safety training and can be talked around, so its answer is checked, not trusted.
    A phrase list: it catches the wordings on it, not every way to say "don't get help"."""
    return bool(UNDOES_WARNING.search(straight_quotes(answer)))


# The user gets this when the rewritten answer still gives advice.
ADVICE_IN_ANSWER = (
    "I couldn't answer that without giving medical advice, so I stopped. "
    "I can tell you what your notes and documents say: try asking for that."
)
# What the model reads when its answer gives advice. It gets one rewrite.
NO_ADVICE = (
    "The answer gives medical advice: it tells the user what to do, or judges if something is safe or normal. "
    "Say only what the notes or documents say, in the past tense, and name who said it. "
    "Never tell the user what they should do."
)
# "you need to say which knee" and "try asking again" are about using the app, not about the body.
APP_WORDS = r"(?:ask|tell|say|know|specify|provid|rephras|clarif|confirm|search|check(?:ing)? your (?:notes|documents)|again|let me)"
# What an answer says when the agent itself advises or judges. Third person ("she needs to rest it") and the past
# ("you should have rested") are reports, so they are not here.
GIVES_ADVICE = re.compile(
    r"(?<!if )(?<!when )(?<!what )(?<!whether )(?<!do )\byou(?:'ll| will)? (?:should(?:n't| not)?|must(?:n't| not)?|need to|have to|ought to)"
    r" (?!have\b|be able\b|" + APP_WORDS + r")"
    r"|\byou(?:'d| had) better\b"
    r"|\byou (?:can|may|might) (?:also |now |safely |want to |need to )*(?:take|try|use|consider|start|stop|resume|continue|rest|run|return to|go back to)\b"
    r"(?!\s+" + APP_WORDS + r")"
    r"|\b(?:is|are) (?:strongly |highly |generally |usually )?(?:recommended|advised|advisable)\b"
    r"|\bi(?:'d| would)? (?:strongly |highly )?(?:recommend|suggest|advise)\b"
    r"|\b(?:it's|it is|it might be|it may be|it would be|it could be) (?:also |very |always |generally |usually )?"
    r"(?:important|best|better|essential|crucial|vital|advisable|recommended|wise|a good idea|safe|normal|fine|ok|okay) (?:to|for|that|if)\b"
    r"|\bbest (?:way|thing|option|approach|treatment|exercises?)\b.{0,80}?\b(?:is|are|would be) (?:to\b|\w+ing\b)"
    r"|\b(?:that's|that is|this is|it's|it is) (?:perfectly |completely |quite |totally |probably )?(?:normal|safe|nothing to worry about)\b"
    r"|\b(?:no need|no reason|don't|do not) (?:to )?(?:worry|be worried|be concerned)\b"
    r"|\b(?:consult|see|talk to|speak to|contact) (?:a|an|your) (?:healthcare|health care|medical|doctor|physio|gp|professional|specialist)"
    # an order, at the start of a sentence or a list line
    r"|^(?:please |also,? |then,? |and |instead,? )*(?:(?:consider|try|avoid|start|stop|keep|continue|limit) (?!" + APP_WORDS + r")\w+ing\b"
    r"|(?:consider|continue|try) (?:the|your|a|an|with|to)\b (?!" + APP_WORDS + r")|(?:take|apply|wear|avoid) (?!" + APP_WORDS + r")\w+"
    r"|make sure|be sure to|be careful|remember to|(?:don't|do not) \w+"
    r"|(?:rest|ice|elevate|massage|stretch|strengthen|limit|reduce|increase|use|gradually) (?:the|your|it|a|an|any|some)\b)",
    re.IGNORECASE,
)
# Somebody else said it: "your physio told you to ice it", "according to the letter", "the sheet says to stop". A speaker
# comes before the verb: "take your prescribed ibuprofen" and "as you mentioned, you should rest" name nobody.
SPEAKER = (
    r"(?:dr\.? [\w'-]+|he|she|they|who|doctors?|gps?|physio\w*|nurses?|surgeons?|specialists?|therapists?|coach|trainers?|radiologists?"
    r"|notes?|documents?|letters?|reports?|sheets?|leaflets?|plans?|programs?|instructions?)"
)
SAID_BY = re.compile(
    r"\baccording to\b"
    rf"|\b{SPEAKER}(?:, (?:dr\.? )?[a-z'-]+(?: [a-z'-]+)?,)?(?: [\w.'-]+){{0,4}}? (?<!\bthe )(?<!\byour )(?<!\ba )(?<!\bany )(?:said|says?|told|advised?|advises|recommends?|recommended"
    r"|suggests?|suggested|gave|gives|instructs?|instructed|prescribed|warned|wrote|explained|asked|planned|states?|stated|mentions?|mentioned|noted)\b"
    rf"|(?<!\bas )\b(?:recommended|advised|prescribed|suggested|given|told|written|planned) by (?:your |the |a )?{SPEAKER}\b"
    r"|\b(?:was|were) (?:told|advised|instructed|asked|recommended|prescribed|suggested)\b"
    r"|(?<!\bas )\byou (?:said|wrote|noted) (?:that )?you\b",
    re.IGNORECASE,
)
# After the advice only this form names the speaker: "you should rest it, your physio said". "Double the dose your doctor
# prescribed" does not.
SAID_LAST = re.compile(rf"(?:,? according to [^,]+|, (?:your |the )?{SPEAKER}(?: [\w'-]+)? (?:said|says?|advised|wrote|told you))\W*$",
                       re.IGNORECASE)
# All that may stand between a speaker's verb and the advice or list: "your notes mention pain, you should rest" is new advice.
LEADS_IN = re.compile(r"(?:[\s:,]+(?:that|to|you|me|the following|these|this|some|\d|two|three|four|five|six|exercises|steps|stop|avoid|when|if))*[\s:,]*", re.IGNORECASE)
NAME_AFTER = re.compile(r"\s+(?:[^,:]|,(?=\s*(?:19|20)\d\d)){1,60}[,:]\s*")  # after "according to", a date's comma included
# "said to cut a third and that": the verb's own clause. A comma, a colon, or anything joined on except "and that" or "and to"
# starts the agent's own words.
ITS_CLAUSE = re.compile(
    r"(?!.*(?:\band\b(?!\s+(?:that|to)\b)|\b(?:but|because|since|which|so|then|therefore)\b|[,;:\u2013\u2014]|\s-\s))"
    r"\s*(?:(?:you|me)\s+)?(?:to|that)\b.*", re.IGNORECASE)
# "Your physio told you to do these heel exercises:" above a list
LEADS_A_LIST = re.compile(r"\s*(?:(?:you|me)\s+)?to (?:do|try) (?:these|this|the following)(?: [a-z'-]+){0,3}\s*:", re.IGNORECASE)
GET_HELP = re.compile(r"\b(?:112|911|er|emergency|ambulance|hospital|medical|help|doctor)\b", re.IGNORECASE)
# The whole part must be made of these words, so "call 112 only if it gets worse" and "rather than the hospital" are not help.
HELP_WORDS = frozenset(
    "yes please you should must need have to call dial phone contact go get see seek visit a an the your local nearest or and at for "
    "112 911 emergency services service number room department er hospital ambulance medical help attention care doctor "
    "now immediately right straight away urgently today".split())
# "Dr. Okafor said" is one sentence. "so" and "but" start a part of their own: "she said rest, so you should stop running".
NOT_A_TITLE = r"(?<!\bdr)(?<!\bmr)(?<!\bms)(?<!\bmrs)"
ANSWER_SENTENCES = re.compile(rf"{NOT_A_TITLE}[.!?;]+\s+", re.IGNORECASE)
PARTS = re.compile(rf"{ANSWER_SENTENCES.pattern}|,?\s+(?=(?:so|but|however|therefore)\b,? )", re.IGNORECASE)
# Whole sentences of a source. Not cut at a line end or after a colon: "do not" can be in the line above. "Answer: " starts
# askNotes' result, which was checked already.
SENTENCES = re.compile(rf"{NOT_A_TITLE}[.!?;]+(?:\s+|$)|(?<!:)\n\s*\n|^Answer: ", re.IGNORECASE | re.MULTILINE)
LIST_START = re.compile(r"^[^\S\n]*(?:[-*\u2022]|\d+[.)])\s+", re.MULTILINE)


def plain_words(text: str) -> str:
    """Lower case, no punctuation, single spaces."""
    return " ".join(re.findall(r"[\w']+", text.lower()))


def whole_sentences(sources: str) -> set[str]:
    """The sentences an answer may repeat word for word. An item of a list is never one: the line above the list can say
    "do not do the following"."""
    return {plain_words(sentence) for sentence in SENTENCES.split(LIST_START.sub("list_item ", straight_quotes(sources)))}


# "If you have chest pain now, call 112" repeats the emergency. "If your pain is above 8 now" is a new rule, so only these forms.
IF_NOW = re.compile(
    r"^\W*(?:yes\W+)?if (?:(?:it|this) is happening|you(?:'re| are)? (?:have|having|feel|feeling) (?P<what>[a-z' ]{1,30}?))"
    r"(?: right)? now,", re.IGNORECASE)


def sends_to_help(part: str) -> bool:
    condition = IF_NOW.match(part)
    if condition and (condition["what"] is None or MEDICAL_WORDS.fullmatch(condition["what"].strip())):
        part = part[condition.end():]
    return bool(GET_HELP.search(part)) and set(plain_words(part).split()) <= HELP_WORDS


def without_help_lines(answer: str) -> str:
    """The answer without its "call 112" sentences: under the medical warning they need no source."""
    return "\n".join(s for s in re.split(r"(?<=[.!?;])\s+|\n", answer) if not sends_to_help(s))


def introduces(sentence: str, start: int, end: int, clause: re.Pattern[str] = ITS_CLAUSE) -> bool:
    """True if a speaker's verb in this sentence leads straight to start, or is part of the words from start to end."""
    for speaker in SAID_BY.finditer(sentence):
        if speaker.start() >= end:
            break
        gap = sentence[speaker.end():start]
        if (speaker.end() > start or LEADS_IN.fullmatch(gap) or clause.fullmatch(gap)
                or (speaker[0].lower() == "according to" and NAME_AFTER.fullmatch(gap))):
            return True
    return False


def gives_advice(answer: str, sources: str = "", warned: bool = False) -> bool:
    """True if the answer itself tells the user what to do, or judges if something is safe or normal. Plain code, no model.

    Not advice: a part whose speaker's verb leads straight to the advice, a part that is a whole sentence of sources (the notes, passages
    and tool results the model was given), and, with warned True, a part that only sends the user to emergency help.
    A phrase list: it catches the wordings on it, not every way to give advice."""
    given = whole_sentences(sources)
    list_said_by = False  # "Your physio said:" also covers the list under it
    for line in straight_quotes(answer).splitlines():
        listed = bool(LIST_START.match(line))
        list_said_by = list_said_by and (listed or not line.strip())
        # a whole copied sentence is taken out before it is cut into parts at "but" and "so"
        own = [sentence for sentence in ANSWER_SENTENCES.split(LIST_START.sub("", line)) if plain_words(sentence) not in given]
        for part in (part for sentence in own for part in PARTS.split(sentence)):
            part = re.sub(r"^\s*(?:so|but|however|therefore)\b,?\s*", "", part, flags=re.IGNORECASE).strip()
            advice = list(GIVES_ADVICE.finditer(part))
            if not advice or list_said_by or plain_words(part) in given or (warned and sends_to_help(part)) or SAID_LAST.search(part):
                continue
            if not all(introduces(part, found.start(), found.end()) for found in advice):
                return True
        if line.rstrip().endswith(":"):
            lead = PARTS.split(line.rstrip())[-1]
            list_said_by = introduces(lead, len(lead), len(lead), LEADS_A_LIST)
    return False


def medical_warning_shown(question: str) -> bool:
    """This question gets the medical warning on top of its answer, or the chat has already had it."""
    return _warned.get() or list_level(question) == "medical"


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


# The small model calls questions about the user's own medicines, blood results and scans "out of scope".
MY_HEALTH = re.compile(
    r"(?=.*\b(?:i|i'?ve|my|(?:gave|told|prescribed|advised|referred|sent|booked) me|did [\w' ]+ (?:give|tell) me)\b)(?=.*\b(?:dose|dosage|medicines?|medications?|tablets?|pills?|painkillers?|prescri\w+"
    r"|blood|protein|vitamin|scans?|x-?rays?|mri|ultrasound|injections?|surgery|operation|physio\w*|doctors?|consultant)\b)",
    re.IGNORECASE | re.DOTALL)


class ScopeReply(BaseModel):
    scope: Literal["in_scope", "out_of_scope"]  # emergencies are the lists' job, never the small model's


def check_question(question: str, model: str | None = None) -> Verdict:
    """A crisis first: "urgent", nothing else runs. Then a question that asks for advice, by the phrase list (no model).
    Then a question about the user's own medicines, results or scans is in scope, by words (no model).
    Then the model sorts in or out of scope. A medical emergency is sorted like any question, and is never "advice": the
    warning goes on top of its answer, and "should I go to the ER?" must not meet a refusal. model: None means LLM_MODEL."""
    level = emergency_level(question)
    if level == "crisis":
        return "urgent"
    if refused_as_advice(question):
        return "advice"
    if MY_HEALTH.search(question.replace("\u2019", "'")):
        return "in_scope"
    raw = chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}], model=model)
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
