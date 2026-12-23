from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class SearchFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelled filter is an error, not silently no filter

    body_part: str | None = Field(default=None, max_length=200)  # as long as a document's body part can be
    min_severity: int | None = Field(default=None, ge=1, le=10)
    date_from: date | None = None
    date_to: date | None = None
