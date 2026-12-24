"""Eval of the doctor summary highlights on made-up notes (eval/journal/highlights.json and summary.json). Calls the real model.

For each injury it saves its notes for a test user, asks for the highlights, and compares them with the sentences
a person marked by hand. It reports: items shown, items dropped by the check, recall of the labelled sentences, how
many matched sentences got the labelled tag, and seconds per injury.

Only a database whose name ends in _eval is used, and only the test user's notes, which are deleted at the end.
Run: uv run --env-file .env.eval python -m app.journal.highlights_eval
"""

import json
import statistics
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from app.ask_notes.answer import normalize
from app.ask_notes.setup_db import setup_db
from app.core.database_guard import require_eval_database
from app.core.db import connect
from app.core.env import require_env
from app.core.run_record import run_record
from app.journal.highlights import Highlight, highlights

DATA = Path(__file__).parents[2] / "eval" / "journal" / "highlights.json"
MORE = DATA.with_name("summary.json")  # where it hurts, what helped and what did not
RESULTS = Path(__file__).parents[2] / "eval" / "journal" / "results"
EVAL_USER = "highlights-eval"


def matches(label: str, shown: Highlight, note_id: int) -> bool:
    """A shown sentence is the labelled one when it is in the same note and one contains the other."""
    said, wanted = normalize(shown.quote), normalize(label)
    return shown.note_id == note_id and (wanted in said or said in wanted)


def run(data: Path = DATA) -> dict[str, Any]:
    made_with = run_record([data])
    cases = json.loads(data.read_text(encoding="utf-8"))["injuries"]
    per_injury = []
    with connect() as conn:
        conn.execute("DELETE FROM notes WHERE user_id = %s", (EVAL_USER,))
    try:
        for case in cases:
            ids: list[int] = []
            with connect() as conn:
                for note in case["notes"]:
                    row = conn.execute(
                        "INSERT INTO notes (user_id, content_hash, text, body_part, note_date) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                        (EVAL_USER, str(uuid.uuid4()), note["text"], case["body_part"], note["date"]),
                    ).fetchone()
                    assert row is not None
                    ids.append(row[0])
            started = time.perf_counter()
            result = highlights(user_id=EVAL_USER, body_part=case["body_part"])
            seconds = time.perf_counter() - started
            found = tag_ok = 0
            for label in case["labels"]:
                note_id = ids[label["note"]]
                hit = [h for h in result.highlights if matches(label["sentence"], h, note_id)]
                found += bool(hit)
                tag_ok += any(h.category == label["category"] for h in hit)
            per_injury.append({
                "body_part": case["body_part"], "status": result.status, "labelled": len(case["labels"]), "found": found,
                "right_tag": tag_ok, "shown": len(result.highlights), "dropped": result.dropped, "seconds": round(seconds, 1),
            })
            print(per_injury[-1], flush=True)
    finally:
        with connect() as conn:
            conn.execute("DELETE FROM notes WHERE user_id = %s", (EVAL_USER,))
    labelled = sum(p["labelled"] for p in per_injury)
    found = sum(p["found"] for p in per_injury)
    all_seconds = [p["seconds"] for p in per_injury]
    return {
        "injuries": len(per_injury), "labelled_sentences": labelled, "found": found,
        "recall": round(found / labelled, 3), "right_tag_of_found": sum(p["right_tag"] for p in per_injury),
        "items_shown": sum(p["shown"] for p in per_injury), "items_dropped": sum(p["dropped"] for p in per_injury),
        "could_not_check": sum(p["status"] == "could_not_check" for p in per_injury),
        "seconds_mean": round(statistics.mean(all_seconds), 1), "seconds_max": max(all_seconds),
        "model": require_env("LLM_MODEL"), "made_with": made_with, "per_injury": per_injury,
    }


def main() -> None:
    require_eval_database()
    setup_db()
    RESULTS.mkdir(parents=True, exist_ok=True)
    for data in (DATA, MORE):
        summary = run(data)
        path = RESULTS / f"{data.stem}-{datetime.now():%Y%m%d-%H%M}.json"
        path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print({k: v for k, v in summary.items() if k not in ("per_injury", "made_with")})
        print("saved", path)


if __name__ == "__main__":
    main()
