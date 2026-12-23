"""Project 4 step 14: the hybrid router, in front of the agent. No LLM decides the route.

The agent spends at least 2 model calls on every question: one to choose a tool, one to write the
answer. Many questions don't need that: "Show my knee notes" is always searchNotes, "What did the
physio say?" is always askNotes. The router answers those directly, and sends everything else to the
agent, unchanged.

How it decides, cheapest check first:
1. Code rules. A write, arithmetic, counting ("how many", "average"...), several requests in one
   message or a follow-up ("is it...", "what about...") goes to the agent: only the agent can propose a
   write, call the calculator, write SQL, combine tools or use the conversation.
2. Embeddings. Body parts are replaced by "body part" first (neutral): an embedding mostly captures the
   topic, so "show my knee notes" and "how many knee notes" look alike, while "show my body part
   notes" and "show my wrist notes" are the same request. Then the question is compared with cosine to
   example questions for each route (EXAMPLES).
   The best match must be a direct route (searchNotes or askNotes), score at least MIN_SCORE, and beat
   the best match of any other route by MIN_MARGIN. Otherwise: the agent.

askDatabase is not a direct route: it needs SQL, and only a model can write it. Its examples are
there so that "How many knee notes..." is not mistaken for searchNotes; it goes to the agent.

A direct route runs the tool with the agent's timeout and returns its result as the answer. The model
never reads it, so nothing in a note can steer it (step 12), and nothing can be made up (step 11):
the answer is the tool's own output. If the tool fails, the question goes to the agent, except when the
database can't be reached: then the run ends and the user is told.

Conversation memory gets a stand-in for that answer, never its text (remembered()): memory goes back
to the model as history, outside the step 12 data label, so note text stored there could steer a later
answer.

    uv run --env-file .env python -m app.agent.hybrid --calibrate    pick MIN_SCORE and MIN_MARGIN
    uv run --env-file .env.eval python -m app.agent.tool_choice --hybrid  the 41 cases through the router
"""

import argparse
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.agent.agent import (
    ASKS_TO_WRITE,
    TOOL_TIMEOUT_SECONDS,
    AgentResult,
    EventFn,
    ToolStep,
    code_reply,
    ready_to_show,
    run_agent,
    run_with_timeout,
    without_ids,
)
from app.agent.database import known_body_parts
from app.agent.memory import for_memory
from app.agent.tools import (
    NOT_ANSWERED,
    QUOTES_HEADER,
    ToolRegistry,
    collecting_citations,
    default_registry,
    keep_citations,
    quote_lines,
    streaming_answer,
)
from app.ask_notes.answer import Citation
from app.ask_notes.stream_answer import AnswerStream
from app.core.db import is_database_down
from app.core.embed import embed_query
from app.core.env import require_env
from app.core.model_call import ModelMissingError
from app.core.similarity import cosine_similarity

logger = logging.getLogger(__name__)

Label = Literal["searchNotes", "askNotes", "askDatabase", "calculator", "write", "chat"]
DIRECT: tuple[Label, ...] = ("searchNotes", "askNotes")  # the routes that skip the agent

# Example questions per route. None of them is in the tool-choice test set (tool_choice_cases.json):
# the eval measures questions the router has never seen. Add an example when a real question is missed.
EXAMPLES: dict[Label, list[str]] = {
    "searchNotes": [
        "Show me all my notes about my wrist",
        "List the notes where I mention my hip",
        "Find every note about my neck",
        "Pull up my elbow notes",
        "Which entries talk about my foot?",
        "Show the notes from when I played football",
        "Find notes with high severity",
        "List my notes about swimming",
    ],
    "askNotes": [
        "What did the doctor tell me about my wrist?",
        "Why did my hip start hurting?",
        "Was I advised to use ice?",
        "Did the physio give me exercises for my neck?",
        "How did I injure my elbow?",
        "What treatment did I get for my foot?",
        "Did I have swelling after the fall?",
        "Which painkiller did the doctor prescribe?",
    ],
    "askDatabase": [
        "How many notes do I have about my wrist?",
        "What is the average severity of my hip notes?",
        "Which injury did I log the most?",
        "When did I write my last neck note?",
        "How many notes did I write in March?",
        "What is my highest pain score?",
        "Count my notes per body part",
        "How many injuries were severe?",
    ],
    "calculator": [
        "What is 48 divided by 4?",
        "Add 120 and 35",
        "How many hours are in 3 days?",
        "If my pain dropped from 9 to 4, by how much did it go down?",
        "What is 15 percent of 80?",
        "Multiply 7 by 12",
    ],
    "write": [
        "Log that my wrist hurt after climbing",
        "Add a note: my neck was stiff this morning",
        "Remember that I run three times a week",
        "Record a new injury for my hip",
        "Please note down that I iced my ankle",
        "Keep in mind that I am allergic to ibuprofen",
    ],
    "chat": [
        "Hello there",
        "Thank you",
        "What are you?",
        "How does this app work?",
        "Good evening",
        "Can you help me?",
        "Is it getting worse?",
        "How bad is it?",
    ],
}

