import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.agent.proposals import delete_expired
from app.agent.router import drop_chats, forget_chats
from app.agent.router import router as agent_router
from app.ask_notes import guard
from app.ask_notes.best_search import warm_up
from app.ask_notes.account_router import router as account_router
from app.ask_notes.delete_account import settle_leftovers
from app.ask_notes.documents_router import UPLOAD_LIMIT
from app.ask_notes.documents_router import router as documents_router
from app.ask_notes.ingest_document import remove_leftover_temporary_files
from app.ask_notes.router import router as ask_notes_router
from app.core.allowed_callers import AllowedCallersOnly
from app.core import audit, embed, llm
from app.core.auth_router import router as auth_router
from app.core.db import DATABASE_DOWN, is_database_down
from app.core.model_call import ModelUnavailableError
from app.core.request_limits import BodySizeLimit
from app.core.redact import install_log_redaction
from app.journal.router import router as journal_router

logger = logging.getLogger(__name__)


def remove_old_rows() -> None:
    """Confirm cards older than 24 hours, and audit rows older than 1 year."""
    for cleanup in (delete_expired, audit.delete_old):
        try:
            cleanup()
        except psycopg.Error as error:  # the emergency message must still work with the database down
            logger.error("old rows not deleted: %s", type(error).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Runs once when FastAPI starts. MiniLM loads here, so the first question doesn't wait for it.
    Llama Guard too (if GUARD_MODEL is set), so the first message isn't checked by the lists alone.
    Then the chat and embedding models, so the first question doesn't wait for Ollama to load them.
    Tests use TestClient(app) without `with`, so this doesn't run in tests."""
    install_log_redaction()  # names, emails and phone numbers never reach a log line, whoever wrote it
    remove_leftover_temporary_files()  # a .tmp file in data/docs/ is an upload that died before its rename
    settle_leftovers()
    remove_old_rows()
    warm_up()
    guard.warm_up()
    llm.warm_up()
    embed.warm_up()
    yield


# One Python service for every project: each project adds its own router here.
# No test page and no schema page: they would answer without a session.
app = FastAPI(title="Injury AI service", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.state.forget_chats = forget_chats  # for the note and PDF delete routes: app/ask_notes may not import app/agent
app.state.drop_chats = drop_chats  # the same, for the delete account route
# refuse huge bodies before they are read; a PDF upload may be 10 MB
app.add_middleware(BodySizeLimit, path_limits={"/documents": UPLOAD_LIMIT})
app.add_middleware(audit.RequestId)
# added last, so it runs first: a foreign website is refused before anything reads its body
app.add_middleware(AllowedCallersOnly)
app.include_router(auth_router)
app.include_router(account_router)
app.include_router(ask_notes_router)
app.include_router(documents_router)
app.include_router(agent_router)
app.include_router(journal_router)


def unavailable(request: Request, message: str) -> JSONResponse:
    """A 503 with a clear message. Keeps the X-Request-ID header the endpoint set, so a failed request can be
    traced to its log row."""
    request_id = getattr(request.state, "request_id", None)
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(status_code=503, content={"detail": message}, headers=headers)


@app.exception_handler(ModelUnavailableError)
def model_unavailable(request: Request, error: ModelUnavailableError) -> JSONResponse:
    """Any endpoint: when Ollama is down or too slow, answer 503 with a clear message, not a 500."""
    return unavailable(request, str(error))


@app.exception_handler(psycopg.OperationalError)
def database_unavailable(request: Request, error: psycopg.OperationalError) -> JSONResponse:
    """Any endpoint: when Postgres can't be reached, answer 503 with a clear message. A slow query or a lock
    wait is the same class of error with the database up: it stays a 500."""
    if not is_database_down(error):
        raise error
    logger.warning("database unavailable (%s)", type(error).__name__)  # the type only: the text can hold connection details
    return unavailable(request, DATABASE_DOWN)
