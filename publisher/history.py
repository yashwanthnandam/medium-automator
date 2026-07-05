"""SQLite-backed publish history: dedup, resume-after-crash, and a queryable audit trail.

A row is only ever written after an outcome is known (success or a caught failure).
A hard process kill mid-article therefore leaves no row for it, so the next
bulk-publish run naturally reprocesses it -- see should_skip/pending_for_bulk.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from publisher.models import PublishMode, PublishRecord, PublishStatus

_SCHEMA = """
CREATE TABLE IF NOT EXISTS publish_history (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    article_path  TEXT NOT NULL,
    content_hash  TEXT NOT NULL,
    status        TEXT NOT NULL CHECK(status IN ('draft','published','failed')),
    mode          TEXT NOT NULL CHECK(mode IN ('draft','publish')),
    medium_url    TEXT,
    error_message TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_path_hash ON publish_history(article_path, content_hash);
CREATE INDEX IF NOT EXISTS idx_history_status ON publish_history(status);
"""

_SUCCESS_STATUSES = (PublishStatus.PUBLISHED.value, PublishStatus.DRAFT.value)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class HistoryStore:
    """Thin wrapper around a single SQLite connection to the publish_history table."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._db_path = str(db_path)
        if self._db_path != ":memory:":
            Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self._db_path)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "HistoryStore":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def record_attempt(
        self,
        article_path: str,
        content_hash: str,
        mode: str,
        status: str,
        medium_url: str | None = None,
        error_message: str | None = None,
    ) -> int:
        """Insert a new outcome row and return its id."""
        now = _utcnow_iso()
        cursor = self._conn.execute(
            """
            INSERT INTO publish_history
                (article_path, content_hash, status, mode, medium_url, error_message, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (article_path, content_hash, status, mode, medium_url, error_message, now, now),
        )
        self._conn.commit()
        return int(cursor.lastrowid)

    def update_status(
        self,
        record_id: int,
        status: str,
        medium_url: str | None = None,
        error_message: str | None = None,
    ) -> None:
        self._conn.execute(
            """
            UPDATE publish_history
            SET status = ?, medium_url = COALESCE(?, medium_url),
                error_message = ?, updated_at = ?
            WHERE id = ?
            """,
            (status, medium_url, error_message, _utcnow_iso(), record_id),
        )
        self._conn.commit()

    def get_latest_for_path(self, article_path: str) -> PublishRecord | None:
        row = self._conn.execute(
            "SELECT * FROM publish_history WHERE article_path = ? ORDER BY id DESC LIMIT 1",
            (article_path,),
        ).fetchone()
        return self._row_to_record(row) if row else None

    def should_skip(self, article_path: str, content_hash: str, mode: str, force: bool) -> bool:
        """True only when this exact content was already successfully processed
        in this exact mode -- an edited article (different hash) or a previously
        failed attempt is always reprocessed."""
        if force:
            return False
        row = self._conn.execute(
            """
            SELECT 1 FROM publish_history
            WHERE article_path = ? AND content_hash = ? AND mode = ? AND status IN (?, ?)
            ORDER BY id DESC LIMIT 1
            """,
            (article_path, content_hash, mode, *_SUCCESS_STATUSES),
        ).fetchone()
        return row is not None

    def list_recent(self, limit: int = 20, status: str | None = None) -> list[PublishRecord]:
        if status:
            rows = self._conn.execute(
                "SELECT * FROM publish_history WHERE status = ? ORDER BY id DESC LIMIT ?",
                (status, limit),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM publish_history ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def pending_for_bulk(
        self, discovered: list[tuple[Path, str]], mode: str, force: bool
    ) -> list[Path]:
        """Given (path, content_hash) pairs found by scanning a folder, return the
        subset that should actually be (re)processed for a bulk run: everything if
        force, otherwise anything whose latest attempt failed (explicit retry) plus
        anything that isn't an exact unchanged-content skip."""
        pending: list[Path] = []
        for path, content_hash in discovered:
            key = str(path)
            if force:
                pending.append(path)
                continue
            latest = self.get_latest_for_path(key)
            if latest is not None and latest.status == PublishStatus.FAILED:
                pending.append(path)
            elif not self.should_skip(key, content_hash, mode, force=False):
                pending.append(path)
        return pending

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> PublishRecord:
        return PublishRecord(
            id=row["id"],
            article_path=row["article_path"],
            content_hash=row["content_hash"],
            status=PublishStatus(row["status"]),
            mode=PublishMode(row["mode"]),
            medium_url=row["medium_url"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