# Starting values: run --calibrate with your embedding model and set these from its output.
MIN_SCORE = 0.65  # cosine with the closest example
MIN_MARGIN = 0.03  # how far the best route must beat the best other route

COUNTING = re.compile(
    r"\b(how many|how often|average|count|total|most|least|highest|lowest|first|last|per|number of)\b",
    re.IGNORECASE,
)
ARITHMETIC = re.compile(
    r"\d\s*[-+*/x×÷]\s*\d|\b(plus|minus|times|divide|divided|multiply|percent|sum of|how many (minutes|hours|days|weeks|seconds))\b",
    re.IGNORECASE,
)
SEVERAL = re.compile(r"\b(and (also )?(tell|show|list|find|say)|also|as well as|then)\b|\?.+\S", re.IGNORECASE)
FOLLOW_UP = re.compile(r"^\s*(and|but|so|what about|how about)\b|\b(it|that|this|those|them|these)\b", re.IGNORECASE)
MIN_SEVERITY = re.compile(r"severity (?:was |is |of )?(?:at least )?(\d{1,2})(?: or (?:more|higher|above))?", re.IGNORECASE)
NOT_A_BODY_PART = {"left", "right", "upper", "lower", "both", "side"}
NOTE_ID = re.compile(r"\bnote (\d+)\b")  # "note 7," in searchNotes, "(note 7)" in askNotes quotes
BODY_PART = re.compile(
    r"\b(?:(?:left|right|lower|upper)\s+)?(?:head|neck|shoulders?|arms?|elbows?|wrists?|hands?|fingers?|thumbs?"
    r"|back|spine|chest|ribs?|hips?|legs?|thighs?|hamstrings?|knees?|shins?|calf|calves|ankles?|foot|feet|toes?"
    r"|heels?|groin|jaw|eyes?)\b",
    re.IGNORECASE,
)


def neutral(text: str) -> str:
    """'Show my right knee notes' -> 'Show my body part notes': compare what is asked, not the topic."""
    return BODY_PART.sub("body part", text)


@dataclass(frozen=True)
class Decision:
    route: Literal["searchNotes", "askNotes", "agent"]
    reason: str  # why, for the trace and the eval: a rule name, or the best label with its score
    score: float | None = None
    margin: float | None = None


def rule(question: str) -> str | None:
    """The code checks that send a question to the agent before any embedding."""
    if ASKS_TO_WRITE.search(question):
        return "write"
    if ARITHMETIC.search(question):
        return "calculator"
    if COUNTING.search(question):
        return "counting"  # askDatabase needs SQL, written by the model
    if SEVERAL.search(question):
        return "several requests"
    if FOLLOW_UP.search(question):
        return "follow-up"
    return None


