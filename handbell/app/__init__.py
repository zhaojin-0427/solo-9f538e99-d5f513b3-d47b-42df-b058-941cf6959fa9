"""Flask application factory and HTTP routes."""
from __future__ import annotations

import os

from flask import (Flask, abort, jsonify, redirect, render_template, request,
                   url_for)

from . import repo, service
from .db import init_app
from .service import (ConflictError, DomainError, MAX_BELL, MAX_MEMBERS,
                      MAX_NOTES, validate_bells, validate_note_payload)


def create_app(test_config=None) -> Flask:
    app = Flask(__name__)
    app.config.from_mapping(
        DATABASE=os.environ.get(
            "HANDBELL_DB", "/data/handbell.sqlite3"),
    )
    app.json.ensure_ascii = False
    if test_config:
        app.config.update(test_config)

    init_app(app)

    register_error_handlers(app)
    register_page_routes(app)
    register_api_routes(app)
    return app


def register_error_handlers(app):
    @app.errorhandler(DomainError)
    def handle_domain(err):
        return jsonify({"ok": False, "error": str(err)}), err.status

    @app.errorhandler(404)
    def handle_404(err):
        if request.path.startswith("/api/"):
            return jsonify({"ok": False, "error": "资源不存在"}), 404
        return render_template("404.html"), 404


def register_page_routes(app):
    @app.get("/")
    def index():
        return render_template("index.html", scores=repo.list_scores())

    @app.get("/scores/<int:score_id>")
    def score_page(score_id):
        if repo.get_score(score_id) is None:
            abort(404)
        return render_template("score.html", score_id=score_id)


