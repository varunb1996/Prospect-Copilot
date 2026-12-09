"""SQLite outreach ledger: one row per account, with status and timestamps."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import Candidate
from .paths import DEFAULT_DB

STATUSES = ("new", "scored", "drafted", "approved", "rejected", "sent")

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    domain          TEXT NOT NULL UNIQUE,
    name            TEXT NOT NULL,
    segment         TEXT,
    country         TEXT,
    source          TEXT,
    source_url      TEXT,
    status          TEXT NOT NULL DEFAULT 'new',
    pages_json      TEXT,
    scraped_at      TEXT,
    scrape_error    TEXT,
    enrichment_json TEXT,
    icp_score       INTEGER,
    score_reason    TEXT,
    first_line      TEXT,
    email_body      TEXT,
    cited_fact      TEXT,
    fact_source_url TEXT,
    error           TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    status_changed_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER,
    ts         TEXT NOT NULL,
    event      TEXT NOT NULL,
    detail     TEXT
);
CREATE INDEX IF NOT EXISTS idx_accounts_status ON accounts(status);
"""

_UPDATABLE = {
    "name", "segment", "country", "status", "pages_json", "scraped_at", "scrape_error",
    "enrichment_json", "icp_score", "score_reason", "first_line", "email_body", "cited_fact",
    "fact_source_url", "error",
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Ledger:
    def __init__(self, path: str | Path = DEFAULT_DB):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------ writes
    def add_candidate(self, c: Candidate) -> int | None:
        """Insert a new account; returns its id, or None if the domain already exists."""
        ts = now()
        with self._lock:
            cur = self.conn.execute(
                """INSERT OR IGNORE INTO accounts
                   (domain, name, segment, country, source, source_url, status, created_at, updated_at, status_changed_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'new', ?, ?, ?)""",
                (c.domain, c.name, c.segment, c.country, c.source, c.source_url, ts, ts, ts),
            )
            self.conn.commit()
            if cur.rowcount == 0:
                return None
            acc_id = cur.lastrowid
        self.log_event(acc_id, "discovered", c.source_url or c.source)
        return acc_id

    def update(self, domain: str, **fields: Any) -> None:
        bad = set(fields) - _UPDATABLE
        if bad:
            raise ValueError(f"Unknown ledger fields: {bad}")
        if "status" in fields and fields["status"] not in STATUSES:
            raise ValueError(f"Invalid status {fields['status']!r}")
        for k, v in list(fields.items()):
            if isinstance(v, (dict, list)):
                fields[k] = json.dumps(v, ensure_ascii=False)
        fields["updated_at"] = now()
        if "status" in fields:
            fields["status_changed_at"] = fields["updated_at"]
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            self.conn.execute(f"UPDATE accounts SET {cols} WHERE domain = ?", (*fields.values(), domain))
            self.conn.commit()

    def set_status(self, domain: str, status: str, detail: str = "") -> None:
        self.update(domain, status=status)
        row = self.get(domain)
        if row:
            self.log_event(row["id"], f"status:{status}", detail)

    def log_event(self, account_id: int | None, event: str, detail: str = "") -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO events (account_id, ts, event, detail) VALUES (?, ?, ?, ?)",
                (account_id, now(), event, detail[:1000]),
            )
            self.conn.commit()

    def delete_all(self) -> None:
        with self._lock:
            self.conn.executescript("DELETE FROM accounts; DELETE FROM events;")
            self.conn.commit()

    # ------------------------------------------------------------ reads
    def get(self, domain: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM accounts WHERE domain = ?", (domain,)).fetchone()
        return dict(row) if row else None

    def all_domains(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT domain FROM accounts")]

    def all_names(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT name FROM accounts")]

    def list_accounts(self, statuses: list[str] | None = None) -> list[dict]:
        q = "SELECT * FROM accounts"
        args: tuple = ()
        if statuses:
            q += f" WHERE status IN ({','.join('?' * len(statuses))})"
            args = tuple(statuses)
        q += " ORDER BY icp_score IS NULL, icp_score DESC, updated_at DESC"
        return [dict(r) for r in self.conn.execute(q, args)]

    def metrics(self) -> dict[str, Any]:
        r = self.conn.execute(
            """SELECT COUNT(*) AS discovered,
                      SUM(scraped_at IS NOT NULL AND pages_json IS NOT NULL AND pages_json != '[]') AS scraped,
                      SUM(icp_score IS NOT NULL) AS scored,
                      AVG(icp_score) AS avg_score,
                      SUM(first_line IS NOT NULL AND first_line != '') AS drafted,
                      SUM(status = 'approved') AS approved,
                      SUM(status = 'rejected') AS rejected
               FROM accounts"""
        ).fetchone()
        out = {k: (r[k] or 0) for k in r.keys()}
        out["avg_score"] = round(out["avg_score"], 1) if out["avg_score"] else 0.0
        return out