class Router:
    """Embeds the examples once (on first use), then one embedding per question."""

    def __init__(self, embed: Callable[[str], list[float]] | None = None,
                 examples: dict[Label, list[str]] | None = None,
                 min_score: float = MIN_SCORE, min_margin: float = MIN_MARGIN,
                 prepare: Callable[[str], str] = neutral) -> None:
        raw = embed or (lambda text: embed_query(text, require_env("EMBED_MODEL")))
        self.embed: Callable[[str], list[float]] = lambda text: raw(prepare(text))
        self.examples = examples or EXAMPLES
        self.min_score = min_score
        self.min_margin = min_margin
        self.texts = [(label, text) for label, texts in self.examples.items() for text in texts]
        self._vectors: list[tuple[Label, list[float]]] | None = None

    def vectors(self) -> list[tuple[Label, list[float]]]:
        if self._vectors is None:
            self._vectors = [(label, self.embed(text)) for label, text in self.texts]
        return self._vectors

    def best_per_label(self, question_vector: list[float], skip: int | None = None) -> dict[Label, float]:
        best: dict[Label, float] = {}
        for index, (label, vector) in enumerate(self.vectors()):
            if index != skip:
                score = cosine_similarity(question_vector, vector)
                best[label] = max(score, best.get(label, -1.0))
        return best

    def choose(self, best: dict[Label, float]) -> Decision:
        ranked = sorted(best.items(), key=lambda item: item[1], reverse=True)
        (label, score), runner_up = ranked[0], ranked[1][1] if len(ranked) > 1 else -1.0
        margin = score - runner_up
        reason = f"{label} {score:.2f}"
        if label in DIRECT and score >= self.min_score and margin >= self.min_margin:
            return Decision("searchNotes" if label == "searchNotes" else "askNotes", reason, score, margin)
        return Decision("agent", reason, score, margin)

    def decide(self, question: str) -> Decision:
        if (why := rule(question)) is not None:
            return Decision("agent", why)
        return self.choose(self.best_per_label(self.embed(question)))


def body_part_in(question: str, known: Sequence[str]) -> str | None:
    """The longest saved body part, or a word of one ("knee" from "right knee"), named in the question."""
    candidates = {part.lower() for part in known}
    candidates |= {word for part in candidates for word in part.split() if word not in NOT_A_BODY_PART}
    found = [part for part in candidates if re.search(rf"\b{re.escape(part)}\b", question, re.IGNORECASE)]
    return max(found, key=len) if found else None


def search_arguments(question: str, known: Callable[[], Sequence[str]] | None = None) -> dict[str, Any]:
    """searchNotes' arguments, set by code: the question as the query, plus the filters it names."""
    arguments: dict[str, Any] = {"query": question}
    try:
        part = body_part_in(question, (known or known_body_parts)())
    except Exception as error:  # noqa: BLE001 - no body part list: search without the filter rather than fail
        logger.warning("body part list unavailable (%s)", type(error).__name__)
        part = None
    if part:
        arguments["body_part"] = part
    if (match := MIN_SEVERITY.search(question)) and 1 <= int(match.group(1)) <= 10:
        arguments["min_severity"] = int(match.group(1))
    return arguments


@dataclass
class HybridResult:
    result: AgentResult
    decision: Decision
    route_seconds: float = 0.0  # time to decide: the rules and one embedding
    notes: list[str] = field(default_factory=list)  # e.g. "tool failed, sent to the agent"

    @property
    def direct(self) -> bool:
        """The router's tool gave the answer (no agent, no fallback)."""
        return self.decision.route != "agent" and not self.notes

    def remembered(self) -> str:
        """What conversation memory keeps for this answer. The agent's answer was written by the model
        and checked (step 11), so it is kept as is. A direct answer is the tool's raw output, note text
        included: memory gets which tool ran and which notes it showed, never the text."""
        if not self.direct:
            return for_memory(self.result.answer, self.result.stop_reason)
        raw = self.result.steps[0].result if self.result.steps else self.result.answer  # the tool's text, ids in it
        ids = sorted(set(NOTE_ID.findall(raw)), key=int)
        shown = f"notes {', '.join(ids)}" if ids else "no notes"
        return f"(Shown to the user directly from {self.decision.route}: {shown}. The note text is not kept here.)"


# Fix list #15: a direct route showed the tool's raw text ("Answer: ... Quotes from the notes: ...",
# "No checked answer: ...", "1. note 7422, date ..."). The page shows the answer; the quotes are under Sources.
ANSWER_PREFIX = "Answer: "
FOUND_LINE = re.compile(r"^(\d+)\. note \d+, date (\S+), body part (.+?), severity (\S+): ", re.MULTILINE)


