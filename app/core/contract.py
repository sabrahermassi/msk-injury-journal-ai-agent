"""The request bodies the TypeScript API forwards to Python, as JSON Schema.

api/tests/python-contract.test.ts reads api/tests/python-requests.json and checks each Zod schema
against it: every field Zod lets through exists in Python (extra fields are a 422 here), and Zod's
limits are the same or stricter, so a bad input is a 400 at the TS edge, never a 422 that becomes a 502.

After changing a request model, update the file:
    uv run python -m app.core.contract
"""

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.agent.router import AgentRequest, ConfirmRequest
from app.ask_notes.documents_router import DocumentFieldsRequest
from app.ask_notes.router import NoteFieldsRequest, NoteRequest
from app.core.auth_router import DeleteAccountRequest, InviteRequest, LogInRequest, ResetRequest
from app.journal.router import HighlightsRequest, JournalRequest

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "api" / "tests" / "python-requests.json"

# Zod schema name in api/src -> the Python model of the endpoint it is forwarded to.
FORWARDED: dict[str, type[BaseModel]] = {
    "LogInRequest": LogInRequest,  # POST /api/auth/login -> /auth/login
    "InviteRequest": InviteRequest,  # POST /api/auth/invite -> /auth/invite
    "ResetRequest": ResetRequest,  # POST /api/auth/reset -> /auth/reset
    "DeleteAccountRequest": DeleteAccountRequest,  # POST /api/account/delete -> /account/delete
    "JournalRequest": JournalRequest,  # POST /api/journal -> /journal
    "HighlightsRequest": HighlightsRequest,  # POST /api/journal/summary/highlights -> /journal/summary/highlights
    "NoteRequest": NoteRequest,  # POST /api/notes -> /notes
    "NoteFieldsRequest": NoteFieldsRequest,  # PUT /api/notes/:id/fields -> /notes/{id}/fields
    "DocumentFieldsRequest": DocumentFieldsRequest,  # PUT /api/documents/:id/fields -> /documents/{id}/fields
    "AgentRequest": AgentRequest,  # POST /api/agent/stream -> /agent/stream
    "ConfirmRequest": ConfirmRequest,  # POST /api/agent/confirm -> /agent/confirm
}


def contract() -> dict[str, Any]:
    return {name: model.model_json_schema() for name, model in FORWARDED.items()}


def as_text() -> str:
    return json.dumps(contract(), indent=2, sort_keys=True) + "\n"


def main() -> None:
    CONTRACT_PATH.write_text(as_text(), encoding="utf-8")
    print(f"Wrote {CONTRACT_PATH}")


if __name__ == "__main__":
    main()
