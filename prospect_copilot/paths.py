"""Project-relative paths, so the app works from any working directory."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CACHE_DIR = DATA_DIR / "cache"
LOG_DIR = ROOT / "logs"
CONFIGS_DIR = ROOT / "configs"
DEFAULT_CONFIG = ROOT / "icp_config.yaml"
DEFAULT_DB = DATA_DIR / "ledger.db"
