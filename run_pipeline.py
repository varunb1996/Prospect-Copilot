"""Run the whole Prospect Copilot pipeline from the command line.

Examples:
    python run_pipeline.py --limit 3
    python run_pipeline.py --config configs/saas_tool.yaml --segments "Restaurant groups" --countries US
    python run_pipeline.py --csv apollo_export.csv --no-discovery
    python run_pipeline.py --resume
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from prospect_copilot.config import load_config
from prospect_copilot.discover import BLOCKED_MESSAGE, candidates_from_csv
from prospect_copilot.ledger import Ledger
from prospect_copilot.logging_setup import setup_logging
from prospect_copilot.paths import DEFAULT_CONFIG, DEFAULT_DB
from prospect_copilot.pipeline import Pipeline


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Prospect Copilot: discover, score and draft outreach")
    p.add_argument("--config", default=str(DEFAULT_CONFIG))
    p.add_argument("--db", default=str(DEFAULT_DB))
    p.add_argument("--segments", nargs="*", help="Segment names (default: all in config)")
    p.add_argument("--countries", nargs="*", help="Countries (default: all in config)")
    p.add_argument("--limit", type=int, help="Accounts per segment (default: targets_per_segment)")
    p.add_argument("--csv", help="Optional CSV of accounts (e.g. Apollo export)")
    p.add_argument("--no-discovery", action="store_true", help="Only process the CSV")
    p.add_argument("--resume", action="store_true", help="Score accounts left unscored by an earlier run")
    a = p.parse_args(argv)

    setup_logging()
    cfg = load_config(a.config)
    pipe = Pipeline(cfg, ledger=Ledger(a.db))
    if a.resume:
        stats = pipe.resume()
    else:
        csv_cands = candidates_from_csv(Path(a.csv).read_bytes()) if a.csv else None
        stats = pipe.run(
            segments=a.segments, countries=a.countries, limit_per_segment=a.limit,
            csv_candidates=csv_cands, skip_discovery=a.no_discovery,
        )
    print("\n" + stats.summary())
    for r in stats.accounts:
        print(f"  {r.get('segment', '')[:26]:26} {r['name'][:34]:34} {r['domain'][:28]:28} "
              f"score={str(r.get('score', '-')):>3}  {r.get('result', '')}")
    if stats.search_blocked:
        print("\nSearch stopped early: " + (stats.search_message or BLOCKED_MESSAGE).replace("on the Run tab", "with --csv"))
    if stats.quota_exhausted:
        print("\nLLM daily quota exhausted: rerun later with --resume (cached work is not repeated).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
