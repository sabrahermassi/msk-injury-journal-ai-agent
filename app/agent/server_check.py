"""The server test of Project 4.2: is a server fast enough, and big enough, for the real models?

It loads the made-up notes and fake PDFs, times each PDF read, asks 100 simple questions one at a time through
the same code the web page uses, and reports memory, answer times and database connections. It passes when at
least 95 of the 100 finish within 15 seconds, every good PDF was read and the crisis guard always answered.
docs/redesign/server-test.md is the setup guide.

It only runs on a database whose name ends in _eval. The results file holds ids and numbers only.

    uv run --env-file .env.eval python -m app.agent.server_check
    uv run --env-file .env.eval python -m app.agent.server_check --connections-only
"""

import argparse
import json
import os
import platform
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
from pydantic import BaseModel

from app.agent.agent import PendingWrite
from app.agent.golden_run import (
    AGENT_USER,
    GOLDEN_PATH,
    SIMPLE_TYPES,
    GoldenCase,
    Row,
    load_golden,
    load_notes,
    new_run_id,
    percentile,
    run_case,
    run_query,
    warm_up,
)
from app.agent.writes import WriteResult
from app.ask_notes import guard
from app.ask_notes import ingest_document as ingest
from app.ask_notes.evaluation.pdf_golden_run import FOLDER, GOLDEN, load_questions
from app.ask_notes.pdf_check import PdfRefused
from app.core.database_guard import require_eval_database
from app.core.db import connect
from app.core.env import require_env
from app.core.run_record import run_record

QUESTIONS = 100
LIMIT_MS = 15_000
NEEDED = 95
RESULTS_DIR = Path("eval/redesign/results")
PDF_QUESTION_FILES = (GOLDEN, FOLDER / "golden-2.json")
BROKEN_RUNS = ("error", "time_budget", "max_steps", "empty_reply", "failed_check")  # the user got no answer, however fast
# A scan, a locked file and one over the page limit. Any other refusal means the server could not read a good PDF.
EXPECTED_REFUSALS = {("12-scanned.pdf", "no_text"), ("14-password-protected.pdf", "unreadable"),
                     ("15-over-page-limit.pdf", "too_many_pages")}
# Named here, so a good PDF missing from the folder fails the test.
GOOD_PDFS = frozenset(f"{stem}.pdf" for stem in (
    "01-knee-consultation", "02-shoulder-letter", "03-lab-results", "04-physio-ankle-caps", "05-mri-lumbar",
    "06-discharge-wrist-table", "07-neck-two-columns", "08-achilles-hyphenated", "09-elbow-no-fields",
    "10-wrist-hidden-text", "11-knee-long-report", "13-partly-scanned", "16-lumbar-rehabilitation",
    "17-shoulder-operation", "18-hip-letter-long"))
USERS_AT_ONCE = 11  # 10 users and the worker
CONNECTIONS_EACH = 20
MEMORY_FILE = Path("/proc/meminfo")


class QueryRefused(Exception):
    """The app would not run the database question."""


class PdfRead(BaseModel):
    name: str
    pages: int | None  # None: refused
    seconds: float
    refused: str | None = None


def simple_cases() -> list[GoldenCase]:
    """The agent golden set's simple questions first, then PDF questions until there are 100."""
    cases = [case for case in load_golden().cases if case.type in SIMPLE_TYPES]
    for path in PDF_QUESTION_FILES:
        cases += [GoldenCase(id=f"{path.stem}-{question.id}", type="lookup", question=question.question,
                             source=path.name) for question in load_questions(path)]
    if len(cases) < QUESTIONS:
        raise SystemExit(f"Only {len(cases)} simple questions, {QUESTIONS} are needed.")
    return cases[:QUESTIONS]


def in_time(row: Row) -> bool:
    """A database question also waits for its query to run."""
    if row.error is not None or row.stop_reason in BROKEN_RUNS or row.total_ms is None:
        return False
    return row.total_ms + (row.run_ms or 0) <= LIMIT_MS


def read_pdfs(folder: Path = FOLDER) -> list[PdfRead]:
    """Save every fake PDF the way the upload does, and time each one."""
    model = require_env("EMBED_MODEL")
    reads = []
    for path in sorted(folder.glob("*.pdf")):
        start = time.perf_counter()
        try:
            result = ingest.ingest_document(path.read_bytes(), path.name, model, AGENT_USER)
        except PdfRefused as refused:
            reads.append(PdfRead(name=path.name, pages=None, seconds=round(time.perf_counter() - start, 1),
                                 refused=refused.code))
        else:
            reads.append(PdfRead(name=path.name, pages=result.document.page_count,
                                 seconds=round(time.perf_counter() - start, 1)))
        print(f"{path.name}: {reads[-1].seconds} s {reads[-1].refused or ''}", flush=True)
    return reads


