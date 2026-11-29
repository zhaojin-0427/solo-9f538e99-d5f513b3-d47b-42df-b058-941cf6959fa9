"""Handbell assignment solver.

Domain rules (beats are integer points; a hand ringing a note is occupied on
every beat of the closed interval [strike_beat, stop_beat]):

* Each bell may be held by at most one hand at a time: two notes on the same
  bell need disjoint intervals (``t_a < s_b`` or ``t_b < s_a``).
* A ringing bell must be stopped by the very hand that struck it, so a struck
  note keeps its (member, hand) until it is stopped.
* Before a hand changes to a *different* bell it must be completely free for
  one whole beat: for different bells ``s_b >= t_a + 2`` (or symmetrically).
  Re-striking the same bell only needs the intervals to be disjoint.
* A note can only be given to an active member whose capability list contains
  the bell; each member has two hands (L and R).
* Exited members never take new notes; they only stop the bells they already
  rang.

The solver minimises the number of *pending* notes whose assignment changes
compared with the previously issued part, using branch-and-bound with a
deterministic tie-break.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

NODE_LIMIT = 500_000


@dataclass(frozen=True)
class Note:
    id: int
    ord: int
    bell: int
    strike: int
    stop: int
    state: str
    fixed_member: Optional[int] = None  # present for already struck notes
    fixed_hand: Optional[str] = None
    prev_member: Optional[int] = None   # assignment from the issued version
    prev_hand: Optional[str] = None

    @property
    def fixed(self) -> bool:
        return self.fixed_member is not None


@dataclass(frozen=True)
class Member:
    id: int
    position: int
    name: str
    exited: bool
    bells: frozenset


def intervals_disjoint(a: Note, b: Note) -> bool:
    return a.stop < b.strike or b.stop < a.strike


def change_bells_ok(a: Note, b: Note) -> bool:
    """One whole free beat between two different bells on one hand."""
    return b.strike >= a.stop + 2 or a.strike >= b.stop + 2


def same_hand_compatible(a: Note, b: Note) -> bool:
    if not intervals_disjoint(a, b):
        return False
    if a.bell == b.bell:
        return True  # re-striking the same bell needs no extra free beat
    return change_bells_ok(a, b)


@dataclass
class SolveResult:
    feasible: bool
    assignments: dict          # note_id -> (member_id, hand)
    changes: int
    reason: Optional[str] = None
    node_limit_hit: bool = False


def solve(notes: list[Note], members: list[Member]) -> SolveResult:
    notes = sorted(notes, key=lambda n: n.ord)
    active_members = [m for m in members if not m.exited]
    member_by_id = {m.id: m for m in members}

    # --- global checks -----------------------------------------------------
    by_bell: dict[int, list[Note]] = {}
    for n in notes:
        by_bell.setdefault(n.bell, []).append(n)
    for bell, group in by_bell.items():
        group_sorted = sorted(group, key=lambda n: (n.strike, n.stop))
        for i in range(len(group_sorted) - 1):
            a, b = group_sorted[i], group_sorted[i + 1]
            if not intervals_disjoint(a, b):
                return SolveResult(
                    False, {}, 0,
                    f"钟 {bell} 在第 {b.strike} 拍与前一个响钟时段重叠"
                    f"（{a.strike}-{a.stop} 拍 vs {b.strike}-{b.stop} 拍），"
                    "同一时间只能由一只手使用",
                )

    fixed: dict[int, tuple[int, str]] = {}
    variables: list[Note] = []
    for n in notes:
        if n.fixed:
            fixed[n.id] = (n.fixed_member, n.fixed_hand)
        else:
            variables.append(n)

    # --- domains -----------------------------------------------------------
    def domain(n: Note) -> list[tuple[int, str]]:
        out: list[tuple[int, str]] = []
        for m in sorted(active_members, key=lambda m: m.position):
            if n.bell not in m.bells:
                continue
            for hand in ("L", "R"):
                out.append((m.id, hand))
        # keep the previous assignment first so ties preserve old parts
        out.sort(key=lambda c: (
            0 if (n.prev_member, n.prev_hand) == c else 1,
            next(m.position for m in active_members if m.id == c[0]),
            c[1],
        ))
        return out

    domains: dict[int, list[tuple[int, str]]] = {}
    for n in variables:
        d = domain(n)
        if not d:
            return SolveResult(
                False, {}, 0,
                f"音符 #{n.ord}（钟 {n.bell}，第 {n.strike} 拍敲）"
                "没有在场且能奏该钟的队员可承担",
            )
        domains[n.id] = d

    # most constrained note first, then chronological order
    variables.sort(key=lambda n: (len(domains[n.id]), n.strike, n.ord))

    # --- pairwise compatibility -------------------------------------------
    def compatible(n: Note, choice: tuple[int, str],
                   assigned: dict[int, tuple[int, str]]) -> Optional[str]:
        member_id, hand = choice
        for other_id, other_choice in assigned.items():
            other = next(x for x in notes if x.id == other_id)
            if other_choice == (member_id, hand):
                if not same_hand_compatible(n, other):
                    if n.bell == other.bell:
                        return "同一只手的同钟时段冲突"
                    return (
                        f"换钟前手须空出一整拍：音符 #{n.ord} 与 "
                        f"#{other.ord} 在 {member_by_id[member_id].name}"
                        f" 的 {'左' if hand == 'L' else '右'} 手间隔不足"
                    )
        return None

    # --- branch and bound --------------------------------------------------
    best: Optional[dict[int, tuple[int, str]]] = None
    best_cost = sum(1 for n in variables) + 1
    nodes = 0
    limit_hit = False

    def change_cost(n: Note, choice: tuple[int, str]) -> int:
        if n.prev_member is None:
            return 0  # first ever assignment is not a reassignment
        return 0 if (n.prev_member, n.prev_hand) == choice else 1

    def backtrack(i: int, assigned: dict[int, tuple[int, str]],
                  cost: int) -> None:
        nonlocal best, best_cost, nodes, limit_hit
        if limit_hit:
            return
        nodes += 1
        if nodes > NODE_LIMIT:
            limit_hit = True
            return
        if cost >= best_cost:
            return
        if i == len(variables):
            best = dict(assigned)
            best_cost = cost
            return
        n = variables[i]
        for choice in domains[n.id]:
            err = compatible(n, choice, assigned)
            if err is not None:
                continue
            assigned[n.id] = choice
            backtrack(i + 1, assigned, cost + change_cost(n, choice))
            del assigned[n.id]

    backtrack(0, dict(fixed), 0)

    if limit_hit and best is None:
        return SolveResult(False, {}, 0, "搜索空间过大，未能在限额内求出排法",
                           node_limit_hit=True)
    if best is None:
        return SolveResult(False, {}, 0, "在现有在场队员与约束下无可行分谱")
    return SolveResult(True, dict(best), best_cost)
