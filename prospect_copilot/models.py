"""Shared data models passed between pipeline stages."""
from __future__ import annotations

from pydantic import BaseModel, Field


class Candidate(BaseModel):
    """A company found by discovery (or CSV import), before scraping."""

    name: str
    domain: str
    segment: str = ""
    country: str = ""
    source: str = "search"  # search | csv
    source_url: str = ""
    snippet: str = ""


class Page(BaseModel):
    url: str
    kind: str  # home | about | locations | services | other
    text: str


class ScrapeResult(BaseModel):
    domain: str
    pages: list[Page] = Field(default_factory=list)
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.pages)

    def combined_text(self, max_chars: int = 6000) -> str:
        """Concatenate pages with [SOURCE: url] markers so the LLM can cite facts."""
        if not self.pages:
            return ""
        per_page = max(800, max_chars // len(self.pages))
        chunks = [f"[SOURCE: {p.url}]\n{p.text[:per_page]}" for p in self.pages]
        return "\n\n".join(chunks)[:max_chars]
