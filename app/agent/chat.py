"""Chat with the agent in the terminal, with memory. Output stays in your terminal; nothing is logged.

    uv run --env-file .env python -m app.agent.chat --user <email of your account>

Type a question and press Enter. /memory shows this chat's memory, /facts the long-term facts,
/forget <id> deletes a fact. An empty line, Ctrl+C or Ctrl+D quits.
When the agent wants to save a note, it shows the note and asks. Only "y" saves it.
If the save fails, "y" again retries with the same idempotency key, so it can never save twice.
"""

import argparse
import logging
import re
import time
from collections.abc import Callable
from functools import partial

import psycopg

from app.agent import facts
from app.ask_notes.input_check import MEDICAL, after_medical_warning, emergency_level, list_level
from app.agent.agent import AgentResult, PausedRun, PendingWrite, run_agent, still_waiting, without_ids
from app.agent.memory import CANCELLED, Memory, for_memory
from app.agent.tools import default_registry
from app.agent.writes import WriteResult, confirm_write
from app.core.accounts import terminal_user
from app.core.env import require_env
from app.core.db import DATABASE_DOWN, is_database_down
from app.core.model_call import ModelUnavailableError

logger = logging.getLogger(__name__)

Ask = Callable[[str, Memory], AgentResult]
Read = Callable[[str], str]
Confirm = Callable[[PendingWrite], WriteResult]
Resume = Callable[[str, PausedRun], AgentResult]
NOT_SAVED = "Not saved."
NOT_RUN = "Not run."  # a query the user cancelled (askDatabase)
LEFT_PENDING = "Not confirmed yet: the earlier save may still finish. It will not be saved twice."
FACT_ID = re.compile(r"[0-9]{1,18}")  # ASCII digits only, small enough for a BIGINT id


def recall(question: str, user_id: str) -> list[str]:
    """Long-term facts for this question. If recall fails, the chat goes on without them."""
    try:
        return [fact.text for fact in facts.recall_facts(question, require_env("EMBED_MODEL"), user_id)]
    except Exception as error:  # noqa: BLE001 - the chat goes on without long-term facts
        logger.warning("fact recall failed (%s): answering without long-term facts", type(error).__name__)
        return []


def ask(user_id: str, question: str, memory: Memory) -> AgentResult:
    return run_agent(question, default_registry(user_id), history=memory.context(recall(question, user_id)))


def resume(user_id: str, reply: str, paused: PausedRun) -> AgentResult:
    """The user answered a clarifying question: the paused run goes on with the reply."""
    return run_agent(reply, default_registry(user_id), resume=paused)


def confirm_for_user(user_id: str, pending: PendingWrite) -> WriteResult:
    return confirm_write(pending, default_registry(user_id))


def show_facts(user_id: str) -> None:
    saved = facts.list_facts(user_id)
    print("Long-term facts:", *([f"  {fact.id}. {fact.text}" for fact in saved] or ["  (none yet)"]), sep="\n")


def forget(argument: str, user_id: str) -> None:
    if not FACT_ID.fullmatch(argument):  # "²" passes isdigit() but int() rejects it
        print("Usage: /forget <id>, with an id from /facts")
    elif facts.forget_fact(int(argument), user_id):
        print(f"Forgot fact {argument}.")
    else:
        print(f"No fact {argument}.")


def run_command(command: Callable[[], None]) -> None:
    """/facts and /forget: if the database is down, say so and keep the chat (and its memory) going."""
    try:
        command()
    except Exception as error:  # noqa: BLE001 - the user is told, and the chat goes on
        print(f"That didn't work ({type(error).__name__}). Is the database running?")


def decide(pending: PendingWrite, read: Read, confirm: Confirm) -> str:
    """Ask the user about a proposed write. Every retry reuses the pending write's key."""
    waiting = False  # an earlier save with this key is still running
    prompt = "Save it? (y/n): " if pending.writes else "Run it? (y/n): "
    while read(prompt).strip().lower() in ("y", "yes"):
        try:
            result = confirm(pending)
        except Exception as error:  # noqa: BLE001 - the database or Ollama was down: nothing was saved, and the user is told
            print(f"Saving failed ({type(error).__name__}). Type y to try again, n to cancel.")
            continue
        if result.outcome != "still_running":
            return f"{result.message}\n{result.details}" if result.details else result.message
        waiting = True
        print(f"{result.message} Type y to check again.")  # keep the key: checking again can't save twice
    return LEFT_PENDING if waiting else NOT_SAVED if pending.writes else NOT_RUN