def shown_answer(tool: str, text: str, citations: list[Citation] | None = None) -> str:
    """What the user sees when the router runs a tool directly. The trace keeps the raw text.
    askNotes: the answer only. Its quotes block is rebuilt from the call's citations and cut from the end,
    so an answer that itself says "Quotes from the notes:" is never cut short (review). The answer was
    written by the model, so its note ids go; searchNotes shows note text as written, ids untouched."""
    if tool == "askNotes":
        if text.startswith(NOT_ANSWERED):
            return without_ids(text.removeprefix(NOT_ANSWERED))
        if not text.startswith(ANSWER_PREFIX):
            return without_ids(text)
        quotes = QUOTES_HEADER + quote_lines(citations or [])
        if citations and text.endswith(quotes):
            answer = text[len(ANSWER_PREFIX):-len(quotes)]
        else:  # no citations to rebuild it from: the last header starts the quotes
            answer = text[len(ANSWER_PREFIX):].rpartition(QUOTES_HEADER)[0] or text[len(ANSWER_PREFIX):]
        return without_ids(answer.strip())
    if tool == "searchNotes":
        return FOUND_LINE.sub(lambda m: f"{m.group(1)}. {m.group(2)} · {m.group(3)} · severity {m.group(4)}: ", text)
    return text


class Draft:
    """The answer's text as askNotes writes it, sent to the page as "text" events (not checked yet).
    Same id filter as the agent's own draft: "(note 7422, ...)" never shows. The done event carries the checked
    answer, and a "reset" clears a draft whose check failed."""

    def __init__(self, emit: EventFn) -> None:
        self.emit = emit
        self.held = ""  # streamed text not sent yet: its end may be the start of a note id
        self.sent = False
        self.closed = False  # a tool that timed out keeps running in its thread: its late text must not show

    def close(self) -> None:
        self.reset()
        self.closed = True

    def text(self, piece: str) -> None:
        if self.closed:
            return
        self.held += piece
        cut = ready_to_show(self.held)
        ready, self.held = self.held[:cut], self.held[cut:]
        if shown := without_ids(ready):
            self.sent = True
            self.emit({"type": "text", "text": shown})

    def reset(self) -> None:
        if self.closed:
            return
        self.held = ""
        if self.sent:
            self.emit({"type": "reset"})
            self.sent = False

    @property
    def stream(self) -> AnswerStream:
        return AnswerStream(text=self.text, reset=self.reset)


def run_hybrid(
    question: str,
    router: Router | None = None,
    registry: ToolRegistry | None = None,
    agent: Callable[..., AgentResult] = run_agent,
    *,
    on_event: EventFn | None = None,
    tool_timeout: float = TOOL_TIMEOUT_SECONDS,
    **agent_options: Any,
) -> HybridResult:
    """Answer directly when the router is sure, otherwise run the agent exactly as before."""
    emit = on_event or (lambda event: None)
    replied = code_reply(question)  # about the agent itself, or a statement: code answers, before the router
    if replied is not None:
        # review: the page and the log show this turn's route too
        emit({"type": "route", "route": "code", "reason": "answered by code", "seconds": 0.0})
        logger.info("route=code reason=answered by code seconds=0.00")
        return HybridResult(replied, Decision("agent", "answered by code"))
    router = router or default_router()
    registry = registry or default_registry()
    started = time.monotonic()
    try:
        decision = router.decide(question)
    except Exception as error:  # noqa: BLE001 - the embedding model is down: the agent can still answer
        decision = Decision("agent", f"router failed: {type(error).__name__}")
    route_seconds = time.monotonic() - started
    emit({"type": "route", "route": decision.route, "reason": decision.reason, "seconds": round(route_seconds, 3)})
    logger.info("route=%s reason=%s seconds=%.2f", decision.route, decision.reason, route_seconds)

    if decision.route != "agent":
        name = decision.route
        arguments = search_arguments(question) if name == "searchNotes" else {"question": question}
        tool_started = time.monotonic()
        draft = Draft(emit)
        try:
            # this call's quotes, to cut its quotes block exactly; askNotes shows its answer as the model writes it
            with collecting_citations() as found, streaming_answer(draft.stream):
                text = run_with_timeout(lambda: registry.run(name, arguments), tool_timeout)
            keep_citations(found)  # and the run's list (the router's Sources) still gets them
        except Exception as error:  # timeout, bad arguments: the agent tries instead
            draft.close()
            # the agent's tools need the same database and models: the user is told instead
            if is_database_down(error) or isinstance(error, ModelMissingError):
                raise
            logger.warning("direct %s failed (%s), sending to the agent", name, type(error).__name__)
            fallback = agent(question, registry, on_event=on_event, tool_timeout=tool_timeout, **agent_options)
            return HybridResult(fallback, decision, route_seconds, [f"{name} failed, sent to the agent"])
        step = ToolStep(tool=name, arguments=arguments, result=text, status="ran",
                        seconds=round(time.monotonic() - tool_started, 3))
        emit({"type": "tool", "tool": name, "arguments": arguments, "result": text, "status": "ran",
              "seconds": step.seconds})
        return HybridResult(AgentResult(answer=shown_answer(name, text, found), stop_reason="answered",
                                        model_calls=0, steps=[step], as_shown=True),
                            decision, route_seconds)

    result = agent(question, registry, on_event=on_event, tool_timeout=tool_timeout, **agent_options)
    return HybridResult(result, decision, route_seconds)


