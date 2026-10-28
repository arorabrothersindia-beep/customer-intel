"""Shared profile value type (kept apart so profile builders can import it without cycles)."""

from typing import Literal

from pydantic import BaseModel


class Evidenced(BaseModel):
    value: str
    status: Literal["verified", "inferred"]
    source_url: str | None
    snippet: str | None  # the quote (or image description) the value rests on
