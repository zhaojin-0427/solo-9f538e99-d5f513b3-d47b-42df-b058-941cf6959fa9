"""Thin data-access helpers; all SQL lives here."""
from __future__ import annotations

from typing import Optional

from .db import get_db, utcnow


# ---------------- scores ----------------------------------------------------
def list_scores():
    return get_db().execute(
        "SELECT * FROM score ORDER BY id DESC"
    ).fetchall()


def get_score(score_id: int):
    return get_db().execute(
        "SELECT * FROM score WHERE id = ?", (score_id,)
    ).fetchone()


def create_score(title: str):
    db = get_db()
    now = utcnow()
    cur = db.execute(
        "INSERT INTO score (title, created_at, updated_at) VALUES (?, ?, ?)",
        (title, now, now),
    )
    return cur.lastrowid


def touch(score_id: int, **fields):
    fields = dict(fields)
    fields["updated_at"] = utcnow()
    keys = ", ".join(f"{k} = ?" for k in fields)
    get_db().execute(
        f"UPDATE score SET {keys} WHERE id = ?",
        (*fields.values(), score_id),
    )


def delete_score(score_id: int) -> None:
    get_db().execute("DELETE FROM score WHERE id = ?", (score_id,))


# ---------------- members ---------------------------------------------------
def list_members(score_id: int):
    return get_db().execute(
        "SELECT * FROM member WHERE score_id = ? ORDER BY position, id",
        (score_id,),
    ).fetchall()


def get_member(member_id: int):
    return get_db().execute(
        "SELECT * FROM member WHERE id = ?", (member_id,)
    ).fetchone()


def add_member(score_id: int, name: str, bells: list[int], position: int):
    db = get_db()
    cur = db.execute(
        "INSERT INTO member (score_id, name, position) VALUES (?, ?, ?)",
        (score_id, name, position),
    )
    member_id = cur.lastrowid
    set_capabilities(member_id, bells)
    return member_id


def set_capabilities(member_id: int, bells: list[int]) -> None:
    db = get_db()
    db.execute("DELETE FROM bell_capability WHERE member_id = ?", (member_id,))
    db.executemany(
        "INSERT INTO bell_capability (member_id, bell) VALUES (?, ?)",
        [(member_id, b) for b in sorted(set(bells))],
    )


def get_capabilities(member_id: int) -> list[int]:
    return [r["bell"] for r in get_db().execute(
        "SELECT bell FROM bell_capability WHERE member_id = ? ORDER BY bell",
        (member_id,),
    ).fetchall()]


def mark_exited(member_id: int, beat: int) -> None:
    get_db().execute(
        "UPDATE member SET exited = 1, exit_beat = ? WHERE id = ?",
        (beat, member_id),
    )


# ---------------- notes -----------------------------------------------------
def list_notes(score_id: int):
    return get_db().execute(
        "SELECT * FROM note WHERE score_id = ? ORDER BY ord, id",
        (score_id,),
    ).fetchall()


def get_note(note_id: int):
    return get_db().execute(
        "SELECT * FROM note WHERE id = ?", (note_id,)
    ).fetchone()


def count_notes(score_id: int) -> int:
    return get_db().execute(
        "SELECT COUNT(*) c FROM note WHERE score_id = ?", (score_id,)
    ).fetchone()["c"]


def add_note(score_id: int, ord_: int, bell: int, strike: int, stop: int):
    cur = get_db().execute(
        "INSERT INTO note (score_id, ord, bell, strike_beat, stop_beat) "
        "VALUES (?, ?, ?, ?, ?)",
        (score_id, ord_, bell, strike, stop),
    )
    return cur.lastrowid


def update_note(note_id: int, bell: int, strike: int, stop: int) -> None:
    get_db().execute(
        "UPDATE note SET bell = ?, strike_beat = ?, stop_beat = ? "
        "WHERE id = ?",
        (bell, strike, stop, note_id),
    )


def delete_note(note_id: int) -> None:
    get_db().execute("DELETE FROM note WHERE id = ?", (note_id,))


def renumber(score_id: int) -> None:
    rows = list_notes(score_id)
    for i, r in enumerate(rows, start=1):
        get_db().execute(
            "UPDATE note SET ord = ? WHERE id = ?", (i, r["id"])
        )


# ---------------- assignments -----------------------------------------------
def list_assignments(score_id: int):
    return get_db().execute(
        "SELECT a.* FROM assignment a JOIN note n ON n.id = a.note_id "
        "WHERE n.score_id = ?",
        (score_id,),
    ).fetchall()


def get_assignment(note_id: int):
    return get_db().execute(
        "SELECT * FROM assignment WHERE note_id = ?", (note_id,)
    ).fetchone()


def set_assignment(note_id: int, member_id: int, hand: str,
                   version: int, changed: int) -> None:
    db = get_db()
    db.execute("DELETE FROM assignment WHERE note_id = ?", (note_id,))
    db.execute(
        "INSERT INTO assignment (note_id, member_id, hand, version, changed) "
        "VALUES (?, ?, ?, ?, ?)",
        (note_id, member_id, hand, version, changed),
    )


# ---------------- rehearsal state -------------------------------------------
def set_note_state(note_id: int, state: str, **beats) -> None:
    fields = {"state": state, **beats}
    keys = ", ".join(f"{k} = ?" for k in fields)
    get_db().execute(
        f"UPDATE note SET {keys} WHERE id = ?", (*fields.values(), note_id)
    )


def add_log(score_id: int, note_id: int, action: str,
            member_id: Optional[int], hand: Optional[str],
            beat: int, version: int) -> None:
    get_db().execute(
        "INSERT INTO confirm_log (score_id, note_id, action, member_id, "
        "hand, beat, version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (score_id, note_id, action, member_id, hand, beat, version, utcnow()),
    )


def list_logs(score_id: int):
    return get_db().execute(
        "SELECT * FROM confirm_log WHERE score_id = ? ORDER BY id",
        (score_id,),
    ).fetchall()


def add_exit_event(score_id: int, member_id: int, beat: int,
                   version: int) -> None:
    get_db().execute(
        "INSERT INTO exit_event (score_id, member_id, beat, version, "
        "created_at) VALUES (?, ?, ?, ?, ?)",
        (score_id, member_id, beat, version, utcnow()),
    )


def list_exit_events(score_id: int):
    return get_db().execute(
        "SELECT * FROM exit_event WHERE score_id = ? ORDER BY id",
        (score_id,),
    ).fetchall()


# ---------------- offline batch submissions --------------------------------
def get_batch(score_id: int, batch_id: str):
    return get_db().execute(
        "SELECT * FROM batch_submission WHERE score_id = ? AND batch_id = ?",
        (score_id, batch_id),
    ).fetchone()


def add_batch(score_id: int, batch_id: str, actions: str,
              results: str) -> None:
    get_db().execute(
        "INSERT INTO batch_submission (score_id, batch_id, actions, results, "
        "created_at) VALUES (?, ?, ?, ?, ?)",
        (score_id, batch_id, actions, results, utcnow()),
    )


def get_processed_action(action_id: str):
    return get_db().execute(
        "SELECT * FROM processed_action WHERE action_id = ?", (action_id,)
    ).fetchone()


def add_processed_action(action_id: str, score_id: int, action: str,
                         detail: str) -> None:
    get_db().execute(
        "INSERT INTO processed_action (action_id, score_id, action, detail, "
        "created_at) VALUES (?, ?, ?, ?, ?)",
        (action_id, score_id, action, detail, utcnow()),
    )
