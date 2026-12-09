"""ICP config: pydantic models plus YAML load/save.

Everything seller-specific lives in the YAML so the tool can be retargeted
without code changes.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from .paths import CONFIGS_DIR, DEFAULT_CONFIG

DEFAULT_QUERY_TEMPLATES = [
    "{keyword} {country}",
    "largest {keyword} companies in {country}",
    "{keyword} {country} official site",
]


class Seller(BaseModel):
    name: str
    description: str = Field(..., description="One paragraph on what the seller sells")
    value_proposition: str
    website: str = ""
    competitors: list[str] = Field(default_factory=list)

    @property
    def is_sample(self) -> bool:
        """Shipped sample sellers use reserved *.example domains."""
        return self.website.strip().lower().rstrip("/").endswith(".example")


class Segment(BaseModel):
    name: str
    keywords: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _default_keywords(self) -> "Segment":
        if not self.keywords:
            self.keywords = [self.name]
        return self


class RubricItem(BaseModel):
    criterion: str
    weight: int = Field(..., ge=0, le=100)
    description: str = ""


class Discovery(BaseModel):
    query_templates: list[str] = Field(default_factory=lambda: list(DEFAULT_QUERY_TEMPLATES))
    results_per_query: int = Field(15, ge=1, le=50)
    extra_blocked_domains: list[str] = Field(default_factory=list)
    llm_triage: bool = True  # one LLM call per segment to drop non-company results


class ICPConfig(BaseModel):
    seller: Seller
    segments: list[Segment]
    countries: list[str]
    scoring_rubric: list[RubricItem]
    min_score_for_outreach: int = Field(60, ge=0, le=100)
    # Drop companies headquartered outside `countries` (checked after search and again after scoring)
    strict_geography: bool = True
    targets_per_segment: int = Field(10, ge=1, le=200)
    discovery: Discovery = Field(default_factory=Discovery)

    @field_validator("segments", mode="before")
    @classmethod
    def _segments_from_strings(cls, v: Any) -> Any:
        # Allow a plain list of strings in YAML: ["manufacturers", "insurers"]
        if isinstance(v, list):
            return [{"name": s} if isinstance(s, str) else s for s in v]
        return v

    @field_validator("segments", "countries", "scoring_rubric")
    @classmethod
    def _non_empty(cls, v: list) -> list:
        if not v:
            raise ValueError("must contain at least one entry")
        return v

    @property
    def rubric_total(self) -> int:
        return sum(r.weight for r in self.scoring_rubric)

    def segment(self, name: str) -> Segment | None:
        return next((s for s in self.segments if s.name == name), None)


def load_config(path: str | Path = DEFAULT_CONFIG) -> ICPConfig:
    with open(path, encoding="utf-8") as f:
        return parse_config(f.read())


def parse_config(text: str) -> ICPConfig:
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError("Config YAML must be a mapping at the top level")
    return ICPConfig.model_validate(data)


def dump_config(cfg: ICPConfig) -> str:
    return yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False, allow_unicode=True, width=100)


def save_config(cfg: ICPConfig, path: str | Path = DEFAULT_CONFIG) -> None:
    Path(path).write_text(dump_config(cfg), encoding="utf-8")


def available_configs() -> dict[str, Path]:
    """Name -> path for the default config and the shipped examples."""
    out = {"icp_config.yaml (default)": DEFAULT_CONFIG}
    for p in sorted(CONFIGS_DIR.glob("*.yaml")):
        out[f"configs/{p.name}"] = p
    return out
