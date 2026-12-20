from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wa_message_id TEXT NOT NULL UNIQUE,
    group_name TEXT NOT NULL DEFAULT '',
    sender TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL,
    has_media INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'whatsapp',
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id INTEGER NOT NULL UNIQUE REFERENCES messages(id),
    source_text TEXT NOT NULL,
    customer_name TEXT NOT NULL DEFAULT '',
    phone1 TEXT NOT NULL DEFAULT '',
    cod_amount REAL,
    draft_json TEXT NOT NULL,
    issues_json TEXT NOT NULL DEFAULT '[]',
    warnings_json TEXT NOT NULL DEFAULT '[]',
    confidence REAL NOT NULL DEFAULT 0,
    confidence_label TEXT NOT NULL DEFAULT 'low',
    status TEXT NOT NULL DEFAULT 'draft',
    site_ref TEXT,
    site_shipment_id TEXT,
    last_error TEXT,
    dry_run_ok INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    submitted_at TEXT
);

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    mode TEXT NOT NULL,
    ok INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    detail_json TEXT NOT NULL DEFAULT '{}',
    screenshot_path TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_orders_phone ON orders(phone1);
CREATE INDEX IF NOT EXISTS idx_orders_updated ON orders(updated_at);
CREATE INDEX IF NOT EXISTS idx_submissions_order ON submissions(order_id);
"""

_ORDER_EDITABLE = {
    "source_text",
    "customer_name",
    "phone1",
    "cod_amount",
    "draft_json",
    "issues_json",
    "warnings_json",
    "confidence",
    "confidence_label",
    "status",
    "site_ref",
    "site_shipment_id",
    "last_error",
    "dry_run_ok",
    "submitted_at",
    "updated_at",
}


class Database:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=15.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    def _init_schema(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(_SCHEMA)
        self.recover_interrupted()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------ messages

    def upsert_message(
        self,
        *,
        wa_message_id: str,
        group_name: str,
        sender: str,
        sent_at: str,
        raw_text: str,
        has_media: bool = False,
        source: str = "whatsapp",
    ) -> dict[str, Any]:
        now = utcnow()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO messages
                    (wa_message_id, group_name, sender, sent_at, raw_text, has_media, source, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(wa_message_id) DO UPDATE SET
                    group_name = excluded.group_name,
                    sender = excluded.sender,
                    sent_at = excluded.sent_at,
                    raw_text = excluded.raw_text,
                    has_media = excluded.has_media,
                    fetched_at = excluded.fetched_at
                """,
                (
                    wa_message_id,
                    group_name,
                    sender,
                    sent_at,
                    raw_text,
                    int(bool(has_media)),
                    source,
                    now,
                ),
            )
            row = connection.execute(
                "SELECT * FROM messages WHERE wa_message_id = ?", (wa_message_id,)
            ).fetchone()
            return dict(row)

    def get_message(self, message_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(
                connection.execute("SELECT * FROM messages WHERE id = ?", (message_id,)).fetchone()
            )

    def get_message_by_wa_id(self, wa_message_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(
                connection.execute(
                    "SELECT * FROM messages WHERE wa_message_id = ?", (wa_message_id,)
                ).fetchone()
            )

    def list_messages(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT m.*, o.id AS order_id, o.status AS order_status,
                       o.customer_name AS order_customer_name
                FROM messages m
                LEFT JOIN orders o ON o.message_id = m.id
                ORDER BY m.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    # -------------------------------------------------------------------- orders

    def create_order(
        self,
        *,
        message_id: int,
        source_text: str,
        draft: dict[str, Any],
        issues: list[str],
        warnings: list[str],
        confidence: float,
        confidence_label: str,
        status: str = "draft",
    ) -> dict[str, Any]:
        now = utcnow()
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO orders (
                    message_id, source_text, customer_name, phone1, cod_amount,
                    draft_json, issues_json, warnings_json, confidence, confidence_label,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    source_text,
                    str(draft.get("customer_name", "")),
                    str(draft.get("phone1", "")),
                    draft.get("cod_amount"),
                    json.dumps(draft, ensure_ascii=False),
                    json.dumps(issues, ensure_ascii=False),
                    json.dumps(warnings, ensure_ascii=False),
                    float(confidence),
                    confidence_label,
                    status,
                    now,
                    now,
                ),
            )
            row = connection.execute("SELECT * FROM orders WHERE id = ?", (cursor.lastrowid,)).fetchone()
            return dict(row)

    def get_order(self, order_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(
                connection.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            )

    def get_order_by_message(self, message_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(
                connection.execute("SELECT * FROM orders WHERE message_id = ?", (message_id,)).fetchone()
            )

    def list_orders(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT o.id, o.message_id, o.customer_name, o.phone1, o.cod_amount, o.status,
                       o.site_ref, o.site_shipment_id, o.last_error, o.created_at, o.updated_at,
                       o.submitted_at, o.confidence_label, m.source AS message_source
                FROM orders o
                JOIN messages m ON m.id = o.message_id
                ORDER BY o.updated_at DESC, o.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def update_order(self, order_id: int, **values: Any) -> dict[str, Any] | None:
        if not values:
            return self.get_order(order_id)
        unknown = set(values) - _ORDER_EDITABLE
        if unknown:
            raise ValueError(f"Unsupported order fields: {sorted(unknown)}")
        values["updated_at"] = utcnow()
        columns = ", ".join(f"{column} = ?" for column in values)
        params = list(values.values()) + [order_id]
        with self._connect() as connection:
            connection.execute(f"UPDATE orders SET {columns} WHERE id = ?", params)
            return self._row(
                connection.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            )

    def begin_submission(self, order_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE orders
                SET status = 'submitting', updated_at = ?
                WHERE id = ? AND status IN ('draft', 'needs_review', 'failed')
                """,
                (utcnow(), order_id),
            )
            return cursor.rowcount == 1

    def reject_order(self, order_id: int) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                UPDATE orders
                SET status = 'rejected', updated_at = ?
                WHERE id = ? AND status IN ('draft', 'needs_review', 'failed')
                """,
                (utcnow(), order_id),
            )
            return cursor.rowcount == 1

    def recover_interrupted(self) -> None:
        now = utcnow()
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE orders
                SET status = 'failed',
                    last_error = 'Submission was interrupted. Verify the shipment on the shipping site before retrying.',
                    updated_at = ?
                WHERE status = 'submitting'
                """,
                (now,),
            )
            connection.execute(
                """
                UPDATE submissions
                SET ok = 0,
                    message = 'Interrupted while submitting; verify the shipping site before retrying.',
                    finished_at = ?
                WHERE finished_at IS NULL
                """,
                (now,),
            )

    def find_recent_created_same_phone(
        self, phone1: str, exclude_order_id: int, since_iso: str
    ) -> list[dict[str, Any]]:
        if not phone1:
            return []
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT id, customer_name, phone1, cod_amount, site_ref, site_shipment_id, submitted_at
                FROM orders
                WHERE status = 'created' AND phone1 = ? AND id != ?
                  AND submitted_at IS NOT NULL AND submitted_at >= ?
                ORDER BY submitted_at DESC
                """,
                (phone1, exclude_order_id, since_iso),
            ).fetchall()
            return [dict(row) for row in rows]

    # --------------------------------------------------------------- submissions

    def start_submission(self, order_id: int, mode: str) -> int:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT INTO submissions (order_id, mode, ok, message, created_at)
                VALUES (?, ?, 0, 'in progress', ?)
                """,
                (order_id, mode, utcnow()),
            )
            return int(cursor.lastrowid)

    def finish_submission(
        self,
        submission_id: int,
        *,
        ok: bool,
        message: str,
        detail: dict[str, Any] | None = None,
        screenshot_path: str | None = None,
    ) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE submissions
                SET ok = ?, message = ?, detail_json = ?, screenshot_path = ?, finished_at = ?
                WHERE id = ?
                """,
                (
                    int(bool(ok)),
                    message,
                    json.dumps(detail or {}, ensure_ascii=False),
                    screenshot_path,
                    utcnow(),
                    submission_id,
                ),
            )

    def get_submission(self, submission_id: int) -> dict[str, Any] | None:
        with self._connect() as connection:
            return self._row(
                connection.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            )

    def list_submissions(self, order_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM submissions
                WHERE order_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (order_id, limit),
            ).fetchall()
            return [dict(row) for row in rows]

    def count_submissions(self, order_id: int, mode: str | None = None) -> int:
        query = "SELECT COUNT(*) AS count FROM submissions WHERE order_id = ?"
        params: list[Any] = [order_id]
        if mode is not None:
            query += " AND mode = ?"
            params.append(mode)
        with self._connect() as connection:
            row = connection.execute(query, params).fetchone()
            return int(row["count"]) if row else 0

    # ----------------------------------------------------------------- app_state

    def get_state(self, key: str, default: Any = None) -> Any:
        with self._connect() as connection:
            row = connection.execute("SELECT value_json FROM app_state WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        try:
            return json.loads(row["value_json"])
        except json.JSONDecodeError:
            return default

    def set_state(self, key: str, value: Any) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO app_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), utcnow()),
            )
