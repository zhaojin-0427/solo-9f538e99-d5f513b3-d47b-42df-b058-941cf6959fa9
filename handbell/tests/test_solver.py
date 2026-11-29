"""Unit tests for the assignment solver constraints.

Run: python -I tests/test_solver.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.solver import Note, Member, solve, same_hand_compatible  # noqa: E402


def m(mid, bells, exited=False):
    return Member(id=mid, position=mid, name=f"M{mid}",
                  exited=exited, bells=frozenset(bells))


def note(nid, bell, s, t, state="pending", fixed=None, prev=None):
    return Note(id=nid, ord=nid, bell=bell, strike=s, stop=t, state=state,
                fixed_member=fixed[0] if fixed else None,
                fixed_hand=fixed[1] if fixed else None,
                prev_member=prev[0] if prev else None,
                prev_hand=prev[1] if prev else None)


PASS, FAIL = 0, 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


def test_same_bell_overlap_unsolvable():
    print("test_same_bell_overlap_unsolvable")
    members = [m(1, [1, 2]), m(2, [1, 2])]
    notes = [note(1, 1, 1, 3), note(2, 1, 2, 4)]
    r = solve(notes, members)
    check("overlap rejected", not r.feasible)
    check("reason mentions bell", "钟 1" in (r.reason or ""), r.reason)


def test_change_bell_needs_free_beat():
    print("test_change_bell_needs_free_beat")
    # two different bells back-to-back with no whole free beat,
    # and only one member -> one hand chain is impossible (2 hands can
    # cover them though), build a case that forces the same hand.
    check("adjacent different bells incompatible on one hand",
          not same_hand_compatible(note(1, 1, 1, 2), note(2, 2, 3, 4)))
    check("one free beat between different bells ok",
          same_hand_compatible(note(1, 1, 1, 2), note(2, 2, 4, 5)))
    check("same bell re-strike after stop needs no gap",
          same_hand_compatible(note(1, 1, 1, 2), note(2, 1, 3, 4)))
    check("overlapping intervals never compatible",
          not same_hand_compatible(note(1, 1, 1, 3), note(2, 2, 2, 4)))


def test_capability_and_exited():
    print("test_capability_and_exited")
    members = [m(1, [1]), m(2, [2], exited=True)]
    # bell 2 only the exited member can play -> no domain
    notes = [note(1, 2, 1, 2)]
    r = solve(notes, members)
    check("exited member cannot take new note", not r.feasible)
    notes = [note(1, 1, 1, 2)]
    r = solve(notes, members)
    check("capable active member assigned",
          r.feasible and r.assignments[1][0] == 1)


def test_two_hands_per_member():
    print("test_two_hands_per_member")
    members = [m(1, [1, 2])]
    notes = [note(1, 1, 1, 4), note(2, 2, 1, 4)]
    r = solve(notes, members)
    check("two simultaneous bells fit L+R of one member",
          r.feasible and len(set(r.assignments.values())) == 2)
    notes.append(note(3, 1, 1, 2))  # overlaps note 1 on bell 1
    r = solve(notes, members)
    check("third overlapping bell impossible", not r.feasible)


def test_minimal_reassignment():
    print("test_minimal_reassignment")
    members = [m(1, [1, 2]), m(2, [1, 2])]
    # previous issue: both notes on member 1 (L then R-ish, disjoint bells)
    notes = [
        note(1, 1, 1, 2, prev=(1, "L")),
        note(2, 2, 4, 5, prev=(1, "L")),
    ]
    r = solve(notes, members)
    check("previous assignments preserved (0 changes)",
          r.feasible and r.changes == 0 and
          r.assignments[1] == (1, "L") and r.assignments[2] == (1, "L"))

    # now note 1 is ringing, member 1 exits; note 2 must move and the
    # solver picks the cheapest move (single reassignment to member 2).
    notes2 = [
        note(1, 1, 1, 5, state="struck", fixed=(1, "L"), prev=(1, "L")),
        note(2, 2, 4, 6, prev=(1, "L")),
    ]
    r = solve(notes2, [m(1, [1, 2], exited=True), m(2, [1, 2])])
    check("struck note keeps original hand after exit",
          r.feasible and r.assignments[1] == (1, "L"))
    check("only pending note is reassigned (cost 1)",
          r.changes == 1 and r.assignments[2][0] == 2)


def test_free_beat_chain_feasibility():
    print("test_free_beat_chain_feasibility")
    members = [m(1, [1, 2, 3])]
    # bell1 [1,2], bell2 [4,5] -> one free beat 3: feasible on one hand
    r = solve([note(1, 1, 1, 2), note(2, 2, 4, 5)], members)
    check("chain with free beat feasible", r.feasible)
    # bell1 [1,2], bell2 [3,4] -> no free beat: hand L impossible,
    # but hand R can take the second -> still feasible across two hands
    r = solve([note(1, 1, 1, 2), note(2, 2, 3, 4), note(3, 3, 3, 4)],
              members)
    check("three notes at beat 3 exceed two hands",
          not r.feasible)


def test_deterministic_tie_break():
    print("test_deterministic_tie_break")
    members = [m(1, [1]), m(2, [1])]
    r1 = solve([note(1, 1, 1, 2)], members)
    r2 = solve([note(1, 1, 1, 2)], members)
    check("deterministic assignment across runs",
          r1.assignments == r2.assignments and
          r1.assignments[1] == (1, "L"))


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items())
               if k.startswith("test_") and callable(v)]:
        fn()
    print(f"\nsolver tests: {PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)
