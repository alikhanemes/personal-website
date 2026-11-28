"""Anonymous votes, private downvote totals, and deduplicated article views."""

import hashlib
import re
import secrets
import time
from urllib.parse import urlsplit

from flask import abort, current_app, g, request

from posts import get_db


COOKIE = "blog_visitor"
COOKIE_AGE = 365 * 24 * 60 * 60
VIEW_WINDOW = 30 * 60
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def init_schema():
    """Keep analytics separate from public post records and delete by cascade."""
    db = get_db()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS post_engagement (
            post_id INTEGER PRIMARY KEY REFERENCES posts(id) ON DELETE CASCADE,
            views INTEGER NOT NULL DEFAULT 0 CHECK (views >= 0)
        );
        CREATE TABLE IF NOT EXISTS post_upvotes (
            post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
            visitor_hash TEXT NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY (post_id, visitor_hash)
        );
        CREATE TABLE IF NOT EXISTS post_downvotes (
            post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
            visitor_hash TEXT NOT NULL,
            created_at REAL NOT NULL,
            PRIMARY KEY (post_id, visitor_hash)
        );
        CREATE TABLE IF NOT EXISTS post_view_visits (
            post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
            visitor_hash TEXT NOT NULL,
            viewed_at REAL NOT NULL,
            PRIMARY KEY (post_id, visitor_hash)
        );
        CREATE INDEX IF NOT EXISTS post_view_visits_expiry ON post_view_visits(viewed_at);
    """)
    try:
        db.execute("BEGIN IMMEDIATE")
        # Repair choices made by the earlier independent-toggle version. Keep
        # the more recently selected direction; downvote wins an exact tie.
        db.execute("""
            DELETE FROM post_upvotes WHERE EXISTS (
                SELECT 1 FROM post_downvotes AS d
                WHERE d.post_id = post_upvotes.post_id
                  AND d.visitor_hash = post_upvotes.visitor_hash
                  AND d.created_at >= post_upvotes.created_at
            )
        """)
        db.execute("""
            DELETE FROM post_downvotes WHERE EXISTS (
                SELECT 1 FROM post_upvotes AS u
                WHERE u.post_id = post_downvotes.post_id
                  AND u.visitor_hash = post_downvotes.visitor_hash
                  AND u.created_at > post_downvotes.created_at
            )
        """)
        db.commit()
    except Exception:
        db.rollback()
        raise


def _visitor(*, create=False):
    if hasattr(g, "engagement_visitor_hash"):
        return g.engagement_visitor_hash
    token = request.cookies.get(COOKIE, "")
    if not _TOKEN.fullmatch(token):
        if not create:
            return None
        token = secrets.token_urlsafe(32)
        g.new_visitor_cookie = token
    value = hashlib.sha256(token.encode("ascii")).hexdigest()
    g.engagement_visitor_hash = value
    return value


def public_summary(post_id):
    """Expose the upvote total and own choices, never views/downvote totals."""
    # Establish the same anonymous identity before a vote and a completion can
    # arrive concurrently. This sets a cookie without recording a page view.
    visitor = _visitor(create=request.method == "GET")
    row = get_db().execute("""
        SELECT (SELECT COUNT(*) FROM post_upvotes WHERE post_id = ?) AS upvotes,
               EXISTS(SELECT 1 FROM post_upvotes WHERE post_id = ? AND visitor_hash = ?) AS upvoted,
               EXISTS(SELECT 1 FROM post_downvotes WHERE post_id = ? AND visitor_hash = ?) AS downvoted
    """, (post_id, post_id, visitor, post_id, visitor)).fetchone()
    return {"upvotes": row["upvotes"], "upvoted": bool(row["upvoted"]),
            "downvoted": bool(row["downvoted"])}


def metrics(post_id):
    """Private editor-only totals; public routes use public_summary instead."""
    row = get_db().execute("""
        SELECT COALESCE((SELECT views FROM post_engagement WHERE post_id = ?), 0) AS view_count,
               (SELECT COUNT(*) FROM post_upvotes WHERE post_id = ?) AS upvote_count,
               (SELECT COUNT(*) FROM post_downvotes WHERE post_id = ?) AS downvote_count
    """, (post_id, post_id, post_id)).fetchone()
    return dict(row)


def record_view(post_id):
    """Count a visitor once per article per 30 minutes, retaining no IP data."""
    if request.method != "PUT":
        return
    visitor = _visitor(create=True)
    now = time.time()
    cutoff = now - VIEW_WINDOW
    db = get_db()
    recent = db.execute("""
        SELECT viewed_at FROM post_view_visits WHERE post_id = ? AND visitor_hash = ?
    """, (post_id, visitor)).fetchone()
    if recent is not None and recent["viewed_at"] > cutoff:
        # A page refresh does not rewrite the durable database.
        return
    try:
        db.execute("BEGIN IMMEDIATE")
        # Recheck under the write lock so concurrent requests cannot double count.
        recent = db.execute("""
            SELECT viewed_at FROM post_view_visits WHERE post_id = ? AND visitor_hash = ?
        """, (post_id, visitor)).fetchone()
        if recent is not None and recent["viewed_at"] > cutoff:
            db.rollback()
            return
        # Deduplication records are temporary; totals stay durable separately.
        db.execute("DELETE FROM post_view_visits WHERE viewed_at <= ?", (cutoff,))
        db.execute("""
            INSERT INTO post_view_visits (post_id, visitor_hash, viewed_at) VALUES (?, ?, ?)
            ON CONFLICT(post_id, visitor_hash) DO UPDATE SET viewed_at = excluded.viewed_at
        """, (post_id, visitor, now))
        db.execute("""
            INSERT INTO post_engagement (post_id, views) VALUES (?, 1)
            ON CONFLICT(post_id) DO UPDATE SET views = views + 1
        """, (post_id,))
        db.commit()
    except Exception:
        db.rollback()
        raise


def _same_origin():
    """Reject browser requests from sibling sites as well as unrelated sites."""
    if request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}:
        abort(403, "Cross-origin request rejected.")
    origin = request.headers.get("Origin")
    referer = request.headers.get("Referer") if not origin else None
    value = origin or referer
    if value:
        try:
            parsed = urlsplit(value)
            matches = (parsed.scheme == request.scheme and parsed.netloc == request.host
                       and not parsed.username and not parsed.password)
            if origin and (parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
                matches = False
        except ValueError:
            matches = False
        if not matches:
            abort(403, "Cross-origin request rejected.")
    # PUT plus application/json cannot be sent by a cross-site HTML form. An
    # originless API client is safe to accept; no permissive CORS is configured.


def _set_vote(post_id, selected, *, downvote):
    """Replace the other direction atomically, or clear only this direction."""
    visitor = _visitor(create=True)
    db = get_db()
    # Table names are fixed internally, never derived from a request value.
    table, opposite = ("post_downvotes", "post_upvotes") if downvote else ("post_upvotes", "post_downvotes")
    try:
        db.execute("BEGIN IMMEDIATE")
        if selected:
            db.execute(f"DELETE FROM {opposite} WHERE post_id = ? AND visitor_hash = ?", (post_id, visitor))
            db.execute(f"""
                INSERT INTO {table} (post_id, visitor_hash, created_at) VALUES (?, ?, ?)
                ON CONFLICT(post_id, visitor_hash) DO NOTHING
            """, (post_id, visitor, time.time()))
        else:
            db.execute(f"DELETE FROM {table} WHERE post_id = ? AND visitor_hash = ?", (post_id, visitor))
        summary = public_summary(post_id)
        db.commit()
        return summary
    except Exception:
        db.rollback()
        raise


def set_upvote(post_id, upvoted):
    return _set_vote(post_id, upvoted, downvote=False)


def set_downvote(post_id, downvoted):
    return _set_vote(post_id, downvoted, downvote=True)


def init_app(app):
    @app.put("/posts/<slug>/read")
    def completed_read(slug):
        from posts import published_by_slug

        _same_origin()
        if not request.is_json:
            abort(415, "Send an application/json request.")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get("completed") is not True:
            abort(400, "Article completion is required.")
        post = published_by_slug(slug)
        if post is None:
            abort(404)
        record_view(post["id"])
        return "", 204

    @app.after_request
    def visitor_cookie(response):
        token = getattr(g, "new_visitor_cookie", None)
        if token:
            response.set_cookie(COOKIE, token, max_age=COOKIE_AGE, httponly=True,
                                secure=current_app.config["COOKIE_SECURE"], samesite="Lax", path="/")
        return response

    @app.put("/posts/<slug>/upvote")
    def upvote(slug):
        from posts import published_by_slug

        _same_origin()
        if not request.is_json:
            abort(415, "Send an application/json request.")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or type(payload.get("upvoted")) is not bool:
            abort(400, "Choose whether this article is upvoted.")
        post = published_by_slug(slug)
        if post is None:
            abort(404)
        return set_upvote(post["id"], payload["upvoted"])

    @app.put("/posts/<slug>/downvote")
    def downvote(slug):
        from posts import published_by_slug

        _same_origin()
        if not request.is_json:
            abort(415, "Send an application/json request.")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or type(payload.get("downvoted")) is not bool:
            abort(400, "Choose whether this article is downvoted.")
        post = published_by_slug(slug)
        if post is None:
            abort(404)
        return set_downvote(post["id"], payload["downvoted"])