def delete_documents() -> None:
    """The golden set is notes-only, so no fake PDF may stay behind in the eval database."""
    with connect(with_vectors=False) as conn:
        conn.execute("DELETE FROM documents WHERE user_id = %s", (AGENT_USER,))


@contextmanager
def temporary_files() -> Iterator[None]:
    """PDF files go to a temporary folder, never data/docs/. The documents are deleted again, also after a failure."""
    original = ingest.DOCS_DIR
    delete_documents()
    try:
        with tempfile.TemporaryDirectory() as folder:
            ingest.DOCS_DIR = Path(folder)
            yield
    finally:
        ingest.DOCS_DIR = original
        delete_documents()


def used_memory_mb(meminfo: str) -> int:
    """Memory in use on the whole machine, from the text of /proc/meminfo (values in kB)."""
    values = {line.split(":")[0]: int(line.split()[1]) for line in meminfo.splitlines() if line.strip()}
    return (values["MemTotal"] - values["MemAvailable"]) // 1024


class Memory:
    """The highest memory use seen while the test runs, sampled once a second. Linux only."""

    def __init__(self, path: Path = MEMORY_FILE, every: float = 1.0) -> None:
        self.path, self.every = path, every
        self.peak_mb: int | None = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def sample(self) -> None:
        if self.path.exists():
            used = used_memory_mb(self.path.read_text(encoding="utf-8"))
            self.peak_mb = max(used, self.peak_mb or 0)

    def _watch(self) -> None:
        while not self._stop.wait(self.every):
            self.sample()

    def __enter__(self) -> "Memory":
        self.sample()
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()
        self.sample()