def chat_once(user_id: str, question: str, memory: Memory, ask_fn: Ask | None = None, read: Read = input,
              confirm: Confirm | None = None, paused: PausedRun | None = None,
              resume_fn: Resume | None = None) -> tuple[AgentResult, str]:
    """One turn: answer with the memory, ask before any write, then remember the exchange.
    paused: the agent asked a clarifying question last turn, so this message may answer it.
    A reply that is a new request, or comes too late, starts a fresh run instead."""
    ask_fn = ask_fn or partial(ask, user_id)
    confirm = confirm or partial(confirm_for_user, user_id)
    resume_fn = resume_fn or partial(resume, user_id)
    memory.warned |= list_level(question) == "medical"
    paused = still_waiting(paused, question)
    with after_medical_warning(memory.warned):
        result = resume_fn(question, paused) if paused is not None else ask_fn(question, memory)
    answer = result.answer
    if result.emergency == "crisis":
        # Not kept in memory: no summary model call now, and the words never reach a later question's history.
        return result, answer
    if result.emergency is None:
        result.emergency = emergency_level(question)  # medical: chat_loop printed the warning first
    kept = for_memory(answer, result.stop_reason)
    if result.pending is not None:
        print(f"Agent: {answer}")
        answer = decide(result.pending, read, confirm)
        kept = CANCELLED if answer in (NOT_SAVED, NOT_RUN) else answer
        # Written by code, from the rows: notes' text as written, so the id filter must not touch it
        result.as_shown = True
    memory.add(question, kept)
    return result, answer


def describe(memory: Memory) -> str:
    words = len(memory.summary.split())
    return f"memory: {len(memory.recent)} recent, {len(memory.said_earlier)} earlier lines, summary {words} words"


def run(user_id: str, read: Read = input, ask_fn: Ask | None = None, confirm: Confirm | None = None,
        resume_fn: Resume | None = None) -> None:
    try:
        chat_loop(user_id, read, ask_fn, confirm, resume_fn)
    except (KeyboardInterrupt, EOFError):  # Ctrl+C or Ctrl+D: quit quietly, like an empty line
        print()


def chat_loop(user_id: str, read: Read, ask_fn: Ask | None, confirm: Confirm | None, resume_fn: Resume | None = None) -> None:
    memory = Memory()
    paused: PausedRun | None = None  # the agent is waiting for the answer to its question
    print("Ask about your injury journal. /memory shows what I remember. Empty line to quit.")
    while True:
        question = read("\nYou: ").strip()
        if not question:
            return
        if question == "/memory":
            lines = [f"  - {line}" for line in memory.said_earlier] or ["  (none yet)"]
            print("You said earlier:", *lines, sep="\n")
            print(f"Summary: {memory.summary or '(none yet)'}")
            print(f"Recent messages: {len(memory.recent)}")
            continue
        if question == "/facts":
            run_command(lambda: show_facts(user_id))
            continue
        if question.startswith("/forget"):
            run_command(lambda: forget(question.removeprefix("/forget").strip(), user_id))
            continue
        started = time.monotonic()
        if emergency_level(question) == "medical":  # the warning first, then the normal answer
            print(f"Agent: {MEDICAL}")
        try:
            result, answer = chat_once(user_id, question, memory, ask_fn, read, confirm, paused, resume_fn)
        except ModelUnavailableError as error:  # keep the chat, its memory and any open question: retry works
            print(f"Agent: {error}")
            continue
        except psycopg.OperationalError as error:
            if not is_database_down(error):
                raise
            print(f"Agent: {DATABASE_DOWN}")
            continue
        paused = result.paused
        used = [step.tool for step in result.steps]
        if result.pending is not None:
            used.append(f"{result.pending.tool} (proposed)")
        tools = ", ".join(used) or "none"
        print(f"Agent: {answer if result.as_shown else without_ids(answer)}")
        print(f"[{result.stop_reason}, tools: {tools}, {time.monotonic() - started:.1f}s | {describe(memory)}]")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Chat with the agent in the terminal.")
    parser.add_argument("--user", metavar="EMAIL", help="the email of your account")
    run(terminal_user(parser.parse_args(argv).user, "--user"))


if __name__ == "__main__":
    main()
