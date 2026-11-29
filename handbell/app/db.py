"""SQLite access layer for the handbell rehearsal application."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from flask import g, current_app

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS score (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    -- draft: not yet issued; active: in rehearsal; paused: no new strikes;
    -- complete: every note has rung and been stopped.
    current_version INTEGER NOT NULL DEFAULT 0,
    current_beat INTEGER NOT NULL DEFAULT 1,
    final_beat INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS member (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    score_id INTEGER NOT NULL REFERENCES score(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    position INTEGER NOT NULL,
    exited INTEGER NOT NULL DEFAULT 0,
    exit_beat INTEGER
);

CREATE TABLE IF NOT EXISTS bell_capability (
    member_id INTEGER NOT NULL REFERENCES member(id) ON DELETE CASCADE,
    bell INTEGER NOT NULL,
    PRIMARY KEY (member_id, bell)
);

CREATE TABLE IF NOT EXISTS note (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    score_id INTEGER NOT NULL REFERENCES score(id) ON DELETE CASCADE,
    ord INTEGER NOT NULL,
    bell INTEGER NOT NULL,
    strike_beat INTEGER NOT NULL,
    stop_beat INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    -- pending -> struck -> stopped / early_stopped
    struck_beat INTEGER,
    stopped_beat INTEGER,
    confirmed_beat INTEGER
);

CREATE TABLE IF NOT EXISTS assignment (
    note_id INTEGER PRIMARY KEY REFERENCES note(id) ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES member(id) ON DELETE CASCADE,
    hand TEXT NOT NULL CHECK (hand IN ('L', 'R')),
    version INTEGER NOT NULL,
    changed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS confirm_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    score_id INTEGER NOT NULL REFERENCES score(id) ON DELETE CASCADE,
    note_id INTEGER NOT NULL REFERENCES note(id) ON DELETE CASCADE,
    action TEXT NOT NULL CHECK (action IN ('strike', 'stop', 'early_stop')),
    member_id INTEGER REFERENCES member(id),
    hand TEXT,
    beat INTEGER NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exit_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    score_id INTEGER NOT NULL REFERENCES score(id) ON DELETE CASCADE,
    member_id INTEGER NOT NULL REFERENCES member(id) ON DELETE CASCADE,
    beat INTEGER NOT NULL,
    version INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

-- One row per submitted offline batch. The response is persisted so that a
-- resend after a lost reply (even across a service restart) is recognised and
-- never applied twice.
CREATE TABLE IF NOT EXISTS batch_submission (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    score_id INTEGER NOT NULL REFERENCES score(id) ON DELETE CASCADE,
    batch_id TEXT NOT NULL,
    actions TEXT NOT NULL,
    results TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (score_id, batch_id)
);

-- Idempotency by client action id, so a batch re-sent under a *different*
-- batch id still cannot write a duplicate confirmation or walk an extra beat.
CREATE TABLE IF NOT EXISTS processed_action (
    action_id TEXT PRIMARY KEY,
    score_id INTEGER NOT NULL REFERENCES score(id) ON DELETE CASCADE,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_note_score ON note(score_id);
CREATE INDEX IF NOT EXISTS idx_member_score ON member(score_id);
CREATE INDEX IF NOT EXISTS idx_log_score ON confirm_log(score_id);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        path = current_app.config["DATABASE"]
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        conn = sqlite3.connect(path, isolation_level=None)  # autocommit;
        # explicit service-layer commit() calls stay valid as no-ops.
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        g.db = conn
    return g.db


def close_db(exc=None) -> None:
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def transaction(immediate: bool = False):
    """Atomic multi-statement block, nestable via SAVEPOINT.

    The connection runs in autocommit mode, so each statement otherwise
    commits on its own. The outermost block issues BEGIN/COMMIT (ROLLBACK on
    error); nested blocks use a savepoint so that, e.g., an exit and its
    immediate re-arrangement commit as one unit.

    ``immediate`` takes the write lock up front; a batch submission uses it so
    that two simultaneous retries of the same batch cannot both read "not
    applied yet" and then double-apply.
    """
    db = get_db()
    if getattr(g, "_hb_in_tx", False):
        db.execute("SAVEPOINT sp")
        try:
            yield db
        except Exception:
            db.execute("ROLLBACK TO SAVEPOINT sp")
            db.execute("RELEASE SAVEPOINT sp")
            raise
        db.execute("RELEASE SAVEPOINT sp")
        return

    db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    g._hb_in_tx = True
    try:
        yield db
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        g._hb_in_tx = False
    db.execute("COMMIT")


def init_db() -> None:
    get_db().executescript(SCHEMA)


def init_app(app) -> None:
    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()
