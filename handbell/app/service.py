"""Domain orchestration: issuing parts, rehearsal checks, exits, re-issuing."""
from __future__ import annotations

import json
from dataclasses import dataclass

from . import repo
from .db import transaction
from .solver import Member, Note, solve

MAX_NOTES = 32
MAX_MEMBERS = 6
MAX_BELL = 32


class DomainError(Exception):
    status = 400


class NotFoundError(DomainError):
    status = 404


class ConflictError(DomainError):
    status = 409


@dataclass
class IssueOutcome:
    feasible: bool
    version: int
    changes: int
    reason: str | None = None


# ---------------- input validation ------------------------------------------
def validate_note_payload(bell, strike, stop):
    try:
        bell, strike, stop = int(bell), int(strike), int(stop)
    except (TypeError, ValueError):
        raise DomainError("钟号和拍号必须是整数")
    if not (1 <= bell <= MAX_BELL):
        raise DomainError(f"钟号须在 1..{MAX_BELL} 之间")
    if strike < 1:
        raise DomainError("敲响拍必须 >= 1")
    if stop < strike:
        raise DomainError("止音拍不能早于敲响拍")
    return bell, strike, stop


def validate_bells(bells):
    if not isinstance(bells, list) or not bells:
        raise DomainError("每名队员至少要能奏一只钟")
    out = []
    for b in bells:
        try:
            b = int(b)
        except (TypeError, ValueError):
            raise DomainError("钟号必须是整数")
        if not (1 <= b <= MAX_BELL):
            raise DomainError(f"钟号须在 1..{MAX_BELL} 之间")
        out.append(b)
    if len(set(out)) != len(out):
        raise DomainError("队员能奏的钟号不能重复")
    return sorted(set(out))


# ---------------- solver input ----------------------------------------------
def _load_solver_inputs(score_id: int):
    note_rows = repo.list_notes(score_id)
    members_rows = repo.list_members(score_id)
    assignments = {a["note_id"]: a for a in repo.list_assignments(score_id)}

    notes: list[Note] = []
    for r in note_rows:
        if r["state"] in ("stopped", "early_stopped"):
            # finished notes are history: keep their log/assignment rows but
            # exclude them from future arrangement problems (the player may
            # since have exited).
            continue
        a = assignments.get(r["id"])
        fixed_member = fixed_hand = prev_member = prev_hand = None
        if r["state"] == "struck":
            # a ringing bell stays with the hand that struck it
            fixed_member, fixed_hand = a["member_id"], a["hand"]
        if a is not None:
            prev_member, prev_hand = a["member_id"], a["hand"]
        notes.append(Note(
            id=r["id"], ord=r["ord"], bell=r["bell"],
            strike=r["struck_beat"] if r["state"] == "struck"
            else r["strike_beat"],
            stop=r["stop_beat"],
            state=r["state"],
            fixed_member=fixed_member, fixed_hand=fixed_hand,
            prev_member=prev_member, prev_hand=prev_hand,
        ))

    members: list[Member] = []
    for m in members_rows:
        bells = frozenset(repo.get_capabilities(m["id"]))
        members.append(Member(
            id=m["id"], position=m["position"], name=m["name"],
            exited=bool(m["exited"]), bells=bells,
        ))
    return notes, members, note_rows, assignments


def _final_beat(note_rows) -> int:
    return max((r["stop_beat"] for r in note_rows), default=1)


# ---------------- issuing / re-issuing --------------------------------------
def issue_score(score_id: int) -> IssueOutcome:
    """First issue of a draft score."""
    score = repo.get_score(score_id)
    if score is None:
        raise NotFoundError("曲谱不存在")
    if score["status"] != "draft":
        raise ConflictError("曲谱已发谱，不能重复首发")
    if repo.count_notes(score_id) == 0:
        raise DomainError("还没有录入任何音符")
    if not repo.list_members(score_id):
        raise DomainError("还没有录入队员")

    notes, members, rows, _ = _load_solver_inputs(score_id)
    result = solve(notes, members)
    if not result.feasible:
        return IssueOutcome(False, 0, 0, result.reason)

    version = 1
    with transaction():
        for n in notes:
            member_id, hand = result.assignments[n.id]
            repo.set_assignment(n.id, member_id, hand, version, changed=0)
        repo.touch(score_id, status="active", current_version=version,
                   final_beat=_final_beat(rows))
    return IssueOutcome(True, version, result.changes)