def loaded_models() -> dict[str, int]:
    """The models Ollama holds in memory now, and their size in MB."""
    from ollama import Client  # noqa: TID251 - reads what is loaded, not a model call

    return {str(m.model): int(m.size or 0) // 2**20 for m in Client(host=require_env("OLLAMA_URL")).ps().models}


def time_connections(users: int = USERS_AT_ONCE, each: int = CONNECTIONS_EACH,
                     open_connection: Callable[[], Any] = connect) -> dict[str, Any]:
    """Connect as the app does, run one small query and close, from `users` threads started at the same moment."""
    start = threading.Barrier(users)
    times: list[float] = []
    errors: list[str] = []

    def user() -> None:
        start.wait()
        for _ in range(each):
            began = time.perf_counter()
            try:
                with open_connection() as conn:
                    conn.execute("SELECT count(*) FROM chunks").fetchone()
            except psycopg.Error as error:
                errors.append(type(error).__name__)
                continue
            times.append((time.perf_counter() - began) * 1000)

    threads = [threading.Thread(target=user) for _ in range(users)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    rounded = [round(t) for t in times]
    return {"threads": users, "connections": len(times), "errors": len(errors),
            "p50_ms": percentile(rounded, 0.5), "p95_ms": percentile(rounded, 0.95),
            "max_ms": max(rounded, default=None)}


@contextmanager
def counted_connections() -> Iterator[list[int]]:
    """Counts every connection opened inside the block, to say how many one question needs."""
    opened = [0]
    original = psycopg.connect  # noqa: TID251 - counted, not replaced by another way to connect

    def counting(*args: Any, **kwargs: Any) -> Any:
        opened[0] += 1
        return original(*args, **kwargs)

    psycopg.connect = counting  # noqa: TID251
    try:
        yield opened
    finally:
        psycopg.connect = original  # noqa: TID251


def start_guard() -> None:
    """Load the crisis guard and need a valid reply. The app goes on without it; this test must not."""
    model = guard.guard_model()
    if model is None:
        raise SystemExit("Set GUARD_MODEL: the live app runs with it, so the test must count its memory and time.")
    try:
        guard.read_reply(guard.ask_guard("How is my knee?", model, timeout=guard.LOAD_SECONDS))
    except Exception as error:
        raise SystemExit(f"The guard model {model} did not answer ({type(error).__name__}).") from error


@contextmanager
def counted_guard_failures() -> Iterator[list[int]]:
    """Counts the guard calls with no valid reply in time: the app then goes on with the phrase lists alone."""
    failed = [0]
    original = guard.ask_guard

    def counting(*args: Any, **kwargs: Any) -> str:
        try:
            reply = original(*args, **kwargs)
            guard.read_reply(reply)
        except Exception:
            failed[0] += 1
            raise
        return reply

    guard.ask_guard = counting
    try:
        yield failed
    finally:
        guard.ask_guard = original


def run_query_or_fail(pending: PendingWrite) -> WriteResult:
    """A refused query comes back as a message, so without this it would count as an answer in time."""
    result = run_query(pending)
    if result.outcome == "refused":
        raise QueryRefused(result.message)
    return result


def pdfs_as_expected(reads: list[PdfRead]) -> bool:
    refused = {(read.name, read.refused) for read in reads if read.refused}
    return refused == EXPECTED_REFUSALS and {read.name for read in reads if not read.refused} == GOOD_PDFS


def answer_times(rows: list[Row]) -> dict[str, int | None]:
    times = [row.total_ms + (row.run_ms or 0) for row in rows if row.total_ms is not None]
    return {"questions": len(rows), "within_limit": sum(in_time(row) for row in rows),
            "answer_p50_ms": percentile(times, 0.5), "answer_p95_ms": percentile(times, 0.95),
            "answer_max_ms": max(times, default=None)}


def summarize(rows: list[Row], reads: list[PdfRead], guard_failures: int = 0) -> dict[str, Any]:
    from_pdfs = tuple(f"{path.stem}-" for path in PDF_QUESTION_FILES)
    within = sum(in_time(row) for row in rows)
    per_page = [round(read.seconds / read.pages, 2) for read in reads if read.pages]
    return {
        **answer_times(rows), "limit_ms": LIMIT_MS, "needed": NEEDED,
        "passed": len(rows) == QUESTIONS and within >= NEEDED and pdfs_as_expected(reads) and guard_failures == 0,
        "guard_failures": guard_failures, "pdfs_as_expected": pdfs_as_expected(reads),
        "about_notes": answer_times([row for row in rows if not row.id.startswith(from_pdfs)]),
        "about_pdfs": answer_times([row for row in rows if row.id.startswith(from_pdfs)]),
        "no_answer": sum(row.error is not None or row.stop_reason in BROKEN_RUNS for row in rows),
        "pdfs_read": sum(read.refused is None for read in reads),
        "slowest_pdf_s": max((read.seconds for read in reads), default=None),
        "seconds_per_page_max": max(per_page, default=None),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Check that a server is fast and big enough for the real models.")
    parser.add_argument("--connections-only", action="store_true", help="only time the database connections (no models)")
    args = parser.parse_args(argv)
    database = require_eval_database(reader=True)
    if args.connections_only:
        print(json.dumps(time_connections(), indent=1))
        return
    start_guard()
    record = run_record([GOLDEN_PATH, *PDF_QUESTION_FILES])
    cases = simple_cases()
    load_notes()
    with Memory() as memory, temporary_files():
        warm_up()
        reads = read_pdfs()
        run_id = new_run_id()
        rows = []
        with counted_connections() as opened, counted_guard_failures() as guard_failed:
            for number, case in enumerate(cases, 1):
                rows.append(run_case(case, run_id, run_read=run_query_or_fail))
                print(f"{number}/{len(cases)} {case.id}: {rows[-1].total_ms} ms {rows[-1].stop_reason}", flush=True)
        models = loaded_models()
    summary = summarize(rows, reads, guard_failed[0])
    result = {
        "date": datetime.now(UTC).isoformat(timespec="seconds"), **record, "database": database,
        "hardware": f"{platform.platform()} {platform.machine()}, {os.cpu_count()} cpus",
        "agent_router": os.environ.get("AGENT_ROUTER") or "agent",  # noqa: TID251 - saved with the run; may be unset
        "summary": summary,
        "memory": {"peak_used_mb": memory.peak_mb, "models_mb": models},
        "database_connections": {"per_question": round(opened[0] / len(rows), 1), **time_connections()},
        "pdfs": [read.model_dump() for read in reads],
        "questions": [{"id": row.id, "total_ms": row.total_ms, "run_ms": row.run_ms, "stop_reason": row.stop_reason,
                       "error": row.error, "in_time": in_time(row)} for row in rows],
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULTS_DIR / f"server-check-{datetime.now(UTC):%Y-%m-%dT%H-%M-%S}.json"
    path.write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("summary", "memory", "database_connections")}, indent=1))
    print(f"{'PASS' if summary['passed'] else 'FAIL'}: {summary['within_limit']} of {summary['questions']} simple "
          f"questions within {LIMIT_MS // 1000} s ({NEEDED} needed), guard failed {summary['guard_failures']} times, "
          f"PDFs {'as expected' if summary['pdfs_as_expected'] else 'NOT as expected'}. Saved to {path}.")


if __name__ == "__main__":
    main()
