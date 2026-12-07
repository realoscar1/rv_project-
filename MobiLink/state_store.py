"""SQLite event journal + latest state snapshot for reproducible local simulations.

A committed snapshot can be reloaded after a process restart; the accompanying
append-only journal makes actions inspectable. This is *not* a distributed
transaction across the controller, RSU and OBU. Delivery may be ambiguous;
HOLD_STATUS_QUERY is required to reconcile it instead of assuming success.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class StateStore:
    def __init__(self, path: str | Path, node_id: str):
        if not node_id:
            raise ValueError('node_id is required')
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.node_id = node_id
        with self._connect() as conn:
            conn.execute('''CREATE TABLE IF NOT EXISTS snapshots
                            (node_id TEXT PRIMARY KEY, state_json TEXT NOT NULL,
                             written_at TEXT NOT NULL)''')
            conn.execute('''CREATE TABLE IF NOT EXISTS events
                            (id INTEGER PRIMARY KEY AUTOINCREMENT,
                             node_id TEXT NOT NULL, kind TEXT NOT NULL,
                             event_json TEXT NOT NULL, written_at TEXT NOT NULL)''')

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.execute('PRAGMA busy_timeout=5000')
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    def record(self, kind: str, event: dict[str, Any], *, state: dict[str, Any] | None = None):
        if not isinstance(event, dict):
            raise ValueError('event must be a dictionary')
        stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
        encoded = json.dumps(event, sort_keys=True, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute('INSERT INTO events(node_id,kind,event_json,written_at) VALUES(?,?,?,?)',
                         (self.node_id, kind, encoded, stamp))
            if state is not None:
                conn.execute('''INSERT INTO snapshots(node_id,state_json,written_at) VALUES(?,?,?)
                                ON CONFLICT(node_id) DO UPDATE SET state_json=excluded.state_json,
                                written_at=excluded.written_at''',
                             (self.node_id, json.dumps(state, sort_keys=True), stamp))

    def load(self) -> dict[str, Any] | None:
        with self._connect() as conn:
            result = conn.execute('SELECT state_json FROM snapshots WHERE node_id=?',
                                  (self.node_id,)).fetchone()
        return json.loads(result[0]) if result else None

    def history(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute('''SELECT id, kind, event_json, written_at FROM events
                                   WHERE node_id=? ORDER BY id''', (self.node_id,)).fetchall()
        return [{'id': ident, 'kind': kind, 'event': json.loads(payload), 'written_at': stamp}
                for ident, kind, payload, stamp in rows]