def rebuild(score_id: int) -> IssueOutcome:
    """Re-arrange after an exit / an early stop.

    Struck notes keep their original hand; only *pending* notes may move.
    If a full assignment exists the new part is issued (version + 1) and the
    number of reassigned notes is minimised. Otherwise rehearsal pauses and
    no new notes are struck.
    """
    score = repo.get_score(score_id)
    if score is None:
        raise NotFoundError("曲谱不存在")
    if score["status"] not in ("active", "paused"):
        raise ConflictError(f"当前状态 {score['status']} 不能重排")

    notes, members, rows, old_assignments = _load_solver_inputs(score_id)
    result = solve(notes, members)
    with transaction():
        if not result.feasible:
            if score["status"] != "paused":
                repo.touch(score_id, status="paused")
            return IssueOutcome(False, score["current_version"], 0,
                                result.reason)

        new_version = score["current_version"] + 1
        changes = 0
        for n in notes:
            member_id, hand = result.assignments[n.id]
            old = old_assignments.get(n.id)
            if n.state == "pending":
                changed = 0
                if old is not None and (old["member_id"], old["hand"]) != (
                        member_id, hand):
                    changed = 1
                    changes += 1
                repo.set_assignment(n.id, member_id, hand, new_version,
                                    changed)
            else:
                # struck note: identical hand, preserved verbatim
                repo.set_assignment(n.id, member_id, hand, new_version, 0)
        repo.touch(score_id, status="active", current_version=new_version,
                   final_beat=_final_beat(rows))
    return IssueOutcome(True, new_version, changes)


# ---------------- rehearsal checks ------------------------------------------
def _require_score(score_id: int):
    score = repo.get_score(score_id)
    if score is None:
        raise NotFoundError("曲谱不存在")
    return score


def confirm_strike(score_id: int, note_id: int, client_version: int,
                   beat_override: int | None = None):
    score = _require_score(score_id)
    note = repo.get_note(note_id)
    if note is None or note["score_id"] != score_id:
        raise NotFoundError("音符不存在")
    if score["status"] == "draft":
        raise ConflictError("曲谱尚未发谱")
    if score["status"] == "complete":
        raise ConflictError("排练已结束")
    if score["status"] == "paused":
        raise ConflictError("暂停中：先停敲新音，等新谱排出后再敲")
    if int(client_version) != score["current_version"]:
        # stale strike confirmation for a reassigned note is rejected,
        # already verified actions stay untouched in confirm_log.
        raise ConflictError(
            "旧谱敲钟确认已拒收：该音符在新版分谱中已被改派，"
            "请刷新后按新谱核对（已核对的动作原样保留）"
        )
    if note["state"] != "pending":
        raise ConflictError("该音符已敲过")
    assignment = repo.get_assignment(note_id)
    if assignment is None:
        raise ConflictError("该音符还没有分谱指派")
    beat = score["current_beat"] if beat_override is None else beat_override
    with transaction():
        repo.set_note_state(note_id, "struck", struck_beat=beat,
                            confirmed_beat=beat)
        repo.add_log(score_id, note_id, "strike", assignment["member_id"],
                     assignment["hand"], beat, score["current_version"])
    return {"beat": beat, "version": score["current_version"]}


def confirm_stop(score_id: int, note_id: int, beat_override: int | None = None):
    score = _require_score(score_id)
    note = repo.get_note(note_id)
    if note is None or note["score_id"] != score_id:
        raise NotFoundError("音符不存在")
    if note["state"] != "struck":
        raise ConflictError("该音符当前不是响钟状态，不能止音")
    assignment = repo.get_assignment(note_id)
    beat = score["current_beat"] if beat_override is None else beat_override
    action = "early_stop" if beat < note["stop_beat"] else "stop"
    # stopping is done by the original hand; struck notes are never reassigned,
    # so even a client on an old version may confirm it.
    with transaction():
        repo.set_note_state(
            note_id,
            "early_stopped" if action == "early_stop" else "stopped",
            stopped_beat=beat,
        )
        repo.add_log(score_id, note_id, action, assignment["member_id"],
                     assignment["hand"], beat, score["current_version"])
    return {"beat": beat, "action": action,
            "version": score["current_version"]}


def _advance_blocked(score, notes) -> list[str]:
    """Actions due at or before the current beat that are not yet checked."""
    if score["status"] != "active":
        # paused: new strikes are suspended; the leader may walk pause beats
        return []
    beat = score["current_beat"]
    blocked = []
    for n in notes:
        if n["state"] == "pending" and n["strike_beat"] <= beat:
            blocked.append(f"音符 #{n['ord']}（钟{n['bell']}）该敲未敲")
        if n["state"] == "struck" and n["stop_beat"] <= beat:
            blocked.append(f"音符 #{n['ord']}（钟{n['bell']}）该止未止")
    return blocked


