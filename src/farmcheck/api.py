"""A small HTTP API. Run with: gunicorn 'farmcheck.api:create_app()'"""

from flask import Flask, abort, jsonify, request

from . import db
from .readers import UnreadableFile, read

STATUSES = ("ready", "fixed", "review", "blocked")


def create_app(database_url: str | None = None) -> Flask:
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024

    @app.errorhandler(400)
    @app.errorhandler(404)
    @app.errorhandler(413)
    def as_json(error):
        return jsonify(error=error.description), error.code

    @app.get("/health")
    def health():
        with db.connect(database_url) as conn:
            conn.execute("SELECT 1")
        return jsonify(status="ok")

    @app.post("/farm-lists")
    def create():
        region = request.args.get("region", "KE")
        if region not in db.REGIONS:
            abort(400, f"region must be one of {', '.join(db.REGIONS)}")
        try:
            rows = read(request.get_data().decode("utf-8-sig"))
        except UnicodeDecodeError:
            abort(400, "The file must be UTF-8")
        except UnreadableFile as error:
            abort(400, str(error))
        with db.connect(database_url) as conn:
            list_id = db.save_list(conn, request.args.get("name", "Untitled"), region, rows)
            return jsonify(db.summary(conn, list_id)), 201

    @app.get("/farm-lists/<int:list_id>")
    def show(list_id):
        with db.connect(database_url) as conn:
            return jsonify(db.summary(conn, list_id) or abort(404, "No such farm list"))

    @app.get("/farm-lists/<int:list_id>/plots")
    def list_plots(list_id):
        status = request.args.get("status")
        if status is not None and status not in STATUSES:
            abort(400, f"status must be one of {', '.join(STATUSES)}")
        after = request.args.get("after", 0, type=int)
        limit = min(max(request.args.get("limit", 100, type=int), 1), 1000)
        with db.connect(database_url) as conn:
            if db.summary(conn, list_id) is None:
                abort(404, "No such farm list")
            return jsonify(plots=db.plots(conn, list_id, status, after, limit))

    @app.get("/farm-lists/<int:list_id>/ready.geojson")
    def ready(list_id):
        with db.connect(database_url) as conn:
            if db.summary(conn, list_id) is None:
                abort(404, "No such farm list")
            return jsonify(db.ready_geojson(conn, list_id))

    return app