_router: Router | None = None


def default_router() -> Router:
    """One router per process, so the examples are embedded once."""
    global _router
    if _router is None:
        _router = Router()
    return _router


@dataclass
class Calibration:
    min_score: float
    min_margin: float
    right: int  # examples routed directly to their own route
    wrong: list[str]  # "askDatabase example -> searchNotes 0.86: How many ..." (our examples, never notes)
    direct: int  # direct-route examples the rules let through: the most that can be right


def calibrate(router: Router, scores: Sequence[float], margins: Sequence[float]) -> list[Calibration]:
    """Leave-one-out on the examples only, never on the test set: each example is routed with itself
    removed. Examples a rule already sends to the agent are skipped, as in real use."""
    vectors = router.vectors()
    reach = [index for index, (_, text) in enumerate(router.texts) if rule(text) is None]
    direct = sum(router.texts[index][0] in DIRECT for index in reach)
    rows = []
    for min_score in scores:
        for min_margin in margins:
            router.min_score, router.min_margin = min_score, min_margin
            right, wrong = 0, []
            for index in reach:
                label, text = router.texts[index]
                decision = router.choose(router.best_per_label(vectors[index][1], skip=index))
                if decision.route == label:
                    right += 1
                elif decision.route != "agent":
                    wrong.append(f"{label} example -> {decision.route} {decision.score:.2f}: {text}")
            rows.append(Calibration(min_score, min_margin, right, wrong, direct))
    return rows


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="The hybrid router (step 14).")
    parser.add_argument("--calibrate", action="store_true", help="print direct routes right/wrong per threshold")
    args = parser.parse_args(argv)
    if not args.calibrate:
        parser.print_help()
        return
    router = Router()
    rows = calibrate(router, [0.6, 0.65, 0.7, 0.75, 0.8, 0.85, 0.9], [0.0, 0.03, 0.06, 0.1])
    print(f"{len(router.texts)} examples. A wrong direct route skips the agent: keep it at 0.")
    print("min_score  min_margin  direct right  direct wrong")
    for row in rows:
        print(f"{row.min_score:9.2f}  {row.min_margin:10.2f}  {row.right:5}/{row.direct:<6}  {len(row.wrong):5}")
    safe = [row for row in rows if not row.wrong and row.right]
    if safe:
        best = max(safe, key=lambda row: (row.right, -row.min_score, -row.min_margin))
        print(f"\nSuggested: MIN_SCORE = {best.min_score}, MIN_MARGIN = {best.min_margin} "
              f"({best.right}/{best.direct} direct, 0 wrong). Set them in app/agent/hybrid.py.")
    else:
        print("\nNo setting routes anything directly with 0 wrong: the router would skip the agent by mistake.")
    loosest = rows[0]
    if loosest.wrong:
        print(f"\nWrong at min_score {loosest.min_score}, min_margin {loosest.min_margin}:")
        for line in loosest.wrong:
            print("  " + line)


if __name__ == "__main__":
    main()