def advance_beat(score_id: int):
    score = _require_score(score_id)
    if score["status"] == "draft":
        raise ConflictError("曲谱尚未发谱")
    if score["status"] == "complete":
        raise ConflictError("排练已结束")

    beat = score["current_beat"]
    notes = repo.list_notes(score_id)
    blocked = _advance_blocked(score, notes)
    if blocked:
        raise ConflictError("本拍动作未核对完：" + "；".join(blocked))

    new_beat = beat + 1
    remaining = [n for n in notes if n["state"] in ("pending", "struck")]
    status = score["status"]
    if not remaining:
        status = "complete"
    with transaction():
        repo.touch(score_id, current_beat=new_beat, status=status)
    return {"beat": new_beat, "status": status}


def register_exit(score_id: int, member_id: int):
    score = _require_score(score_id)
    member = repo.get_member(member_id)
    if member is None or member["score_id"] != score_id:
        raise NotFoundError("队员不存在")
    if member["exited"]:
        raise ConflictError("该队员已退场")
    if score["status"] in ("draft", "complete"):
        raise ConflictError(f"当前状态 {score['status']} 不能报退场")

    beat = score["current_beat"]
    # exit marking and the following re-arrangement are one atomic unit:
    # rebuild() reuses this transaction via the savepoint-aware context.
    with transaction():
        repo.mark_exited(member_id, beat)
        repo.add_exit_event(score_id, member_id, beat,
                            score["current_version"])
        outcome = rebuild(score_id)
    return {
        "member": member["name"], "beat": beat,
        "feasible": outcome.feasible, "version": outcome.version,
        "changes": outcome.changes, "reason": outcome.reason,
    }


def retry_rebuild(score_id: int):
    score = _require_score(score_id)
    if score["status"] != "paused":
        raise ConflictError("只有暂停状态才能尝试重新排谱")
    return rebuild(score_id)


# ---------------- offline batch replay --------------------------------------
# The rehearsal page keeps working while a reply is in flight (or while the
# network is gone): clicks are queued with the beat/part version that was on
# screen, then replayed in click order in a single write request. Each action
# carries a client-generated id so that a lost reply can be re-sent safely,
# even after the service restarts.

_BATCH_TYPES = ("strike", "stop", "advance")


