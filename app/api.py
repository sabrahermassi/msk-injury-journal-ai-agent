from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.agent.router import router as agent_router
from app.ask_notes import guard
from app.ask_notes.best_search import warm_up
from app.ask_notes.documents_router import UPLOAD_LIMIT
from app.ask_notes.documents_router import router as documents_router
from app.ask_notes.ingest_document import remove_leftover_temporary_files
from app.ask_notes.router import router as ask_notes_router
from app.core.allowed_callers import AllowedCallersOnly
from app.core.model_call import ModelUnavailableError
from app.core.request_limits import BodySizeLimit
from app.core.redact import install_log_redaction
from app.journal.router import router as journal_router
from app.semantic_search.router import router as semantic_search_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Runs once when FastAPI starts. Fix list #7: MiniLM loads here, so the first question doesn't wait for it.
    Llama Guard too (if GUARD_MODEL is set), so the first message isn't checked by the lists alone.
    Tests use TestClient(app) without `with`, so this doesn't run in tests."""
    install_log_redaction()  # names, emails and phone numbers never reach a log line, whoever wrote it
    remove_leftover_temporary_files()  # a .tmp file in data/docs/ is an upload that died before its rename
    warm_up()
    guard.warm_up()
    yield


# One Python service for every project: each project adds its own router here.
app = FastAPI(title="Injury AI service", lifespan=lifespan)
app.add_middleware(BodySizeLimit, path_limits={"/documents": UPLOAD_LIMIT})  # refuse huge bodies before they are read; a PDF upload may be 10 MB
app.add_middleware(AllowedCallersOnly)  # added last, so it runs first: a foreign website is refused before anything reads its body
app.include_router(semantic_search_router)
app.include_router(ask_notes_router)
app.include_router(documents_router)
app.include_router(agent_router)
app.include_router(journal_router)


@app.exception_handler(ModelUnavailableError)
def model_unavailable(request: Request, error: ModelUnavailableError) -> JSONResponse:
    """Any endpoint: when Ollama is down or too slow, answer 503 with a clear message, not a 500.

    Keeps the X-Request-ID header the endpoint set, so a failed request can be traced to its log row.
    """
    request_id = getattr(request.state, "request_id", None)
    headers = {"X-Request-ID": request_id} if request_id else None
    return JSONResponse(status_code=503, content={"detail": str(error)}, headers=headers)
