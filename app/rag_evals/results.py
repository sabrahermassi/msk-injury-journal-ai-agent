"""The saved comparison results: models and loading. Pydantic only, no database or model imports.

Kept apart from compare.py so the comparison UI can run online with just streamlit, pandas and pydantic.
"""

from pathlib import Path
from typing import Any

from pydantic import BaseModel


class CaseNumbers(BaseModel):
    hit: bool
    recall: float
    reciprocal_rank: float
    ms: float


class ModeResult(BaseModel):
    run_id: str
    hit_rate: float
    recall: float
    mrr: float
    avg_ms: float
    hit_rate_by_kind: dict[str, float]
    cases: dict[str, CaseNumbers]  # by golden case id


class Results(BaseModel):
    """One comparison: every mode's scores on the same golden set. Ids and numbers only."""

    created: str
    k: int
    filters: bool
    modes: dict[str, ModeResult]
    made_with: dict[str, Any] | None = None  # app/core/run_record.py; None in results saved before it existed


def load_results(path: Path) -> Results:
    return Results.model_validate_json(path.read_text(encoding="utf-8"))