def _as_int(value, label: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise DomainError(f"{label}必须是整数")


def _require_batch_beat(score, action_beat: int) -> None:
    # "original beat" must match the official beat at apply time; if another
    # page already moved on, the backlog stops here instead of being squeezed
    # into a different beat.
    if action_beat != score["current_beat"]:
        raise ConflictError(
            f"与正式拍号不符：该动作记在第 {action_beat} 拍，"
            f"当前正式拍为第 {score['current_beat']} 拍"
        )


def _apply_batch_action(score_id: int, action: dict) -> dict:
    typ = action.get("type")
    if typ not in _BATCH_TYPES:
        raise DomainError("未知的补交动作类型")
    beat = _as_int(action.get("beat"), "拍号")

    score = _require_score(score_id)
    if score["status"] != "active":
        if score["status"] == "paused":
            raise ConflictError("排练已暂停，积压动作从此笔起停止入账")
        raise ConflictError(f"当前状态 {score['status']} 不能补交动作")
    _require_batch_beat(score, beat)

    if typ == "strike":
        note_id = _as_int(action.get("note_id"), "音符")
        version = _as_int(action.get("version"), "分谱版本号")
        result = confirm_strike(score_id, note_id, version,
                                beat_override=beat)
    elif typ == "stop":
        note_id = _as_int(action.get("note_id"), "音符")
        # struck notes are never reassigned, so a stop from an older part is
        # still valid; early vs due is decided by the action's own beat.
        result = confirm_stop(score_id, note_id, beat_override=beat)
    else:  # advance
        if action.get("version") is not None:
            ver = _as_int(action.get("version"), "分谱版本号")
            if ver != score["current_version"]:
                raise ConflictError("与正式分谱版本不符：分谱已更新")
        result = advance_beat(score_id)
    return {"type": typ, "result": result}


def submit_batch(score_id: int, batch_id: str, actions):
    """Apply an ordered backlog of offline actions in one request.

    * the whole batch is idempotent by ``batch_id``: a re-send (e.g. after a
      lost reply or a service restart) returns the stored result verbatim and
      never applies anything twice;
    * each action is additionally idempotent by ``action_id`` so a backlog
      re-packed under a new batch id is still recognised;
    * actions are applied in click order at their original beats; the first
      action that no longer matches the official beat/part, or arrives while
      the rehearsal is paused, stops the replay from that action onwards while
      everything already applied stays committed.
    """
    _require_score(score_id)
    if not isinstance(batch_id, str) or not batch_id.strip():
        raise DomainError("缺少批次号 batch_id")
    batch_id = batch_id.strip()
    if not isinstance(actions, list) or not actions:
        raise DomainError("补交批次不能为空")
    for a in actions:
        if not isinstance(a, dict):
            raise DomainError("补交动作格式必须为对象")
        if not isinstance(a.get("action_id"), str) or not a["action_id"]:
            raise DomainError("每个补交动作都要带 action_id")

    with transaction(immediate=True):
        stored = repo.get_batch(score_id, batch_id)
        if stored is not None:
            out = json.loads(stored["results"])
            out["replayed"] = True
            return out

        applied = []
        stopped = None
        for idx, action in enumerate(actions):
            action_id = action["action_id"]
            prev = repo.get_processed_action(action_id)
            if prev is not None:
                detail = json.loads(prev["detail"])
                if prev["score_id"] != score_id or detail.get("type") != \
                        action.get("type"):
                    stopped = {"index": idx, "action_id": action_id,
                               "error": "动作编号已被另一笔动作使用"}
                    break
                # already booked earlier: return its original outcome
                applied.append({"action_id": action_id, "ok": True,
                                "deduped": True, **detail})
                continue
            try:
                with transaction():
                    detail = _apply_batch_action(score_id, action)
                    repo.add_processed_action(
                        action_id, score_id, action["type"],
                        json.dumps(detail, ensure_ascii=False))
            except DomainError as err:
                stopped = {"index": idx, "action_id": action_id,
                           "error": str(err)}
                break
            applied.append({"action_id": action_id, "ok": True, **detail})

        unprocessed = actions[stopped["index"]:] if stopped else []
        final = repo.get_score(score_id)
        out = {
            "ok": True,
            "batch_id": batch_id,
            "replayed": False,
            "applied": applied,
            "stopped": stopped,
            "unprocessed": unprocessed,
            "beat": final["current_beat"],
            "version": final["current_version"],
            "status": final["status"],
        }
        repo.add_batch(score_id, batch_id, json.dumps(actions),
                       json.dumps(out, ensure_ascii=False))
    return out


# ---------------- view models ------------------------------------------------
def rehearsal_view(score_id: int):
    score = _require_score(score_id)
    notes = repo.list_notes(score_id)
    assignments = {a["note_id"]: a for a in repo.list_assignments(score_id)}
    members = {m["id"]: m for m in repo.list_members(score_id)}
    beat = score["current_beat"]

    def note_vm(n):
        a = assignments.get(n["id"])
        m = members[a["member_id"]] if a else None
        return {
            "id": n["id"], "ord": n["ord"], "bell": n["bell"],
            "strike_beat": n["strike_beat"], "stop_beat": n["stop_beat"],
            "state": n["state"],
            "struck_beat": n["struck_beat"],
            "stopped_beat": n["stopped_beat"],
            "member_id": a["member_id"] if a else None,
            "member_name": m["name"] if m else None,
            "exited": bool(m["exited"]) if m else False,
            "hand": a["hand"] if a else None,
            "changed": bool(a["changed"]) if a else False,
            "assignment_version": a["version"] if a else None,
        }

    vms = [note_vm(n) for n in notes]
    due_strikes = [v for v in vms if v["state"] == "pending"
                   and v["strike_beat"] <= beat]
    due_stops = [v for v in vms if v["state"] == "struck"
                 and v["stop_beat"] <= beat]
    ringing = [v for v in vms if v["state"] == "struck"
               and v["stop_beat"] > beat]
    upcoming = sorted(
        (v for v in vms if v["state"] == "pending"
         and v["strike_beat"] > beat),
        key=lambda v: (v["strike_beat"], v["ord"]),
    )

    parts = []
    for m in repo.list_members(score_id):
        hands = {"L": [], "R": []}
        for v in vms:
            if v["member_id"] == m["id"] and v["hand"] in hands:
                hands[v["hand"]].append(v)
        for h in hands:
            hands[h].sort(key=lambda v: (v["strike_beat"], v["ord"]))
        parts.append({
            "member_id": m["id"], "name": m["name"],
            "exited": bool(m["exited"]), "exit_beat": m["exit_beat"],
            "bells": repo.get_capabilities(m["id"]),
            "left": hands["L"], "right": hands["R"],
        })

    return {
        "score": dict(score),
        "version": score["current_version"],
        "beat": beat,
        "due_strikes": due_strikes,
        "due_stops": due_stops,
        "ringing": ringing,
        "upcoming": upcoming,
        "parts": parts,
        "notes": vms,
        "members": [dict(m, bells=repo.get_capabilities(m["id"]))
                    for m in repo.list_members(score_id)],
        "logs": [dict(r) for r in repo.list_logs(score_id)],
        "exit_events": [dict(r)
                        for r in repo.list_exit_events(score_id)],
    }