def register_api_routes(app):
    api = "/api"

    # ---------------- scores ----------------------------------------------
    @app.post(f"{api}/scores")
    def create_score():
        data = request.get_json(silent=True) or {}
        title = (data.get("title") or "").strip()
        if not title:
            raise DomainError("曲谱标题不能为空")
        sid = repo.create_score(title)
        return jsonify({"ok": True, "id": sid}), 201

    @app.delete(f"{api}/scores/<int:sid>")
    def remove_score(sid):
        if repo.get_score(sid) is None:
            abort(404)
        repo.delete_score(sid)
        return jsonify({"ok": True})

    @app.get(f"{api}/scores/<int:sid>")
    def get_score(sid):
        return jsonify(service.rehearsal_view(sid))

    @app.post(f"{api}/scores/demo")
    def create_demo():
        sid = build_demo_score()
        return jsonify({"ok": True, "id": sid}), 201

    # ---------------- members ---------------------------------------------
    @app.post(f"{api}/scores/<int:sid>/members")
    def add_member(sid):
        score = repo.get_score(sid)
        if score is None:
            abort(404)
        if score["status"] != "draft":
            raise ConflictError("发谱后不能再增删队员，只能改可奏钟")
        members = repo.list_members(sid)
        if len(members) >= MAX_MEMBERS:
            raise DomainError(f"每队最多 {MAX_MEMBERS} 名队员")
        data = request.get_json(silent=True) or {}
        name = (data.get("name") or "").strip()
        if not name:
            raise DomainError("队员姓名不能为空")
        bells = validate_bells(data.get("bells", []))
        mid = repo.add_member(sid, name, bells, len(members) + 1)
        return jsonify({"ok": True, "id": mid}), 201

    @app.put(f"{api}/members/<int:mid>/bells")
    def update_bells(mid):
        member = repo.get_member(mid)
        if member is None:
            abort(404)
        bells = validate_bells((request.get_json(silent=True) or {}).get(
            "bells", []))
        repo.set_capabilities(mid, bells)
        return jsonify({"ok": True})

    @app.delete(f"{api}/members/<int:mid>")
    def remove_member(mid):
        member = repo.get_member(mid)
        if member is None:
            abort(404)
        score = repo.get_score(member["score_id"])
        if score["status"] != "draft":
            raise ConflictError("发谱后不能删除队员，可在一拍结束时报退场")
        from .db import get_db
        get_db().execute("DELETE FROM member WHERE id = ?", (mid,))
        return jsonify({"ok": True})

    # ---------------- notes ------------------------------------------------
    @app.post(f"{api}/scores/<int:sid>/notes")
    def add_note(sid):
        score = repo.get_score(sid)
        if score is None:
            abort(404)
        if score["status"] != "draft":
            raise ConflictError("发谱后音符固定，未敲音符保留原拍号")
        if repo.count_notes(sid) >= MAX_NOTES:
            raise DomainError(f"每份曲谱最多 {MAX_NOTES} 个音符")
        data = request.get_json(silent=True) or {}
        bell, strike, stop = validate_note_payload(
            data.get("bell"), data.get("strike_beat"),
            data.get("stop_beat"))
        ord_ = repo.count_notes(sid) + 1
        nid = repo.add_note(sid, ord_, bell, strike, stop)
        return jsonify({"ok": True, "id": nid}), 201

    @app.put(f"{api}/notes/<int:nid>")
    def edit_note(nid):
        note = repo.get_note(nid)
        if note is None:
            abort(404)
        score = repo.get_score(note["score_id"])
        if score["status"] != "draft":
            raise ConflictError("发谱后不能改音符")
        data = request.get_json(silent=True) or {}
        bell, strike, stop = validate_note_payload(
            data.get("bell"), data.get("strike_beat"),
            data.get("stop_beat"))
        repo.update_note(nid, bell, strike, stop)
        return jsonify({"ok": True})

    @app.delete(f"{api}/notes/<int:nid>")
    def remove_note(nid):
        note = repo.get_note(nid)
        if note is None:
            abort(404)
        score = repo.get_score(note["score_id"])
        if score["status"] != "draft":
            raise ConflictError("发谱后不能删音符")
        sid = note["score_id"]
        repo.delete_note(nid)
        repo.renumber(sid)
        return jsonify({"ok": True})

    # ---------------- issuing / rehearsal ---------------------------------
    @app.post(f"{api}/scores/<int:sid>/issue")
    def issue(sid):
        out = service.issue_score(sid)
        return jsonify({"ok": out.feasible, **out.__dict__})

    @app.post(f"{api}/scores/<int:sid>/rebuild")
    def rebuild(sid):
        out = service.retry_rebuild(sid)
        return jsonify({"ok": out.feasible, **out.__dict__})

    @app.post(f"{api}/notes/<int:nid>/strike")
    def strike(nid):
        note = repo.get_note(nid)
        if note is None:
            abort(404)
        data = request.get_json(silent=True) or {}
        version = data.get("version")
        try:
            version = int(version)
        except (TypeError, ValueError):
            raise DomainError("缺少分谱版本号")
        return jsonify(service.confirm_strike(note["score_id"], nid, version))

    @app.post(f"{api}/notes/<int:nid>/stop")
    def stop(nid):
        note = repo.get_note(nid)
        if note is None:
            abort(404)
        return jsonify(service.confirm_stop(note["score_id"], nid))

    @app.post(f"{api}/scores/<int:sid>/advance")
    def advance(sid):
        return jsonify(service.advance_beat(sid))

    @app.post(f"{api}/scores/<int:sid>/batch")
    def submit_batch(sid):
        if repo.get_score(sid) is None:
            abort(404)
        data = request.get_json(silent=True) or {}
        out = service.submit_batch(sid, data.get("batch_id"),
                                   data.get("actions"))
        return jsonify(out)

    @app.post(f"{api}/scores/<int:sid>/members/<int:mid>/exit")
    def exit_member(sid, mid):
        return jsonify(service.register_exit(sid, mid))


def build_demo_score() -> int:
    """The scenario used in the end-to-end test, offered as one-click demo."""
    sid = repo.create_score("示例曲《钟声练习》")
    m1 = repo.add_member(sid, "甲", [1, 2], 1)
    m2 = repo.add_member(sid, "乙", [3, 4], 2)
    m3 = repo.add_member(sid, "丙", [5, 6], 3)
    entries = [
        # (bell, strike_beat, stop_beat)
        (1, 1, 3), (2, 2, 4), (3, 3, 4), (5, 5, 6),
        (1, 5, 8), (5, 7, 8), (6, 7, 8),
    ]
    for i, (bell, s, t) in enumerate(entries, start=1):
        repo.add_note(sid, i, bell, s, t)
    from .db import get_db
    get_db().commit()
    return sid
