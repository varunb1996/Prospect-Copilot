"""Secrets/settings: Streamlit secrets first (Community Cloud), then env / .env."""
from __future__ import annotations

import os

from dotenv import load_dotenv

from .paths import ROOT

load_dotenv(ROOT / ".env")

DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"


def get_setting(name: str, default: str = "") -> str:
    try:
        import streamlit as st

        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:  # no secrets.toml, or not running under Streamlit
        pass
    return os.environ.get(name, default)


def api_key() -> str:
    return get_setting("OPENROUTER_API_KEY")


def model() -> str:
    return get_setting("OPENROUTER_MODEL", DEFAULT_MODEL) or DEFAULT_MODEL


def fallback_models() -> list[str]:
    raw = get_setting("OPENROUTER_FALLBACK_MODELS", "")
    return [m.strip() for m in raw.split(",") if m.strip()]
