"""Save the 20 test notes under the user "eval", apart from your real notes. Run once before the evals.

Uses Project 2's ingest, so the chunks are exactly what the app searches. Saving again changes nothing.
Needs Postgres and Ollama.
Run: uv run --env-file .env.eval python -m app.rag_evals.load_notes
"""

from app.ask_notes.ingest import ingest_note
from app.ask_notes.setup_db import setup_db
from app.core.database_guard import require_eval_database
from app.core.env import require_env
from app.rag_evals.golden import load_notes
from app.rag_evals.retrievers import EVAL_USER


def main() -> None:
    require_eval_database()
    setup_db()
    model = require_env("EMBED_MODEL")
    for key, text in load_notes().items():
        result = ingest_note(text, model, user_id=EVAL_USER)
        print(f"{key}: note {result.note_id}, {result.chunks} chunks, {'saved' if result.created else 'already there'}")


if __name__ == "__main__":
    main()
