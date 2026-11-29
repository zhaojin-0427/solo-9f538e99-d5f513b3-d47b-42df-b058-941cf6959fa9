"""End-to-end HTTP tests for rehearsal workflows.

Run: python -I tests/test_app.py
Scenarios covered:
  1. input limits and validation (32 notes / 6 members)
  2. first issue builds L/R parts; no-free-beat change-of-bell unsolvable
  3. beat-by-beat strike/stop checks; beat advance is blocked until checked
  4. exit while a long note is still ringing: struck bells keep the original
     hand, pending notes are re-arranged with minimum changes
  5. no-solution -> rehearsal pauses, new strikes rejected, early stops still
     registered on pause beats, then retry re-issues a new version
  6. stale (old-version) strike confirmations for reassigned notes are
     rejected while already verified actions remain in the log
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402

PASS, FAIL = 0, 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} :: {detail}")


class Client:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        db = os.path.join(self.tmp.name, "test.sqlite3")
        app = create_app({"TESTING": True, "DATABASE": db})
        self.c = app.test_client()

    def post(self, path, body=None):
        return self.req("POST", path, body)

    def put(self, path, body=None):
        return self.req("PUT", path, body)

    def get(self, path):
        return self.req("GET", path)

    def delete(self, path):
        return self.req("DELETE", path)

    def req(self, method, path, body=None):
        fn = getattr(self.c, method.lower())
        resp = fn(path, json=body)
        data = resp.get_json(silent=True)
        return resp.status_code, data or {}

    def view(self, sid):
        _, data = self.get(f"/api/scores/{sid}")
        return data


def note_id(view, ord_):
    return next(n["id"] for n in view["notes"] if n["ord"] == ord_)


def member_id(view, name):
    return next(m["id"] for m in view["members"] if m["name"] == name)


# ---------------------------------------------------------------------------
def test_validation_and_limits():
    print("test_validation_and_limits")
    cl = Client()
    _, r = cl.post("/api/scores", {"title": "限值测试"})
    sid = r["id"]
    sc, _ = cl.post(f"/api/scores/{sid}/members",
                    {"name": "甲", "bells": [1]})
    check("member created", sc == 201)
    bad = [
        ({"name": "x", "bells": []}, "empty bells"),
        ({"name": "x", "bells": [0]}, "bell out of range"),
        ({"name": "x", "bells": [1, 1]}, "duplicate bells"),
    ]
    for body, label in bad:
        code, data = cl.post(f"/api/scores/{sid}/members", body)
        check(f"reject {label}", code == 400, data)
    code, data = cl.post(f"/api/scores/{sid}/notes",
                         {"bell": 1, "strike_beat": 3, "stop_beat": 2})
    check("stop before strike rejected", code == 400, data)
    code, _ = cl.post(f"/api/scores/{sid}/notes",
                      {"bell": 33, "strike_beat": 1, "stop_beat": 2})
    check("bell > 32 rejected", code == 400)

    # 32-note cap
    for i in range(32):
        code, _ = cl.post(f"/api/scores/{sid}/notes",
                          {"bell": 1, "strike_beat": 1 + i * 3,
                           "stop_beat": 2 + i * 3})
    check("32 notes accepted", code == 201)
    code, data = cl.post(f"/api/scores/{sid}/notes",
                         {"bell": 1, "strike_beat": 200, "stop_beat": 201})
    check("33rd note rejected", code == 400, data)

    # 6-member cap
    for i in range(5):
        code, _ = cl.post(f"/api/scores/{sid}/members",
                          {"name": f"队{i}", "bells": [1]})
    check("6 members accepted", code == 201)
    code, data = cl.post(f"/api/scores/{sid}/members",
                         {"name": "第七人", "bells": [1]})
    check("7th member rejected", code == 400, data)


def test_issue_unsolvable_free_beat():
    print("test_issue_unsolvable_free_beat")
    cl = Client()
    _, r = cl.post("/api/scores", {"title": "无解换钟"})
    sid = r["id"]
    cl.post(f"/api/scores/{sid}/members", {"name": "甲", "bells": [1, 2, 3]})
    # three different bells all struck on beat 3 -> only two hands
    for bell in (1, 2, 3):
        cl.post(f"/api/scores/{sid}/notes",
                {"bell": bell, "strike_beat": 3, "stop_beat": 4})
    code, data = cl.post(f"/api/scores/{sid}/issue")
    check("unsolvable issue stays draft (no version)",
          code == 200 and data["ok"] is False and data["version"] == 0, data)
    v = cl.view(sid)
    check("score still draft", v["score"]["status"] == "draft", v["score"])


def test_full_rehearsal_with_exit_and_pause():
    print("test_full_rehearsal_with_exit_and_pause")
    cl = Client()
    code, r = cl.post("/api/scores/demo")
    sid = r["id"]
    check("demo score created", code == 201)

    # ---- first issue -----------------------------------------------------
    code, r = cl.post(f"/api/scores/{sid}/issue")
    check("first issue feasible", r["ok"] and r["version"] == 1
          and r["changes"] == 0, r)
    v = cl.view(sid)
    check("status active", v["score"]["status"] == "active")
    check("every note assigned",
          all(n["member_name"] for n in v["notes"]))
    # n1 bell1 and n2 bell2 both on 甲's L/R hands
    n1, n2 = next(n for n in v["notes"] if n["ord"] == 1), \
             next(n for n in v["notes"] if n["ord"] == 2)
    check("simultaneous bells use different hands of 甲",
          n1["member_name"] == "甲" and n2["member_name"] == "甲"
          and n1["hand"] != n2["hand"], (n1, n2))
    # parts view shows left and right lines
    part_jia = next(p for p in v["parts"] if p["name"] == "甲")
    check("part split into left/right staves",
          len(part_jia["left"]) >= 1 and len(part_jia["right"]) >= 1)

    # ---- beat 1: strike n1 ----------------------------------------------
    id1 = note_id(cl.view(sid), 1)
    code, data = cl.post(f"/api/notes/{id1}/strike", {"version": 1})
    check("strike confirmed at beat 1", code == 200 and data["beat"] == 1)
    # stale version strike is rejected
    code, data = cl.post(f"/api/notes/{id1}/strike", {"version": 99})
    check("stale strike rejected", code == 409 and "旧谱" in data["error"])
    code, data = cl.post(f"/api/scores/{sid}/advance")
    check("advance to beat 2 after check", code == 200 and data["beat"] == 2)

    # ---- beat 2: strike n2, then advance --------------------------------
    id2 = note_id(cl.view(sid), 2)
    cl.post(f"/api/notes/{id2}/strike", {"version": 1})
    code, _ = cl.post(f"/api/scores/{sid}/advance")
    check("advance to beat 3", code == 200)

    # ---- beat 3: advance blocked until n3 struck and n1 stopped ---------
    code, data = cl.post(f"/api/scores/{sid}/advance")
    check("advance blocked with pending strike/stop",
          code == 409 and "未核对完" in data["error"], data)
    id3 = note_id(cl.view(sid), 3)
    cl.post(f"/api/notes/{id3}/strike", {"version": 1})
    code, data = cl.post(f"/api/scores/{sid}/advance")
    check("still blocked: n1 stop due", code == 409, data)
    cl.post(f"/api/notes/{id1}/stop")
    n1v = next(n for n in cl.view(sid)["notes"] if n["ord"] == 1)
    check("n1 stopped at beat 3 by original hand",
          n1v["state"] == "stopped" and n1v["stopped_beat"] == 3)
    code, _ = cl.post(f"/api/scores/{sid}/advance")
    check("advance to beat 4", code == 200)
    # n2 and n3 stop due at beat 4
    cl.post(f"/api/notes/{note_id(cl.view(sid), 2)}/stop")
    cl.post(f"/api/notes/{note_id(cl.view(sid), 3)}/stop")
    code, _ = cl.post(f"/api/scores/{sid}/advance")
    check("advance to beat 5", code == 200)

    # ---- beat 5: n4 (bell5) and n5 (bell1) strike -----------------------
    v5 = cl.view(sid)
    id4, id5 = note_id(v5, 4), note_id(v5, 5)
    cl.post(f"/api/notes/{id4}/strike", {"version": 1})
    cl.post(f"/api/notes/{id5}/strike", {"version": 1})
    code, _ = cl.post(f"/api/scores/{sid}/advance")
    check("advance to beat 6", code == 200)
    # n4 stop due at beat 6; n5 keeps ringing until beat 8
    cl.post(f"/api/notes/{note_id(cl.view(sid), 4)}/stop")
    code, _ = cl.post(f"/api/scores/{sid}/advance")
    check("advance to beat 7", code == 200)

    # ---- beat 7: 丙 exits while n6 can ring and n7 (bell6) is pending ---
    v7 = cl.view(sid)
    id6, id7 = note_id(v7, 6), note_id(v7, 7)
    bing = member_id(v7, "丙")
    # strike n6 now (bell 5, planned stop at 8); it rings through the exit
    code, data = cl.post(f"/api/notes/{id6}/strike", {"version": 1})
    check("n6 struck before exit", code == 200)
    code, data = cl.post(
        f"/api/scores/{sid}/members/{bing}/exit")
    check("exit registered at beat 7", code == 200 and data["beat"] == 7)
    check("rearrangement infeasible -> paused",
          data["feasible"] is False, data)
    vp = cl.view(sid)
    check("score paused, version unchanged",
          vp["score"]["status"] == "paused"
          and vp["version"] == 1, vp["score"])
    n6v = next(n for n in vp["notes"] if n["ord"] == 6)
    n7v = next(n for n in vp["notes"] if n["ord"] == 7)
    check("ringing n6 keeps 丙's original hand",
          n6v["member_name"] == "丙" and n6v["state"] == "struck", n6v)
    check("pending n7 keeps original beat 7 (not renumbered)",
          n7v["strike_beat"] == 7 and n7v["state"] == "pending")

    # new strikes are rejected while paused
    code, data = cl.post(f"/api/notes/{id7}/strike", {"version": 1})
    check("new strike rejected while paused",
          code == 409 and "暂停" in data["error"], data)

    # early stops of ringing bells on pause beats are still allowed
    code, data = cl.post(f"/api/notes/{id6}/stop")
    check("early stop of n6 registered on pause beat",
          code == 200 and data["action"] == "early_stop", data)
    code, data = cl.post(f"/api/notes/{id5}/stop")
    check("n5 (long note, planned stop beat 8) early stop works too",
          code == 200 and data["action"] == "early_stop", data)

    # walk a pause beat without any checks
    code, data = cl.post(f"/api/scores/{sid}/advance")
    check("pause beat advances freely", code == 200 and data["beat"] == 8)

    # retry still unsolvable: bell 6 can only be played by the exited 丙.
    code, data = cl.post(f"/api/scores/{sid}/rebuild")
    check("retry without lineup change still fails",
          code == 200 and data["ok"] is False, data)
    # leader expands 甲's capabilities to cover bell 6, then retry
    jia = member_id(vp, "甲")
    code, _ = cl.put(f"/api/members/{jia}/bells",
                     {"bells": [1, 2, 6]})
    check("capability update accepted mid-rehearsal", code == 200)
    code, data = cl.post(f"/api/scores/{sid}/rebuild")
    check("retry succeeds with new version",
          code == 200 and data["ok"] and data["version"] == 2, data)
    check("exactly one pending note reassigned", data["changes"] == 1, data)
    vr = cl.view(sid)
    check("status back to active", vr["score"]["status"] == "active")
    n7r = next(n for n in vr["notes"] if n["ord"] == 7)
    check("n7 reassigned to 甲, marked changed, on v2",
          n7r["member_name"] == "甲" and n7r["changed"]
          and n7r["assignment_version"] == 2, n7r)
    n6r = next(n for n in vr["notes"] if n["ord"] == 6)
    check("struck n6 assignment preserved verbatim (not marked changed)",
          n6r["member_name"] == "丙" and not n6r["changed"], n6r)

    # stale v1 confirmation for the reassigned note is rejected
    code, data = cl.post(f"/api/notes/{id7}/strike", {"version": 1})
    check("old-version strike on reassigned note rejected",
          code == 409 and "旧谱" in data["error"], data)
    # current-version strike accepted
    code, data = cl.post(f"/api/notes/{id7}/strike", {"version": 2})
    check("v2 strike accepted", code == 200, data)

    # verified history untouched: log still contains all earlier actions
    logs = cl.view(sid)["logs"]
    actions = [(l["action"], l["beat"], l["version"]) for l in logs]
    check("strike history preserved across versions",
          ("strike", 1, 1) in actions and ("strike", 7, 1) in actions
          and ("early_stop", 7, 1) in actions, actions)
    check("new strike logged against v2", ("strike", 8, 2) in actions)

    # finish the piece: n7 planned stop is beat 8
    code, data = cl.post(f"/api/scores/{sid}/advance")
    check("advance blocked until n7 stopped", code == 409, data)
    cl.post(f"/api/notes/{id7}/stop")
    code, data = cl.post(f"/api/scores/{sid}/advance")
    check("score completes after last stop",
          code == 200 and data["status"] == "complete", data)


def test_exit_with_feasible_rearrangement():
    print("test_exit_with_feasible_rearrangement")
    cl = Client()
    _, r = cl.post("/api/scores", {"title": "顺利重排"})
    sid = r["id"]
    cl.post(f"/api/scores/{sid}/members", {"name": "甲", "bells": [1, 2]})
    cl.post(f"/api/scores/{sid}/members", {"name": "乙", "bells": [1, 2]})
    # well-spaced notes so a single member can cover everything
    for i, bell in enumerate((1, 2, 1, 2), start=1):
        cl.post(f"/api/scores/{sid}/notes",
                {"bell": bell, "strike_beat": i * 3 - 2,
                 "stop_beat": i * 3 - 1})
    cl.post(f"/api/scores/{sid}/issue")
    v = cl.view(sid)
    # all notes originally go to 甲 (position first)
    check("initial issue prefers first member",
          all(n["member_name"] == "甲" for n in v["notes"]))
    # strike note 1 at beat 1, then 乙... instead: 甲 exits at end of beat 1
    id1 = note_id(v, 1)
    cl.post(f"/api/notes/{id1}/strike", {"version": 1})
    jia = member_id(v, "甲")
    code, data = cl.post(
        f"/api/scores/{sid}/members/{jia}/exit")
    check("feasible exit re-issues immediately",
          data["feasible"] and data["version"] == 2, data)
    v2 = cl.view(sid)
    n1 = next(n for n in v2["notes"] if n["ord"] == 1)
    rest = [n for n in v2["notes"] if n["ord"] > 1]
    check("struck note stays with exited 甲 until stopped",
          n1["member_name"] == "甲" and n1["state"] == "struck")
    check("all pending notes moved to 乙",
          all(n["member_name"] == "乙" for n in rest))
    check("three reassignments counted", data["changes"] == 3, data)
    # the exited member still performs the stop
    cl.post(f"/api/notes/{id1}/stop")
    v3 = cl.view(sid)
    check("exited member allowed to stop own ringing bell",
          next(n for n in v3["notes"] if n["ord"] == 1)["state"]
          in ("stopped", "early_stopped"))


if __name__ == "__main__":
    for fn in [v for k, v in sorted(globals().items())
               if k.startswith("test_") and callable(v)]:
        fn()
    print(f"\napp tests: {PASS} passed, {FAIL} failed")
    sys.exit(1 if FAIL else 0)
