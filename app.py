import os
import random
import smtplib
from datetime import datetime, timedelta
from dotenv import load_dotenv
from flask import Flask, request, session, jsonify, redirect, abort
from flask_sqlalchemy import SQLAlchemy
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
from zoneinfo import ZoneInfo
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import time
import base64
import threading
import requests
import json

from flask import send_from_directory
from sqlalchemy import or_
from werkzeug.utils import secure_filename

from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import os
import ssl # Added for secure connection
from email.message import EmailMessage
from flask_migrate import Migrate  # 🚀 Import Flask-Migrate
from itsdangerous import BadSignature, URLSafeTimedSerializer
import boto3
from botocore.config import Config
import io
from PIL import Image, ImageOps, UnidentifiedImageError
Image.MAX_IMAGE_PIXELS = 40_000_000   # blocks decompression bombs

load_dotenv()

app = Flask(__name__)

# Removed the specific IP-based CORS
CORS(app, supports_credentials=True, resources={r"/api/*": {"origins": "*"}})

app.config['SECRET_KEY'] = os.getenv('SECRET_KEY')
app.config['SQLALCHEMY_DATABASE_URI'] = os.getenv('DATABASE_URL')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['SCHEDULER_SECRET'] = os.getenv('SCHEDULER_SECRET')

# ✅ FIX: Prevents "Lost connection to MySQL server" crashes on the main app and background threads
app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
    'pool_recycle': 280,
    'pool_pre_ping': True
}

app.config['MAX_CONTENT_LENGTH'] = 55 * 1024 * 1024  # 55 MB

"""
# At development
app.config.update(
    SESSION_COOKIE_SECURE=False,    # Only send cookies over HTTPS
    SESSION_COOKIE_HTTPONLY=True,  # Prevent JavaScript from stealing cookies
    SESSION_COOKIE_SAMESITE='Lax',# Required for Cross-App requests (Android to Web)
    PERMANENT_SESSION_LIFETIME=timedelta(days=14)
)
"""

# At production
app.config.update(
    SESSION_COOKIE_SECURE=True,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='None',
    PERMANENT_SESSION_LIFETIME=timedelta(days=400)   # 👈 Maximum browser limit
)

db = SQLAlchemy(app)

migrate = Migrate(app, db)  # 🚀 Initialize Migrate with your app and db
sync_token_serializer = URLSafeTimedSerializer(app.config['SECRET_KEY'])

IST = ZoneInfo("Asia/Kolkata")

# ======================
# MODELS
# ======================

# In app.py, add this below your StepSyncEvent model
import secrets

class AppStat(db.Model):
    __tablename__ = 'app_stat'
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(50), unique=True, nullable=False)
    value = db.Column(db.Integer, default=0)

class Team(db.Model):
    __tablename__ = 'team'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    join_code = db.Column(db.String(10), unique=True, nullable=False, default=lambda: secrets.token_hex(4).upper())
    created_by = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    members = db.relationship('TeamMember', backref='team', lazy=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    is_direct = db.Column(db.Boolean, nullable=False, default=False)
    dm_key = db.Column(db.String(30), unique=True, nullable=True)

class ReelDaily(db.Model):
    __tablename__ = 'reel_daily'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False)
    seconds = db.Column(db.Integer, nullable=False, default=0)
    __table_args__ = (db.UniqueConstraint('user_id', 'date', name='_reel_user_day_uc'),)

class TeamMember(db.Model):
    __tablename__ = 'team_member'
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey('team.id'), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    role = db.Column(db.String(20), default='member') # 'admin' or 'member'
    joined_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_read_id = db.Column(db.Integer, nullable=False, default=0)
    __table_args__ = (db.UniqueConstraint('team_id', 'user_id', name='_team_user_uc'),)

class TeamMessage(db.Model):
    __tablename__ = 'team_message'
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, db.ForeignKey('team.id'), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    body = db.Column(db.Text, nullable=False)
    reply_to_id = db.Column(db.Integer, nullable=True, index=True)   # plain int, no FK
    mentions = db.Column(db.Text, nullable=True)                      # JSON list of user ids
    story_id = db.Column(db.Integer, nullable=True, index=True)   # plain int, no FK
    story_owner_id = db.Column(db.Integer, nullable=True)
    story_caption = db.Column(db.String(200), nullable=True)
    story_media_type = db.Column(db.String(20), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    edited_at = db.Column(db.DateTime, nullable=True, index=True)
    deleted_at = db.Column(db.DateTime, nullable=True, index=True)
    attachment_file = db.Column(db.String(80), nullable=True)
    attachment_name = db.Column(db.String(255), nullable=True)
    attachment_mime = db.Column(db.String(100), nullable=True)
    attachment_size = db.Column(db.Integer, nullable=True)

class TeamPresence(db.Model):
    __tablename__ = 'team_presence'
    id = db.Column(db.Integer, primary_key=True)
    team_id = db.Column(db.Integer, nullable=False, index=True)   # plain ints on purpose
    user_id = db.Column(db.Integer, nullable=False, index=True)
    last_seen = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (db.UniqueConstraint('team_id', 'user_id', name='_team_presence_uc'),)

class PushToken(db.Model):
    __tablename__ = 'push_token'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    token = db.Column(db.String(200), nullable=False, unique=True)
    platform = db.Column(db.String(20), nullable=True)  # 'android' or 'ios'
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

class User(db.Model):
    __tablename__ = 'user'
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False)
    password = db.Column(db.String(200), nullable=False)
    avatar_file = db.Column(db.String(80), nullable=True)
    todos = db.relationship('Todo', backref='user', lazy=True)
    otp = db.Column(db.String(6), nullable=True)
    otp_expiry = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow) # 👈 ADD THIS

    # 🆕 Track last activity for the admin panel
    last_seen = db.Column(db.DateTime, nullable=True)

    # 👇 ADD THESE TWO LINES
    is_signed_in = db.Column(db.Boolean, default=False, nullable=False)
    last_status_change = db.Column(db.DateTime, nullable=True)

    # Fitness Data
    target_steps = db.Column(db.Integer, default=5000)
    step_logs = db.relationship('StepLog', backref='user', lazy=True)

class Todo(db.Model):
    __tablename__ = 'todo'
    SNo = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    desc = db.Column(db.String, nullable=False)
    date_created = db.Column(db.Date, nullable=False)
    date_updated = db.Column(db.Date, nullable=True)
    is_completed = db.Column(db.Boolean, default=False, nullable=False)
    # ✅ NEW: Soft delete flag
    is_deleted = db.Column(db.Boolean, default=False, nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)

# ======================
# OLD STEP LOG MODEL
# ======================

# StepLog model with separated step buckets for walking and treadmill
class StepLog(db.Model):
    __tablename__ = 'step_log'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    date = db.Column(db.Date, nullable=False)
    target_steps = db.Column(db.Integer, default=5000)

    # 🌟 NEW SEPARATED STEP BUCKETS
    walking_steps = db.Column(db.Integer, default=0)
    treadmill_steps = db.Column(db.Integer, default=0)

class StepSyncEvent(db.Model):
    __tablename__ = 'step_sync_event'
    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.String(80), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

# =====================================================================
# 🎵 MUSIC (Backblaze B2) — tracks + official playlists + user playlists
# =====================================================================
import mimetypes
import re
from datetime import datetime

MUSIC_PREFIX = "music/"
MAX_MUSIC_BYTES = 50 * 1024 * 1024  # 50 MB
ALLOWED_AUDIO_EXTS = {
    "mp3", "m4a", "aac", "wav", "ogg",
    "flac", "opus", "webm", "au",
}
MUSIC_URL_TTL = 7 * 24 * 3600
MAX_USER_PLAYLISTS = 30
MAX_PLAYLIST_TRACKS = 500
MAX_PLAYLIST_CHILDREN = 50
LOVED_TRACKS_PLAYLIST_NAME = "Loved Tracks"

class MusicTrackLike(db.Model):
    __tablename__ = "music_track_like"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    track_id = db.Column(db.Integer, db.ForeignKey("music_track.id"), nullable=False, index=True)
    listened_all = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("user_id", "track_id", name="uq_music_like"),
    )

class MusicTrack(db.Model):
    __tablename__ = "music_track"
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    artist = db.Column(db.String(150), nullable=True)
    album = db.Column(db.String(150), nullable=True)
    genre = db.Column(db.String(60), nullable=True)
    duration_seconds = db.Column(db.Integer, nullable=True)
    file_name = db.Column(db.String(160), nullable=False)
    mime = db.Column(db.String(80), nullable=True)
    size = db.Column(db.Integer, nullable=True)
    uploaded_by = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class MusicPlaylist(db.Model):
    __tablename__ = "music_playlist"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(200), nullable=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    is_official = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)


class MusicPlaylistTrack(db.Model):
    __tablename__ = "music_playlist_track"
    id = db.Column(db.Integer, primary_key=True)
    playlist_id = db.Column(db.Integer, db.ForeignKey("music_playlist.id"), nullable=False, index=True)
    track_id = db.Column(db.Integer, db.ForeignKey("music_track.id"), nullable=False, index=True)
    position = db.Column(db.Integer, nullable=False, default=0)
    added_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("playlist_id", "track_id", name="uq_music_pl_track"),
    )


class MusicPlaylistItem(db.Model):
    """Unified ordering for parent playlists: child playlist references only."""
    __tablename__ = "music_playlist_item"
    id = db.Column(db.Integer, primary_key=True)
    playlist_id = db.Column(db.Integer, db.ForeignKey("music_playlist.id"), nullable=False, index=True)
    kind = db.Column(db.String(10), nullable=False)  # "playlist"
    ref_id = db.Column(db.Integer, nullable=False)   # child playlist id
    position = db.Column(db.Integer, nullable=False, default=0)
    added_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (
        db.UniqueConstraint("playlist_id", "kind", "ref_id", name="uq_pl_item"),
    )


# ---------- helpers ----------

def _music_user():
    uid = session.get("user_id")
    if not uid:
        return None
    return User.query.get(uid)


def _music_admin():
    u = _music_user()
    if not u or not _is_admin(u):
        return None
    return u


import itsdangerous

_serializer = itsdangerous.URLSafeTimedSerializer(
    app.config["SECRET_KEY"], salt="music-stream"
)


def _stream_token(filename: str) -> str:
    return _serializer.dumps({"f": filename})

def _track_json(t: MusicTrack):
    uid = session.get("user_id")
    liked = False
    if uid:
        liked = bool(MusicTrackLike.query.filter_by(user_id=uid, track_id=t.id).first())
    token = _stream_token(t.file_name)
    return {
        "id": t.id,
        "title": t.title,
        "artist": t.artist or "",
        "album": t.album or "",
        "genre": t.genre or "",
        "duration_seconds": t.duration_seconds,
        "url": f"/api/music/stream/{t.file_name}?t={token}",
        "is_favorite": liked,
    }

def _playlist_json(p: MusicPlaylist, count=None):
    if count is None:
        count = _playlist_total_tracks(p)
    child_count = MusicPlaylistItem.query.filter_by(
        playlist_id=p.id, kind="playlist"
    ).count()
    return {
        "id": p.id,
        "name": p.name,
        "description": p.description or "",
        "is_official": bool(p.is_official),
        "owner_id": p.owner_id,
        "track_count": count,
        "playlist_count": child_count,
    }

def _playlist_total_tracks(p: MusicPlaylist) -> int:
    total = MusicPlaylistTrack.query.filter_by(playlist_id=p.id).count()
    for it in MusicPlaylistItem.query.filter_by(playlist_id=p.id, kind="playlist").all():
        total += MusicPlaylistTrack.query.filter_by(playlist_id=it.ref_id).count()
    return total

def _can_edit_playlist(p: MusicPlaylist, u: User):
    if p.is_official:
        return bool(_is_admin(u))
    return p.owner_id == u.id


def _can_view_playlist(p: MusicPlaylist, u: User):
    return bool(p.is_official or p.owner_id == u.id)


def _can_delete_playlist(p: MusicPlaylist, u: User):
    # Admin can delete any official playlist
    # Owner can delete their own personal playlist
    if p.is_official:
        return bool(_is_admin(u))
    return p.owner_id == u.id


def _next_track_position(playlist_id: int):
    m = db.session.query(db.func.max(MusicPlaylistTrack.position)) \
        .filter(MusicPlaylistTrack.playlist_id == playlist_id).scalar()
    return (m if m is not None else -1) + 1


def _next_item_position(playlist_id: int):
    m = db.session.query(db.func.max(MusicPlaylistItem.position)) \
        .filter(MusicPlaylistItem.playlist_id == playlist_id).scalar()
    return (m if m is not None else -1) + 1

def _ensure_liked_playlist(u: User) -> MusicPlaylist:
    p = MusicPlaylist.query.filter_by(
        owner_id=u.id, is_official=False, name=LOVED_TRACKS_PLAYLIST_NAME
    ).first()
    if p:
        return p
    p = MusicPlaylist(
        name=LOVED_TRACKS_PLAYLIST_NAME,
        description="Songs you liked or listened to completely.",
        owner_id=u.id,
        is_official=False,
    )
    db.session.add(p)
    db.session.flush()
    return p


def _add_track_to_liked(u: User, track_id: int) -> None:
    p = _ensure_liked_playlist(u)
    if not MusicPlaylistTrack.query.filter_by(playlist_id=p.id, track_id=track_id).first():
        db.session.add(MusicPlaylistTrack(
            playlist_id=p.id,
            track_id=track_id,
            position=_next_track_position(p.id),
        ))

# Make _safe_base_name produce a deterministic, consistent base:
def _safe_base_name(filename: str) -> str:
    base = os.path.splitext(os.path.basename(filename))[0]
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._-")
    return base[:90]  # Leave room for stamp + ext within file_name String(160)

# ---------- tracks ----------

@app.route("/api/music/tracks", methods=["GET"])
def music_list_tracks():
    if not _music_user():
        return jsonify({"error": "Unauthorized"}), 401

    q = (request.args.get("q") or "").strip()
    query = MusicTrack.query
    if q:
        like = f"%{q}%"
        query = query.filter(db.or_(
            MusicTrack.title.ilike(like),
            MusicTrack.artist.ilike(like),
            MusicTrack.album.ilike(like),
            MusicTrack.genre.ilike(like),
        ))
    rows = query.order_by(MusicTrack.created_at.desc()).limit(200).all()
    return jsonify({"status": "success", "tracks": [_track_json(t) for t in rows]})

import os
import io
import re
import mimetypes
from datetime import datetime

from flask import request, jsonify

# ---------------------------------------------------------------
# helpers
# ---------------------------------------------------------------

_STAMP_RE = re.compile(r"_\d{8}_\d{6}(?:_\d{6})?$")

def _strip_stamp(filename: str) -> str:
    """'song_20241223_101500.mp3' -> 'song.mp3' (lowercased)."""
    if not filename:
        return ""
    base, ext = os.path.splitext(filename)
    base = _STAMP_RE.sub("", base)
    return (base + ext).strip().lower()

def _incoming_base(filename: str) -> str:
    """Normalized base name for the incoming upload."""
    try:
        safe = _safe_base_name(filename)
    except Exception:
        safe = filename or ""
    return _strip_stamp(safe)

def _playlist_has_base(playlist_id: int, incoming_base: str):
    """
    Return the existing MusicTrack whose stored file_name (stamp stripped)
    matches incoming_base, or None. Uses a SQL-side LIKE prefilter so we
    don't pull the whole playlist into Python.
    """
    # Prefilter: strip the extension from incoming_base, match the stem
    # with LIKE, then verify in Python (LIKE is not exact for the stamp).
    stem, _ext = os.path.splitext(incoming_base)
    like = f"{stem}%" if stem else "%"

    candidates = (
        MusicTrack.query
        .join(MusicPlaylistTrack, MusicPlaylistTrack.track_id == MusicTrack.id)
        .filter(MusicPlaylistTrack.playlist_id == playlist_id)
        .filter(MusicTrack.file_name.ilike(like))
        .all()
    )

    for t in candidates:
        print(f"[DEDUPE] incoming_base={incoming_base!r}", flush=True)
        if _strip_stamp(t.file_name) == incoming_base:
            print(f"[DEDUPE] existing={_strip_stamp(t.file_name)!r} raw={t.file_name!r}", flush=True)
            return t
    return None


# ---------------------------------------------------------------
# route
# ---------------------------------------------------------------

@app.route("/api/music/tracks/upload", methods=["POST"])
def music_upload_track():
    # --- auth ---
    u = _music_admin()
    if not u:
        return jsonify({"error": "Admin access required"}), 403

    # --- file presence ---
    f = request.files.get("file")
    if not f or not f.filename:
        return jsonify({"error": "Audio file is required"}), 400

    # --- form fields ---
    title = (request.form.get("title") or "").strip()[:200]
    artist = (request.form.get("artist") or "").strip()[:150]
    album = (request.form.get("album") or "").strip()[:150]
    genre = (request.form.get("genre") or "").strip()[:60]
    duration_raw = request.form.get("duration")
    playlist_id_raw = request.form.get("playlist_id")

    # --- extension ---
    ext = os.path.splitext(f.filename)[1].lower().lstrip(".")
    if ext not in ALLOWED_AUDIO_EXTS:
        allowed = ", ".join(sorted(e.upper() for e in ALLOWED_AUDIO_EXTS))
        return jsonify({"error": f"Only {allowed} allowed"}), 400
    
    # --- parse playlist_id strictly ---
    pid = None
    if playlist_id_raw is not None and str(playlist_id_raw).strip() != "":
        try:
            pid = int(playlist_id_raw)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid playlist_id"}), 400
        p = MusicPlaylist.query.get(pid)
        if not p:
            return jsonify({"error": "Playlist not found"}), 404
        if not _can_edit_playlist(p, u):
            return jsonify({"error": "You cannot edit this playlist"}), 403
        playlist = p
    else:
        playlist = None

    # --- dedupe (before reading the body / hitting S3) ---
    incoming_base = _incoming_base(f.filename)
    if pid is not None:
        try:
            existing = _playlist_has_base(pid, incoming_base)
        except Exception as e:
            print(f"❌ dedupe lookup failed: {e}")
            existing = None  # fail open: proceed with upload

        if existing:
            return jsonify({
                "status": "skipped",
                "skipped": True,
                "reason": "already_in_playlist",
                "track": _track_json(existing),
                "added_to_playlist": False,
            }), 200

    # --- read & size-check ---
    try:
        data = f.read(MAX_MUSIC_BYTES + 1)
    except Exception as e:
        print(f"❌ read failed: {e}")
        return jsonify({"error": "Could not read file"}), 400

    if not data:
        return jsonify({"error": "File is empty"}), 400
    if len(data) > MAX_MUSIC_BYTES:
        return jsonify({"error": "File too large (max 50 MB)"}), 413

    # --- default title ---
    if not title:
        title = os.path.splitext(f.filename)[0][:200]

    # --- stored name (microseconds to avoid same-second collision) ---
    orig_base = _safe_base_name(f.filename)
    # No further truncation needed; _safe_base_name already caps at 90.
    stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S_%f")
    stored = f"{orig_base}_{stamp}.{ext}"
    key = MUSIC_PREFIX + stored
    ctype = f.mimetype or mimetypes.guess_type(stored)[0] or "audio/mpeg"

    # --- upload to B2 ---
    try:
        s3.upload_fileobj(
            io.BytesIO(data), B2_BUCKET, key,
            ExtraArgs={"ContentType": ctype},
        )
    except Exception as e:
        print(f"❌ music upload failed: {e}")
        return jsonify({"error": "Upload failed. Please try again."}), 502

    # --- DB insert (with S3 rollback on failure) ---
    try:
        dur = None
        if duration_raw:
            try:
                dur = int(float(duration_raw))
            except (TypeError, ValueError):
                dur = None

        t = MusicTrack(
            title=title,
            artist=artist or None,
            album=album or None,
            genre=genre or None,
            duration_seconds=dur,
            file_name=stored,
            mime=ctype,
            size=len(data),
            uploaded_by=u.id,
        )
        db.session.add(t)
        db.session.flush()

        added_to_playlist = False
        if playlist is not None:
            # Re-check inside the transaction: closes the race between the
            # pre-upload check and the commit.
            already = (
                MusicTrack.query
                .join(MusicPlaylistTrack, MusicPlaylistTrack.track_id == MusicTrack.id)
                .filter(MusicPlaylistTrack.playlist_id == playlist.id)
                .all()
            )
            dup = next(
                (x for x in already
                 if _strip_stamp(x.file_name) == incoming_base),
                None,
            )
            if dup:
                # Another worker won the race. Roll back this insert,
                # delete the S3 object, and return "skipped".
                db.session.rollback()
                try:
                    s3.delete_object(Bucket=B2_BUCKET, Key=key)
                except Exception:
                    pass
                return jsonify({
                    "status": "skipped",
                    "skipped": True,
                    "reason": "already_in_playlist",
                    "track": _track_json(dup),
                    "added_to_playlist": False,
                }), 200

            db.session.add(MusicPlaylistTrack(
                playlist_id=playlist.id,
                track_id=t.id,
                position=_next_track_position(playlist.id),
            ))
            added_to_playlist = True

        db.session.commit()
    except Exception as e:
        db.session.rollback()
        try:
            s3.delete_object(Bucket=B2_BUCKET, Key=key)
        except Exception:
            pass
        print(f"❌ music save failed: {e!r}")
        return jsonify({"error": f"Could not save track ({type(e).__name__})"}), 500

    return jsonify({
        "status": "success",
        "track": _track_json(t),
        "added_to_playlist": added_to_playlist,
    }), 201


# ---------------------------------------------------------------
# Werkzeug 413 -> JSON (register once, app-wide)
# ---------------------------------------------------------------

from werkzeug.exceptions import RequestEntityTooLarge

@app.errorhandler(RequestEntityTooLarge)
def _handle_413(_e):
    return jsonify({"error": "File too large"}), 413

@app.route("/api/music/stream/<path:filename>", methods=["GET"])
def music_stream(filename):
    uid = session.get("user_id")
    if not uid:
        token = request.args.get("t")
        if token:
            try:
                payload = _serializer.loads(token, max_age=MUSIC_URL_TTL)
                if payload.get("f") == filename:
                    uid = -1
            except Exception:
                uid = None
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    safe = secure_filename(filename)
    if safe != filename or "." not in safe:
        abort(404)

    key = MUSIC_PREFIX + safe
    try:
        url = s3.generate_presigned_url(
            "get_object",
            Params={
                "Bucket": B2_BUCKET,
                "Key": key,
                "ResponseContentType": mimetypes.guess_type(safe)[0] or "audio/mpeg",
                "ResponseContentDisposition": "inline",
            },
            ExpiresIn=MUSIC_URL_TTL,
        )
    except Exception as e:
        print(f"❌ music presign failed: {e}")
        abort(404)
    return redirect(url, code=302)


@app.route("/api/music/tracks/<int:track_id>", methods=["DELETE"])
def music_delete_track(track_id):
    u = _music_admin()
    if not u:
        return jsonify({"error": "Admin access required"}), 403

    t = MusicTrack.query.get(track_id)
    if not t:
        return jsonify({"error": "Track not found"}), 404

    try:
        s3.delete_object(Bucket=B2_BUCKET, Key=MUSIC_PREFIX + t.file_name)
    except Exception:
        pass
    MusicPlaylistTrack.query.filter_by(track_id=t.id).delete()
    MusicPlaylistItem.query.filter_by(kind="track", ref_id=t.id).delete()
    db.session.delete(t)
    db.session.commit()
    return jsonify({"status": "success"})


# ---------- playlists ----------

@app.route("/api/music/playlists", methods=["GET"])
def music_list_playlists():
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    official = (MusicPlaylist.query.filter_by(is_official=True)
                .order_by(MusicPlaylist.created_at.desc()).all())
    mine = (MusicPlaylist.query.filter_by(owner_id=u.id, is_official=False)
            .order_by(MusicPlaylist.created_at.desc()).all())

    return jsonify({
        "status": "success",
        "official": [_playlist_json(p) for p in official],
        "mine": [_playlist_json(p) for p in mine],
        "is_admin": bool(_is_admin(u)),
    })


@app.route("/api/music/playlists/<int:pid>", methods=["GET"])
def music_get_playlist(pid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    p = MusicPlaylist.query.get(pid)
    if not p or not _can_view_playlist(p, u):
        return jsonify({"error": "Playlist not found"}), 404

    # tracks (direct membership)
    rows = (MusicPlaylistTrack.query.filter_by(playlist_id=p.id)
        .order_by(MusicPlaylistTrack.added_at.desc(), MusicPlaylistTrack.id.desc()).all())
    
    track_ids = [r.track_id for r in rows]
    tracks = {t.id: t for t in MusicTrack.query.filter(
        MusicTrack.id.in_(track_ids)).all()} if track_ids else {}

    tracks_out = []
    for r in rows:
        t = tracks.get(r.track_id)
        if t:
            tracks_out.append(_track_json(t))

    # child playlists
    child_items = (MusicPlaylistItem.query
                .filter_by(playlist_id=p.id, kind="playlist")
                .order_by(MusicPlaylistItem.added_at.desc(), MusicPlaylistItem.id.desc()).all())
    child_ids = [it.ref_id for it in child_items]
    children_map = {c.id: c for c in MusicPlaylist.query.filter(
        MusicPlaylist.id.in_(child_ids)).all()} if child_ids else {}

    children_out = []
    playable = list(tracks_out)
    for it in child_items:
        c = children_map.get(it.ref_id)
        if not c:
            continue
        children_out.append(_playlist_json(c))

        c_rows = (MusicPlaylistTrack.query.filter_by(playlist_id=c.id)
                .order_by(MusicPlaylistTrack.added_at.desc(), MusicPlaylistTrack.id.desc())
                .all())
        
        c_ids = [r.track_id for r in c_rows]
        if c_ids:
            c_tracks = {t.id: t for t in MusicTrack.query.filter(
                MusicTrack.id.in_(c_ids)).all()}
            for r in c_rows:
                t = c_tracks.get(r.track_id)
                if t:
                    playable.append(_track_json(t))

    return jsonify({
        "status": "success",
        "playlist": _playlist_json(p, count=len(playable)),
        "can_edit": _can_edit_playlist(p, u),
        "can_delete": _can_delete_playlist(p, u),
        "can_upload": bool(_is_admin(u)),
        "can_delete_track": bool(_is_admin(u)),
        "tracks": tracks_out,
        "children": children_out,
        "playable_tracks": playable,
    })

@app.route("/api/music/playlists", methods=["POST"])
def music_create_playlist():
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    desc = (data.get("description") or "").strip()[:200]
    official = bool(data.get("official"))

    if not name or len(name) > 80:
        return jsonify({"error": "Enter a playlist name (max 80 characters)"}), 400

    if official:
        if not _is_admin(u):
            return jsonify({"error": "Admin access required"}), 403
        p = MusicPlaylist(name=name, description=desc or None,
                          owner_id=u.id, is_official=True)
    else:
        n = MusicPlaylist.query.filter_by(owner_id=u.id, is_official=False).count()
        if n >= MAX_USER_PLAYLISTS:
            return jsonify({"error": f"You can have up to {MAX_USER_PLAYLISTS} playlists"}), 400
        p = MusicPlaylist(name=name, description=desc or None,
                          owner_id=u.id, is_official=False)

    try:
        db.session.add(p)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"❌ create playlist failed: {e}")
        return jsonify({"error": "Could not create playlist"}), 500
    return jsonify({"status": "success", "playlist": _playlist_json(p, count=0)}), 201


@app.route("/api/music/playlists/<int:pid>", methods=["PATCH"])
def music_rename_playlist(pid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    p = MusicPlaylist.query.get(pid)
    if not p or not _can_view_playlist(p, u):
        return jsonify({"error": "Playlist not found"}), 404
    if not _can_edit_playlist(p, u):
        return jsonify({"error": "You can't edit this playlist"}), 403

    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name or len(name) > 80:
        return jsonify({"error": "Enter a name (max 80 characters)"}), 400

    p.name = name
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify({"error": "Could not save"}), 500
    return jsonify({"status": "success", "playlist": _playlist_json(p)})


@app.route("/api/music/playlists/<int:pid>", methods=["DELETE"])
def music_delete_playlist(pid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    p = MusicPlaylist.query.get(pid)
    if not p or not _can_view_playlist(p, u):
        return jsonify({"error": "Playlist not found"}), 404
    if not _can_delete_playlist(p, u):
        return jsonify({"error": "You can't delete this playlist"}), 403

    try:
        MusicPlaylistTrack.query.filter_by(playlist_id=p.id).delete()
        MusicPlaylistItem.query.filter_by(playlist_id=p.id).delete()
        MusicPlaylistItem.query.filter_by(kind="playlist", ref_id=p.id).delete()
        db.session.delete(p)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"❌ delete playlist failed: {e}")
        return jsonify({"error": "Could not delete playlist"}), 500
    return jsonify({"status": "success"})


@app.route("/api/music/playlists/<int:pid>/tracks", methods=["POST"])
def music_add_to_playlist(pid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    p = MusicPlaylist.query.get(pid)
    if not p or not _can_view_playlist(p, u):
        return jsonify({"error": "Playlist not found"}), 404
    if not _can_edit_playlist(p, u):
        return jsonify({"error": "You can't edit this playlist"}), 403

    data = request.get_json(silent=True) or {}
    try:
        tid = int(data.get("track_id"))
        if tid <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid track"}), 400

    t = MusicTrack.query.get(tid)
    if not t:
        return jsonify({"error": "Track not found"}), 404

    if MusicPlaylistTrack.query.filter_by(playlist_id=p.id, track_id=tid).first():
        return jsonify({"status": "success", "already": True})

    if MusicPlaylistTrack.query.filter_by(playlist_id=p.id).count() >= MAX_PLAYLIST_TRACKS:
        return jsonify({"error": f"A playlist can hold up to {MAX_PLAYLIST_TRACKS} songs"}), 400

    try:
        db.session.add(MusicPlaylistTrack(
            playlist_id=p.id, track_id=tid, position=_next_track_position(p.id)))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"❌ add to playlist failed: {e}")
        return jsonify({"error": "Could not add track"}), 500
    return jsonify({"status": "success", "already": False}), 201


@app.route("/api/music/playlists/<int:pid>/tracks/<int:tid>", methods=["DELETE"])
def music_remove_from_playlist(pid, tid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    p = MusicPlaylist.query.get(pid)
    if not p or not _can_view_playlist(p, u):
        return jsonify({"error": "Playlist not found"}), 404
    if not _can_edit_playlist(p, u):
        return jsonify({"error": "You can't edit this playlist"}), 403

    try:
        MusicPlaylistTrack.query.filter_by(playlist_id=p.id, track_id=tid).delete()
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify({"error": "Could not remove track"}), 500
    return jsonify({"status": "success"})

@app.route("/api/music/tracks/<int:tid>/like", methods=["POST"])
def music_like_track(tid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401
    t = MusicTrack.query.get(tid)
    if not t:
        return jsonify({"error": "Track not found"}), 404

    existing = MusicTrackLike.query.filter_by(user_id=u.id, track_id=tid).first()
    if existing:
        existing.listened_all = True
    else:
        db.session.add(MusicTrackLike(user_id=u.id, track_id=tid, listened_all=True))

    loved = _ensure_liked_playlist(u)
    now = datetime.utcnow()

    # 1) Find any child playlist of Loved Tracks that contains this track.
    child_playlists = (
        db.session.query(MusicPlaylist)
        .join(MusicPlaylistTrack, MusicPlaylistTrack.playlist_id == MusicPlaylist.id)
        .join(MusicPlaylistItem,
              (MusicPlaylistItem.ref_id == MusicPlaylist.id) &
              (MusicPlaylistItem.kind == "playlist"))
        .filter(
            MusicPlaylistTrack.track_id == tid,
            MusicPlaylistItem.playlist_id == loved.id,
        )
        .all()
    )

    if child_playlists:
        # The track is represented by its child playlist — bump the child's
        # added_at (so the card moves to top of children), AND bump the
        # track's own row inside each such child (so it moves to top inside
        # that child's expansion). Do NOT add a duplicate direct row.
        for pl in child_playlists:
            item = MusicPlaylistItem.query.filter_by(
                playlist_id=loved.id, kind="playlist", ref_id=pl.id
            ).first()
            if item:
                item.added_at = now

            row_in_child = MusicPlaylistTrack.query.filter_by(
                playlist_id=pl.id, track_id=tid
            ).first()
            if row_in_child:
                row_in_child.added_at = now
    else:
        # Not in any child of Loved Tracks — bump (or add) the direct row.
        row = MusicPlaylistTrack.query.filter_by(
            playlist_id=loved.id, track_id=tid
        ).first()
        if row:
            row.added_at = now
        else:
            db.session.add(MusicPlaylistTrack(
                playlist_id=loved.id,
                track_id=tid,
                position=_next_track_position(loved.id),
                added_at=now,
            ))

    db.session.commit()
    return jsonify({"status": "success", "liked": True})


@app.route("/api/music/tracks/<int:tid>/like", methods=["DELETE"])
def music_unlike_track(tid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401
    MusicTrackLike.query.filter_by(user_id=u.id, track_id=tid).delete()
    p = MusicPlaylist.query.filter_by(
        owner_id=u.id, is_official=False, name=LOVED_TRACKS_PLAYLIST_NAME
    ).first()
    if p:
        MusicPlaylistTrack.query.filter_by(playlist_id=p.id, track_id=tid).delete()
    db.session.commit()
    return jsonify({"status": "success", "liked": False})


from datetime import datetime, timedelta

@app.route("/api/music/tracks/<int:tid>/completed", methods=["POST"])
def music_track_completed(tid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401
    t = MusicTrack.query.get(tid)
    if not t:
        return jsonify({"error": "Track not found"}), 404

    existing = MusicTrackLike.query.filter_by(user_id=u.id, track_id=tid).first()
    if not existing:
        db.session.add(MusicTrackLike(user_id=u.id, track_id=tid, listened_all=True))
    else:
        existing.listened_all = True

    loved = _ensure_liked_playlist(u)
    now = datetime.utcnow()
    added_as_child = False

    # 0) Bump any existing child playlist of Loved Tracks that contains this
    #    track — the "activity bump" so a just-played track's child playlist
    #    moves to the top of the children section, even if 50% wasn't met.
    existing_children = (
        db.session.query(MusicPlaylistItem, MusicPlaylistTrack)
        .join(MusicPlaylistTrack,
              MusicPlaylistTrack.playlist_id == MusicPlaylistItem.ref_id)
        .filter(
            MusicPlaylistItem.playlist_id == loved.id,
            MusicPlaylistItem.kind == "playlist",
            MusicPlaylistTrack.track_id == tid,
        )
        .all()
    )
    for item, track_row in existing_children:
        item.added_at = now
        track_row.added_at = now   # bump the track's row inside the child too

    # 1) 50% threshold check for official playlists containing this track
    playlists_with_track = (
        db.session.query(MusicPlaylist)
        .join(MusicPlaylistTrack, MusicPlaylistTrack.playlist_id == MusicPlaylist.id)
        .filter(
            MusicPlaylist.is_official == True,
            MusicPlaylistTrack.track_id == tid,
        )
        .all()
    )

    for pl in playlists_with_track:
        total = MusicPlaylistTrack.query.filter_by(playlist_id=pl.id).count()
        if total == 0:
            continue

        completed = (
            db.session.query(MusicPlaylistTrack.track_id)
            .join(MusicTrackLike, MusicTrackLike.track_id == MusicPlaylistTrack.track_id)
            .filter(
                MusicPlaylistTrack.playlist_id == pl.id,
                MusicTrackLike.user_id == u.id,
                MusicTrackLike.listened_all == True,
            )
            .count()
        )

        if completed / total >= 0.5:
            exists_child = MusicPlaylistItem.query.filter_by(
                playlist_id=loved.id, kind="playlist", ref_id=pl.id
            ).first()
            if exists_child:
                exists_child.added_at = now
            else:
                db.session.add(MusicPlaylistItem(
                    playlist_id=loved.id,
                    kind="playlist",
                    ref_id=pl.id,
                    position=_next_item_position(loved.id),
                    added_at=now,
                ))
            added_as_child = True

            # Also bump the track's own row inside this child playlist
            row_in_child = MusicPlaylistTrack.query.filter_by(
                playlist_id=pl.id, track_id=tid
            ).first()
            if row_in_child:
                row_in_child.added_at = now

            # Remove any individual tracks of this playlist from Loved Tracks
            # so we don't duplicate — the child playlist represents them now.
            pl_track_ids = [
                r.track_id for r in
                MusicPlaylistTrack.query.filter_by(playlist_id=pl.id).all()
            ]
            if pl_track_ids:
                MusicPlaylistTrack.query.filter(
                    MusicPlaylistTrack.playlist_id == loved.id,
                    MusicPlaylistTrack.track_id.in_(pl_track_ids),
                ).delete(synchronize_session=False)

    # 2) If no child was added / no existing child covered this track, the
    #    track gets a direct entry in Loved Tracks (bumped to top).
    if not added_as_child and not existing_children:
        row = MusicPlaylistTrack.query.filter_by(
            playlist_id=loved.id, track_id=tid
        ).first()
        if row:
            row.added_at = now
        else:
            _add_track_to_liked(u, tid)

    db.session.commit()
    return jsonify({"status": "success"})

# ---------- child playlists inside a personal playlist ----------

@app.route("/api/music/playlists/<int:pid>/children", methods=["POST"])
def music_add_child_playlist(pid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    parent = MusicPlaylist.query.get(pid)
    if not parent or not _can_view_playlist(parent, u):
        return jsonify({"error": "Playlist not found"}), 404
    if not _can_edit_playlist(parent, u):
        return jsonify({"error": "You can't edit this playlist"}), 403
    if parent.is_official:
        return jsonify({"error": "Official playlists can't contain sub-playlists"}), 400

    data = request.get_json(silent=True) or {}
    try:
        cid = int(data.get("child_id"))
        if cid <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid playlist"}), 400

    if cid == pid:
        return jsonify({"error": "A playlist can't contain itself"}), 400

    child = MusicPlaylist.query.get(cid)
    if not child:
        return jsonify({"error": "Playlist not found"}), 404
    if not child.is_official:
        return jsonify({"error": "Only official playlists can be added"}), 400

    if MusicPlaylistItem.query.filter_by(
        playlist_id=pid, kind="playlist", ref_id=cid
    ).first():
        return jsonify({"status": "success", "already": True})

    if MusicPlaylistItem.query.filter_by(
        playlist_id=pid, kind="playlist"
    ).count() >= MAX_PLAYLIST_CHILDREN:
        return jsonify({"error": f"Up to {MAX_PLAYLIST_CHILDREN} playlists can be included"}), 400

    try:
        db.session.add(MusicPlaylistItem(
            playlist_id=pid, kind="playlist", ref_id=cid,
            position=_next_item_position(pid),
        ))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"❌ add child playlist failed: {e}")
        return jsonify({"error": "Could not add playlist"}), 500
    return jsonify({"status": "success", "already": False}), 201


@app.route("/api/music/playlists/<int:pid>/children/<int:cid>", methods=["DELETE"])
def music_remove_child_playlist(pid, cid):
    u = _music_user()
    if not u:
        return jsonify({"error": "Unauthorized"}), 401

    parent = MusicPlaylist.query.get(pid)
    if not parent or not _can_view_playlist(parent, u):
        return jsonify({"error": "Playlist not found"}), 404
    if not _can_edit_playlist(parent, u):
        return jsonify({"error": "You can't edit this playlist"}), 403

    try:
        MusicPlaylistItem.query.filter_by(
            playlist_id=pid, kind="playlist", ref_id=cid
        ).delete()
        db.session.commit()
    except Exception:
        db.session.rollback()
        return jsonify({"error": "Could not remove playlist"}), 500
    return jsonify({"status": "success"})

# ======================
# Music ends
# ======================


# ======================
# NUMBER FORMATTING HELPERS
# ======================

def format_compact_number(n, decimals=2):
    """
    Abbreviate large integers for display.

    Examples:
        999            -> "999"
        1_500          -> "1.5K"
        32_315         -> "32.32K"
        1_000_000      -> "1M"
        1_110_000      -> "1.11M"
        1_500_000_000  -> "1.5B"
        2_000_000_000_000 -> "2T"

    Returns a string. Negative numbers keep their sign.
    """
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        return "0"

    sign = "-" if n < 0 else ""
    n = abs(n)

    for threshold, suffix in (
        (1_000_000_000_000, "T"),
        (1_000_000_000,     "B"),
        (1_000_000,         "M"),
        (1_000,             "K"),
    ):
        if n >= threshold:
            value = n / threshold
            # Trim trailing .0 so 1.0M -> "1M", but keep 1.11M
            formatted = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
            return f"{sign}{formatted}{suffix}"

    return f"{sign}{int(n)}"


def format_metric(n, decimals=1):
    """
    Universal number formatter. Returns raw value, display string, and
    comma-separated full string.

    - Integers (steps, calories, counts)  → abbreviated: "32.3K", "1.5M", "2B"
    - Floats (distances, etc.)            → preserved decimals: "11.43", "24.38"
    """
    try:
        n = float(n or 0)
    except (TypeError, ValueError):
        n = 0.0

    # Integers → use compact abbreviation
    if n.is_integer():
        raw = int(n)
        return {
            "value":   raw,
            "display": format_compact_number(raw, decimals=decimals),
            "full":    f"{raw:,}",
        }

    # Floats → preserve the decimals as given
    rounded = round(n, 2)
    return {
        "value":   rounded,
        "display": f"{rounded:.2f}",
        "full":    f"{rounded:.2f}",
    }

def format_reel_duration(secs):
    secs = int(secs or 0)
    hours = secs / 3600.0
    
    # If it's less than 1 hour, we still show it in hours (e.g., 0.1 hr)
    # If it's 0 seconds, show "0 hr"
    if hours == 0:
        return "0 hr"
        
    if hours < 100:
        # Format to 1 decimal place (e.g., 1.1, 10.5)
        # .rstrip('0').rstrip('.') removes trailing zeros (e.g., 2.0 becomes 2)
        return f"{hours:.1f}".rstrip('0').rstrip('.') + " hr"
        
    # For 100+ hours, use the compact number format (e.g., 1.1M)
    return format_compact_number(round(hours), decimals=1) + " hr"

@app.route('/api/reels/time', methods=['POST'])
def add_reel_time():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    try:
        secs = int(data.get('seconds', 0))
    except (TypeError, ValueError):
        return jsonify({"error": "seconds must be a number"}), 400
    secs = max(0, min(secs, 7200))          # cap one report at 2 hours
    if secs == 0:
        return jsonify({"status": "success"}), 200

    today = datetime.now(IST).date()
    try:
        updated = ReelDaily.query.filter_by(user_id=uid, date=today).update(
            {"seconds": ReelDaily.seconds + secs}, synchronize_session=False)
        if not updated:
            db.session.add(ReelDaily(user_id=uid, date=today, seconds=secs))
        db.session.commit()
        return jsonify({"status": "success"}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Reel time save failed: {e}")
        return jsonify({"error": "Save failed"}), 500


@app.route('/api/reels/today', methods=['GET'])
def reels_today():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    today = datetime.now(IST).date()
    reel = ReelDaily.query.filter_by(user_id=uid, date=today).first()
    log = StepLog.query.filter_by(user_id=uid, date=today).first()

    reel_seconds = reel.seconds if reel else 0
    steps = ((log.walking_steps or 0) + (log.treadmill_steps or 0)) if log else 0

    return jsonify({
        "status": "success",
        "reel_seconds": reel_seconds,
        "reel_minutes": round(reel_seconds / 60),
        "steps": steps,
    }), 200

B2_BUCKET = os.getenv('BACKBLAZE_BUCKET_NAME')
_b2_endpoint = (os.getenv('BACKBLAZE_ENDPOINT') or '').strip()
if _b2_endpoint and not _b2_endpoint.startswith('http'):
    _b2_endpoint = 'https://' + _b2_endpoint

def _make_s3():
    base = dict(
        signature_version='s3v4',
        s3={'addressing_style': 'path'},          # same as your Django code
        connect_timeout=10, read_timeout=30,
        retries={'max_attempts': 2},
    )
    try:   # newer botocore only
        cfg = Config(**base,
                     request_checksum_calculation='when_required',
                     response_checksum_validation='when_required')
    except TypeError:
        cfg = Config(**base)
    return boto3.client(
        's3',
        endpoint_url=_b2_endpoint,
        aws_access_key_id=os.getenv('BACKBLAZE_KEY_ID'),
        aws_secret_access_key=os.getenv('BACKBLAZE_APPLICATION_KEY'),
        region_name=os.getenv('BACKBLAZE_REGION'),
        config=cfg,
    )

s3 = _make_s3()
B2_PREFIX = 'chat/'
SIGNED_URL_TTL = 3600

@app.before_request
def _log_options():
    if request.method == 'OPTIONS':
        print(f"[OPTIONS] {request.path} "
              f"origin={request.headers.get('Origin')!r} "
              f"acrm={request.headers.get('Access-Control-Request-Method')!r} "
              f"acrh={request.headers.get('Access-Control-Request-Headers')!r}",
              flush=True)

@app.route('/api/admin/b2-check', methods=['GET'])
def b2_check():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401
    if not _is_admin(User.query.get(session['user_id'])):
        return jsonify({"error": "Forbidden"}), 403

    report = {
        "bucket": B2_BUCKET,
        "endpoint": _b2_endpoint,
        "region": os.getenv('BACKBLAZE_REGION'),
        "key_id_set": bool(os.getenv('BACKBLAZE_KEY_ID')),
        "app_key_set": bool(os.getenv('BACKBLAZE_APPLICATION_KEY')),
    }
    key = f"{B2_PREFIX}_healthcheck_{secrets.token_hex(4)}.txt"
    try:
        s3.put_object(Bucket=B2_BUCKET, Key=key, Body=b"ok")
        report["write"] = True
        report["read"] = s3.get_object(Bucket=B2_BUCKET, Key=key)["Body"].read() == b"ok"
        s3.delete_object(Bucket=B2_BUCKET, Key=key)
        report["delete"] = True
        report["status"] = "connected"
        return jsonify(report), 200
    except Exception as e:
        report["status"] = "failed"
        report["error"] = f"{type(e).__name__}: {e}"
        return jsonify(report), 500

@app.route('/api/b2-test/<secret_code>')
def b2_test(secret_code):
    import hmac
    expected = (os.getenv("REPORT_SECRET") or "").strip()
    if not expected or not hmac.compare_digest(secret_code.strip(), expected):
        return jsonify({"error": "Unauthorized"}), 401

    report = {
        "bucket": B2_BUCKET,
        "endpoint": _b2_endpoint,
        "region": os.getenv('BACKBLAZE_REGION'),
        "key_id_set": bool(os.getenv('BACKBLAZE_KEY_ID')),
        "app_key_set": bool(os.getenv('BACKBLAZE_APPLICATION_KEY')),
    }
    key = f"{B2_PREFIX}_healthcheck_{secrets.token_hex(4)}.txt"
    t0 = time.time()
    try:
        s3.put_object(Bucket=B2_BUCKET, Key=key, Body=b"ok")
        report["write"] = True
        report["read"] = s3.get_object(Bucket=B2_BUCKET, Key=key)["Body"].read() == b"ok"
        s3.delete_object(Bucket=B2_BUCKET, Key=key)
        report["delete"] = True
        report["status"] = "connected"
        code = 200
    except Exception as e:
        report["status"] = "failed"
        report["error"] = f"{type(e).__name__}: {e}"
        code = 500
    report["seconds"] = round(time.time() - t0, 2)
    return jsonify(report), code

def now_ist_naive() -> datetime:
    """IST clock time, no tzinfo — safe for MySQL DATETIME columns and delta math."""
    return datetime.now(IST).replace(tzinfo=None)

@app.route('/api/festival', methods=['GET'])
def get_festival():
    # You can hardcode this, or read it from your database
    fest_name = os.getenv("FEST_NAME")
    fest_message = os.getenv("FEST_MESSAGE")
    base_api_url = os.getenv("API_BASE_URL")
    gif_name = os.getenv("GIF_NAME")
    formatted_gif_url = f"{base_api_url}/static/{gif_name}"
    return jsonify({
        "active": True,
        "name": fest_name,
        "message": fest_message,
        # Host the GIF anywhere (S3, Imgur, your server's static folder, etc.)
        "gif_url": formatted_gif_url
    }), 200

@app.before_request
def _track_api_calls():
    # We only want to track /api/ routes to avoid counting static files or page loads
    if request.path.startswith('/api/') and request.method != 'OPTIONS':
        try:
            stat = AppStat.query.filter_by(key='total_api_calls').first()
            if not stat:
                stat = AppStat(key='total_api_calls', value=1)
                db.session.add(stat)
            else:
                stat.value += 1
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            print(f"❌ Failed to track API call: {e}")

@app.before_request
def _touch_last_seen():
    if request.path.startswith('/api/admin/'):
        return
    if request.method == 'OPTIONS':
        return
    uid = session.get('user_id')
    if not uid:
        return
    try:
        u = User.query.get(uid)
        now = now_ist_naive()
        if u and (not u.last_seen or (now - u.last_seen).total_seconds() > 60):
            u.last_seen = now
            db.session.commit()
    except Exception:
        db.session.rollback()

def _humanize(delta: timedelta) -> str:
    secs = int(delta.total_seconds())
    if secs < 60:
        return f"{secs}s"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m"
    hrs = mins // 60
    if hrs < 24:
        return f"{hrs}h"
    days = hrs // 24
    return f"{days}d"

@app.route('/api/admin/verify-pin', methods=['POST'])
def verify_super_admin_pin():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    current = User.query.get(session['user_id'])
    if not _is_admin(current):
        return jsonify({"error": "Forbidden"}), 403

    data = request.get_json()
    entered_pin = str(data.get('pin', '')).strip()
    correct_pin = os.getenv('SUPER_ADMIN_PIN')

    if entered_pin == correct_pin:
        session['super_admin_access'] = True
        return jsonify({"status": "success", "message": "Access Granted"}), 200
    else:
        return jsonify({"error": "Invalid PIN"}), 403

@app.route('/api/superadmin/teams', methods=['GET'])
def superadmin_list_teams():
    if 'user_id' not in session or not session.get('super_admin_access'):
        return jsonify({"error": "Super Admin Access Required"}), 403

    teams = Team.query.filter_by(is_direct=False).order_by(Team.id.desc()).all()

    out = []
    now = now_ist_naive()
    ONLINE_WINDOW = timedelta(minutes=15)
    current_user_id = session['user_id']

    for t in teams:
        admin = User.query.get(t.created_by)

        delta = now - t.created_at
        if delta.days > 0:
            age = f"{delta.days}d ago"
        elif delta.seconds > 3600:
            age = f"{delta.seconds // 3600}h ago"
        else:
            age = f"{delta.seconds // 60}m ago"

        members_data = []
        online_count = 0
        signed_in_count = 0
        is_admin_flag = False

        for m in t.members:
            u = User.query.get(m.user_id)
            if not u:
                continue

            # Build the members array so the frontend can de-dupe properly
            members_data.append({
                "user_id": u.id,
                "name": u.name,
                "role": m.role,
                "is_signed_in": u.is_signed_in,
                "last_seen": u.last_seen.isoformat() if u.last_seen else None,
            })

            if u.is_signed_in:
                signed_in_count += 1
            if u.last_seen and (now - u.last_seen) <= ONLINE_WINDOW:
                online_count += 1

            if u.id == current_user_id and m.role == 'admin':
                is_admin_flag = True

        out.append({
            "id": t.id,
            "name": t.name,
            "join_code": t.join_code,
            "created_by": admin.name if admin else "Unknown",
            "created_at_label": age,
            "member_count": len(t.members),
            "online_member_count": online_count,
            "signed_in_member_count": signed_in_count,
            "is_admin": is_admin_flag, # ✅ Added this
            "members": members_data,   # ✅ Added this so stats calculate correctly
        })
    return jsonify({"status": "success", "teams": out}), 200

@app.route('/api/superadmin/teams/<int:team_id>', methods=['DELETE'])
def superadmin_delete_team(team_id):
    if 'user_id' not in session or not session.get('super_admin_access'):
        return jsonify({"error": "Super Admin Access Required"}), 403

    team = Team.query.get(team_id)
    if not team:
        return jsonify({"error": "Team not found"}), 404

    # superadmin_delete_team
    try:
        _purge_team(team)
        return jsonify({"status": "success", "message": f"Team #{team_id} deleted"}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Delete team failed: {e}")
        return jsonify({"status": "error", "message": "Delete failed"}), 500

@app.route('/api/teams/<int:team_id>/leaderboard', methods=['GET'])
def team_leaderboard(team_id):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    # Verify membership
    if not TeamMember.query.filter_by(team_id=team_id, user_id=session['user_id']).first():
        return jsonify({"error": "You are not in this team"}), 403

    today = datetime.now(IST).date()
    start_of_month = today.replace(day=1) 

    members = TeamMember.query.filter_by(team_id=team_id).all()
    user_ids = [m.user_id for m in members]
    users = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}

    # One query for the whole month: {date: {user_id: steps}}
    logs = StepLog.query.filter(
        StepLog.user_id.in_(user_ids),
        StepLog.date >= start_of_month,
        StepLog.date <= today,
    ).all()
    by_day = {}
    for l in logs:
        day = by_day.setdefault(l.date, {})
        day[l.user_id] = day.get(l.user_id, 0) + (l.walking_steps or 0)
        
    def entry(uid, steps, **extra):
        u = users[uid]
        return {
            "user_id": u.id,
            "name": u.name,
            "email": u.email,
            "avatar_url": _avatar_url(u),
            "avatar_key": u.avatar_file,
            "steps": steps,
            **extra,
        }

    # ---- DAILY ----
    today_steps = by_day.get(today, {})
    daily_stats = [entry(uid, today_steps.get(uid, 0)) for uid in user_ids if uid in users]
    daily_stats.sort(key=lambda x: (-x["steps"], x["name"].lower()))
    daily_winner = daily_stats[0] if daily_stats and daily_stats[0]["steps"] > 0 else None

    # ✅ NEW: all members tied for #1 (same top steps)
    if daily_winner:
        top_steps = daily_winner["steps"]
        daily_winners = [e for e in daily_stats if e["steps"] == top_steps]
    else:
        daily_winners = []

    # ---- MONTHLY: count 1st-place days ----
    first_places = {uid: 0 for uid in user_ids}
    totals = {uid: 0 for uid in user_ids}
    for day, per_user in by_day.items():
        for uid, s in per_user.items():
            totals[uid] = totals.get(uid, 0) + s
        top = max(per_user.values(), default=0)
        if top > 0:
            for uid, s in per_user.items():
                if s == top:                    # ties share the 1st rank
                    first_places[uid] += 1

    monthly_stats = [
        entry(uid, totals.get(uid, 0), first_places=first_places.get(uid, 0))
        for uid in user_ids if uid in users
    ]
    monthly_stats.sort(key=lambda x: (-x["steps"], x["name"].lower()))

    # Winner = most 1st-place days, tie-break by total steps
    contenders = [e for e in monthly_stats if e["first_places"] > 0]

    if contenders:
        best_fp = max(e["first_places"] for e in contenders)
        top_fp = [e for e in contenders if e["first_places"] == best_fp]
        best_steps = max(e["steps"] for e in top_fp)
        monthly_winners = [e for e in top_fp if e["steps"] == best_steps]
        monthly_winner = monthly_winners[0]
    else:
        monthly_winners = []
        monthly_winner = None

    return jsonify({
        "status": "success",
        "daily_winner": daily_winner,
        "daily_winners": daily_winners,       # ✅ new
        "monthly_winner": monthly_winner,
        "monthly_winners": monthly_winners,   # ✅ new
        "daily_leaderboard": daily_stats,
        "monthly_leaderboard": monthly_stats,
    }), 200

# --- TEAM MANAGEMENT ROUTES ---

MAX_TEAMS_PER_USER = 10

@app.route('/api/teams/my-teams', methods=['GET'])
def get_my_team():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    # Get ALL memberships for this user
    memberships = TeamMember.query.filter_by(user_id=session['user_id']).all()
    if not memberships:
        return jsonify({"status": "success", "teams": []}), 200

    today = datetime.now(IST).date()
    teams_data = []

    for membership in memberships:
        team = Team.query.get(membership.team_id)
        if not team or team.is_direct:
            continue

        members_data = []
        for m in team.members:
            user = User.query.get(m.user_id)
            if not user:
                continue
            log = StepLog.query.filter_by(user_id=user.id, date=today).first()
            steps = (log.walking_steps or 0) + (log.treadmill_steps or 0) if log else 0

            members_data.append({
                "user_id": user.id,
                "name": user.name,
                "role": m.role,
                "steps_today": steps,
                "is_signed_in": user.is_signed_in,
                "last_seen": (user.last_seen.isoformat() + "+05:30") if user.last_seen else None,
                "avatar_url": _avatar_url(user),
                "avatar_key": user.avatar_file,
            })

        teams_data.append({
            "id": team.id,
            "name": team.name,
            "join_code": team.join_code,
            "is_admin": membership.role == 'admin',
            "current_user_id": session['user_id'],
            "members": members_data
        })

    return jsonify({"status": "success", "teams": teams_data}), 200

from sqlalchemy import distinct

@app.route('/api/users/active', methods=['GET'])
def get_active_users():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401
    try:
        my_ids = [r[0] for r in (db.session.query(TeamMember.team_id)
                  .join(Team, Team.id == TeamMember.team_id)
                  .filter(TeamMember.user_id == uid, Team.is_direct == False).all())]
        if not my_ids:
            return jsonify({"status": "success", "users": []}), 200
        users = (db.session.query(User)
                 .join(TeamMember, TeamMember.user_id == User.id)
                 .join(Team, Team.id == TeamMember.team_id)
                 .filter(TeamMember.team_id.in_(my_ids), Team.is_direct == False,
                         User.id != uid)
                 .distinct().order_by(User.name).all())
        return jsonify({"status": "success",
                        "users": [{"user_id": u.id, "name": u.name} for u in users]}), 200
    except Exception as e:
        print(f"❌ active users failed: {e}")
        return jsonify({"status": "error", "message": "Could not load users"}), 500
    
from urllib.parse import quote  # add at top of file

# --- Direct Message ---
def _group_team_count(uid):
    return (db.session.query(TeamMember.id)
            .join(Team, Team.id == TeamMember.team_id)
            .filter(TeamMember.user_id == uid, Team.is_direct == False)
            .count())

from sqlalchemy.exc import IntegrityError

def _share_a_team(a, b):
    def group_ids(uid):
        rows = (db.session.query(TeamMember.team_id)
                .join(Team, Team.id == TeamMember.team_id)
                .filter(TeamMember.user_id == uid, Team.is_direct == False).all())
        return {r[0] for r in rows}
    return bool(group_ids(a) & group_ids(b))


@app.route('/api/dm/start', methods=['POST'])
def dm_start():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    try:
        other_id = int(data.get('user_id'))
    except (TypeError, ValueError):
        return jsonify({"error": "user_id is required"}), 400
    if other_id == uid:
        return jsonify({"error": "You can't message yourself"}), 400

    other = User.query.get(other_id)
    if not other:
        return jsonify({"error": "User not found"}), 404

    key = f"{min(uid, other_id)}_{max(uid, other_id)}"
    team = Team.query.filter_by(dm_key=key).first()

    if not team:
        # Privacy: only allow DMs between people who share at least one team
        if not _share_a_team(uid, other_id):
            return jsonify({"error": "You can only message people in your teams"}), 403
        try:
            team = Team(name="Direct", created_by=uid, is_direct=True, dm_key=key)
            db.session.add(team)
            db.session.flush()
            db.session.add(TeamMember(team_id=team.id, user_id=uid, role='member'))
            db.session.add(TeamMember(team_id=team.id, user_id=other_id, role='member'))
            db.session.commit()
        except IntegrityError:           # the other person created it first
            db.session.rollback()
            team = Team.query.filter_by(dm_key=key).first()
        except Exception as e:
            db.session.rollback()
            print(f"❌ DM start failed: {e}")
            return jsonify({"error": "Could not start chat"}), 500

    return jsonify({
        "status": "success",
        "team_id": team.id,
        "other": {"id": other.id, "name": other.name},
    }), 200


@app.route('/api/dm/list', methods=['GET'])
def dm_list():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    rows = (db.session.query(Team, TeamMember)
            .join(TeamMember, TeamMember.team_id == Team.id)
            .filter(TeamMember.user_id == uid, Team.is_direct == True).all())

    out = []
    for team, mine in rows:
        other_m = TeamMember.query.filter(
            TeamMember.team_id == team.id, TeamMember.user_id != uid).first()
        other = User.query.get(other_m.user_id) if other_m else None
        if not other:
            continue

        last = (TeamMessage.query.filter_by(team_id=team.id)
                .order_by(TeamMessage.id.desc()).first())
        if not last:
            continue          # hide empty chats, like WhatsApp

        if last.deleted_at:
            preview = "🚫 Message deleted"
        elif last.body:
            preview = ("↩️ Story: " if last.story_id else "") + last.body[:80]
        else:
            preview = _attachment_label(
                (last.attachment_file or '').rsplit('.', 1)[-1].lower() in IMAGE_EXTS,
                last.attachment_name or "File")

        unread = TeamMessage.query.filter(
            TeamMessage.team_id == team.id,
            TeamMessage.id > (mine.last_read_id or 0),
            TeamMessage.user_id != uid,
            TeamMessage.deleted_at.is_(None),
        ).count()

        # ✅ NEW: Check if the OTHER person has read our last message
        last_read_by_other = False
        if last.user_id == uid:  # Only matters if I sent the last message
            last_read_by_other = (other_m.last_read_id or 0) >= last.id

        out.append({
            "team_id": team.id,
            "other": {
                "id": other.id, 
                "name": other.name,
                "avatar_url": _avatar_url(other),
                "avatar_key": other.avatar_file,
            },
            "last_message": preview,
            "last_from_me": last.user_id == uid,
            "last_at": _iso_utc(last.created_at),
            "last_id": last.id,
            "unread": unread,
            "last_read_by_other": last_read_by_other, # ✅ ADD THIS
        })

    out.sort(key=lambda x: x["last_id"], reverse=True)
    return jsonify({"status": "success", "chats": out}), 200

# ── TEAM CHAT ──────────────────────────────────────────────
import re

UPLOAD_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'chat_uploads')
os.makedirs(UPLOAD_DIR, exist_ok=True)
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
IMAGE_EXTS = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'heic', 'heif'}
FILE_EXTS = {'pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx', 'txt', 'csv',
             'rtf', 'zip', 'mp3', 'm4a', 'mp4'}
ALLOWED_EXTS = IMAGE_EXTS | FILE_EXTS
MIME_TO_EXT = {
    'image/jpeg': 'jpg', 'image/jpg': 'jpg', 'image/pjpeg': 'jpg',
    'image/png': 'png', 'image/gif': 'gif', 'image/webp': 'webp',
    'image/heic': 'heic', 'image/heif': 'heif', 'application/pdf': 'pdf',
}
STORED_NAME_RE = re.compile(r'^[a-f0-9]{32}\.[a-z0-9]{1,5}$')

PRESENCE_TTL_SECONDS = 8  # app polls every 3s

@app.errorhandler(413)
def _too_large(e):
    p = request.path
    if p == '/api/stories':
        msg = "File too large. Images: max 30 MB, videos: max 50 MB."
    elif p.startswith('/api/profile/avatar'):
        msg = "Image too large (max 5 MB)"
    elif '/messages' in p:
        msg = "File too large (max 10 MB)"
    else:
        msg = "File too large"
    return jsonify({"error": msg}), 413

# ---------- helpers ----------
def _iso_utc(dt):
    return dt.isoformat() + "+00:00" if dt else None

def _parse_utc(s):
    try:
        return datetime.fromisoformat((s or '').replace('Z', '')).replace(tzinfo=None)
    except (ValueError, TypeError):
        return None

def _attachment_dict(m):
    if not m.attachment_file or m.deleted_at:
        return None
    ext = m.attachment_file.rsplit('.', 1)[-1].lower()
    return {
        "file": m.attachment_file,
        "name": m.attachment_name or m.attachment_file,
        "mime": m.attachment_mime,
        "size": m.attachment_size or 0,
        "is_image": ext in IMAGE_EXTS,
    }

def _attachment_label(is_image, name):
    return "📷 Photo" if is_image else f"📎 {name}"

def _remove_chat_file(stored):
    if stored and STORED_NAME_RE.match(stored):
        try:
            s3.delete_object(Bucket=B2_BUCKET, Key=B2_PREFIX + stored)
        except Exception as e:
            print(f"❌ B2 delete failed: {e}")

import mimetypes

def _save_chat_upload(file_storage):
    """Returns (info, error)."""
    original = file_storage.filename or ''
    ext = os.path.splitext(original)[1].lower().lstrip('.')
    mime = (file_storage.mimetype or '').lower()
    if ext not in ALLOWED_EXTS:
        ext = MIME_TO_EXT.get(mime, ext)
    if ext not in ALLOWED_EXTS:
        return None, "This file type is not allowed"

    # Read the whole file into memory (max 10 MB) so B2 receives plain bytes

    data = file_storage.read()
    size = len(data)
    if size == 0:
        return None, "The file is empty"
    if size > MAX_UPLOAD_BYTES:
        return None, "File too large (max 10 MB)"

    # DIAGNOSTIC: shows whether the app sent a real file
    print(f"[upload] name={original!r} ext={ext} size={size} head={data[:12].hex()}", flush=True)

    ctype = mimetypes.guess_type(f"x.{ext}")[0] or mime or 'application/octet-stream'
    stored = f"{secrets.token_hex(16)}.{ext}"
    try:
        s3.upload_fileobj(
            io.BytesIO(data),
            B2_BUCKET,
            B2_PREFIX + stored,
            ExtraArgs={'ContentType': ctype},
        )
    except Exception as e:
        print(f"❌ B2 upload failed: {e}")
        return None, "Upload failed. Please try again."

    display = secure_filename(original) or f"attachment.{ext}"
    return {
        "file": stored,
        "name": display[:200],
        "mime": (ctype or mime)[:100] or None,
        "size": size,
        "is_image": ext in IMAGE_EXTS,
    }, None

def _clean_mentions(team_id, raw_mentions, sender_id):
    ids = []
    if isinstance(raw_mentions, list):
        member_ids = {m.user_id for m in TeamMember.query.filter_by(team_id=team_id).all()}
        for x in raw_mentions:
            try:
                i = int(x)
            except (TypeError, ValueError):
                continue
            if i in member_ids and i != sender_id and i not in ids:
                ids.append(i)
    return ids

# ---------- presence (stored in DB so every worker sees it) ----------
def mark_presence(team_id, user_id):
    try:
        row = TeamPresence.query.filter_by(team_id=team_id, user_id=user_id).first()
        now = datetime.utcnow()
        if row:
            row.last_seen = now
        else:
            db.session.add(TeamPresence(team_id=team_id, user_id=user_id, last_seen=now))
        db.session.commit()
    except Exception:
        db.session.rollback()

def clear_presence(team_id, user_id):
    try:
        TeamPresence.query.filter_by(team_id=team_id, user_id=user_id).delete()
        db.session.commit()
    except Exception:
        db.session.rollback()

def viewing_user_ids(team_id):
    cutoff = datetime.utcnow() - timedelta(seconds=PRESENCE_TTL_SECONDS)
    rows = TeamPresence.query.filter(
        TeamPresence.team_id == team_id, TeamPresence.last_seen >= cutoff
    ).all()
    return {r.user_id for r in rows}

def _purge_team(team):
    files = [f for (f,) in db.session.query(TeamMessage.attachment_file)
             .filter(TeamMessage.team_id == team.id,
                     TeamMessage.attachment_file.isnot(None)).all()]
    TeamPresence.query.filter_by(team_id=team.id).delete()
    TeamMessage.query.filter_by(team_id=team.id).delete()
    TeamMember.query.filter_by(team_id=team.id).delete()
    db.session.delete(team)
    db.session.commit()
    for f in files:          # only after the DB commit succeeds
        _remove_chat_file(f)

# ---------- serializer ----------
def _serialize_messages(msgs, current_user_id=None, team_id=None):
    if not msgs:
        return []

    reply_ids = {m.reply_to_id for m in msgs if m.reply_to_id}
    replies = {}
    if reply_ids:
        replies = {r.id: r for r in TeamMessage.query.filter(TeamMessage.id.in_(reply_ids)).all()}

    parsed, user_ids = {}, set()
    for m in msgs:
        try:
            ids = json.loads(m.mentions) if m.mentions else []
        except (ValueError, TypeError):
            ids = []
        parsed[m.id] = ids
        user_ids.add(m.user_id)
        user_ids.update(ids)
    user_ids.update(r.user_id for r in replies.values())

    user_ids.update(m.story_owner_id for m in msgs if m.story_owner_id)
    story_ids = {m.story_id for m in msgs if m.story_id}
    live_stories = {}
    if story_ids:
        live_stories = {s.id: s for s in
                        _active_stories().filter(Story.id.in_(story_ids)).all()}

    users = {u.id: u for u in User.query.filter(User.id.in_(user_ids)).all()}

    # ✅ NEW: Safely calculate max read ID by others
    max_read_id_by_other = 0
    if current_user_id and team_id:
        other_memberships = TeamMember.query.filter(
            TeamMember.team_id == team_id, 
            TeamMember.user_id != current_user_id
        ).all()
        if other_memberships:
            max_read_id_by_other = max((m.last_read_id or 0) for m in other_memberships)

    out = []
    for m in msgs:
        deleted = m.deleted_at is not None
        u = users.get(m.user_id)
        r = replies.get(m.reply_to_id)
        ru = users.get(r.user_id) if r else None

        reply_obj = None
        if r:
            if r.deleted_at:
                rbody, rdel = "", True
            else:
                rbody, rdel = (r.body or "")[:120], False
                if not rbody:
                    ra = _attachment_dict(r)
                    if ra:
                        rbody = _attachment_label(ra["is_image"], ra["name"])
            reply_obj = {
                "id": r.id,
                "user_id": r.user_id,
                "name": ru.name if ru else "Unknown",
                "body": rbody,
                "deleted": rdel,
            }

        if m.story_id and not deleted:
            st = live_stories.get(m.story_id)
            owner = users.get(m.story_owner_id)
            kind = (st.media_type if st else m.story_media_type) or 'image'
            reply_obj = {
                "id": m.story_id,
                "user_id": m.story_owner_id,
                "name": owner.name if owner else "Unknown",
                "body": "",
                "deleted": False,
                "story_id": m.story_id,
                "story_available": bool(st),
                "story_media_type": kind,
                "story_caption": (st.caption if st else m.story_caption),
                "story_thumb": _story_url(st.file) if (st and kind == 'image') else None,
            }

        out.append({
            "id": m.id,
            "user_id": m.user_id,
            "name": u.name if u else "Unknown",
            "body": "" if deleted else m.body,
            "created_at": _iso_utc(m.created_at),
            "edited_at": None if deleted else _iso_utc(m.edited_at),
            "deleted_at": _iso_utc(m.deleted_at),
            "attachment": _attachment_dict(m),
            "reply_to": reply_obj,
            "mentions": [] if deleted else [
                {"user_id": i, "name": users[i].name}
                for i in parsed[m.id] if i in users
            ],
            # ✅ NEW: Read status
            "read_by_other": m.id <= max_read_id_by_other,
        })
    return out

# In-memory typing state: { team_id: { user_id: (name, expiry_timestamp) } }
TEAM_TYPING_STATE = {}
TYPING_TTL_SECONDS = 5.0

@app.route('/api/teams/<int:team_id>/typing', methods=['POST'])
def set_team_typing(team_id):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    membership = TeamMember.query.filter_by(
        team_id=team_id, user_id=session['user_id']
    ).first()
    if not membership:
        return jsonify({"error": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    is_typing = bool(data.get('is_typing'))
    user = User.query.get(session['user_id'])
    if not user:
        return jsonify({"error": "User not found"}), 404

    bucket = TEAM_TYPING_STATE.setdefault(team_id, {})
    if is_typing:
        bucket[user.id] = (user.name, time.time() + TYPING_TTL_SECONDS)
    else:
        bucket.pop(user.id, None)

    return jsonify({"status": "success"}), 200

@app.route('/api/teams/<int:team_id>/presence', methods=['POST'])
def set_team_presence(team_id):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401
    membership = TeamMember.query.filter_by(
        team_id=team_id, user_id=session['user_id']
    ).first()
    if not membership:
        return jsonify({"error": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    if data.get('active'):
        mark_presence(team_id, session['user_id'])
    else:
        clear_presence(team_id, session['user_id'])
    return jsonify({"status": "success"}), 200

@app.route('/api/teams/<int:team_id>/messages', methods=['GET'])
def get_team_messages(team_id):
    """
    Modes:
      (none)        -> latest page (initial load)
      ?before=<id>  -> older page
      ?since=<id>   -> new messages, plus edited/deleted ones since ?sync=<server_utc>
    Always returns other_read_id: the highest message id read by the other member(s).
    """
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    uid = session['user_id']

    membership = TeamMember.query.filter_by(
        user_id=uid, team_id=team_id
    ).first()
    if not membership:
        return jsonify({"error": "You are not in this team"}), 403

    server_utc = datetime.utcnow()           # taken BEFORE queries so no change is missed
    mark_presence(team_id, uid)

    since_id = request.args.get('since', type=int)
    before_id = request.args.get('before', type=int)
    page = min(max(request.args.get('limit', 60, type=int), 1), 100)
    sync_dt = _parse_utc(request.args.get('sync'))

    has_more = False
    changed = []

    if before_id:
        rows = (TeamMessage.query
                .filter(TeamMessage.team_id == team_id, TeamMessage.id < before_id)
                .order_by(TeamMessage.id.desc()).limit(page + 1).all())
        has_more = len(rows) > page
        msgs = list(reversed(rows[:page]))

    elif since_id is not None:
        msgs = (TeamMessage.query
                .filter(TeamMessage.team_id == team_id, TeamMessage.id > since_id)
                .order_by(TeamMessage.id.asc()).limit(200).all())

        if sync_dt:
            ch = (TeamMessage.query
                  .filter(TeamMessage.team_id == team_id,
                          TeamMessage.id <= since_id,
                          or_(TeamMessage.edited_at > sync_dt,
                              TeamMessage.deleted_at > sync_dt))
                  .order_by(TeamMessage.id.asc()).limit(200).all())
            changed = _serialize_messages(ch, uid, team_id)

    else:
        rows = (TeamMessage.query.filter_by(team_id=team_id)
                .order_by(TeamMessage.id.desc()).limit(page + 1).all())
        has_more = len(rows) > page
        msgs = list(reversed(rows[:page]))

    out = _serialize_messages(msgs, uid, team_id)

    # Mark as read (initial load and polling, not "load older")
    if not before_id and msgs:
        newest = msgs[-1].id
        if newest > (membership.last_read_id or 0):
            try:
                membership.last_read_id = newest
                db.session.commit()
            except Exception:
                db.session.rollback()

    # typing indicators
    now_ts = time.time()
    bucket = TEAM_TYPING_STATE.get(team_id, {})
    typing_users, expired_ids = [], []
    for t_uid, (uname, exp) in bucket.items():
        if exp > now_ts:
            typing_users.append({"user_id": t_uid, "name": uname})
        else:
            expired_ids.append(t_uid)
    for t_uid in expired_ids:
        bucket.pop(t_uid, None)

    online_ids = sorted(viewing_user_ids(team_id))

    # Highest message id the other member(s) have read.
    # The app turns every one of my messages with id <= this value blue.
    other_memberships = TeamMember.query.filter(
        TeamMember.team_id == team_id,
        TeamMember.user_id != uid
    ).all()
    other_read_id = (
        max((m.last_read_id or 0) for m in other_memberships)
        if other_memberships else 0
    )

    return jsonify({
        "status": "success",
        "messages": out,
        "changed": changed,
        "other_read_id": other_read_id,
        "has_more": has_more,
        "typing_users": typing_users,
        "online_user_ids": online_ids,
        "online_count": len(online_ids),
        "server_utc": server_utc.isoformat(),
        "server_now": now_ist_naive().isoformat() + "+05:30",
    }), 200

@app.route('/api/teams/<int:team_id>/read', methods=['POST'])
def mark_team_read(team_id):
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401
    m = TeamMember.query.filter_by(team_id=team_id, user_id=uid).first()
    if not m:
        return jsonify({"error": "Forbidden"}), 403
    last = db.session.query(db.func.max(TeamMessage.id)).filter(
        TeamMessage.team_id == team_id).scalar() or 0
    try:
        if last > (m.last_read_id or 0):
            m.last_read_id = last
            db.session.commit()
    except Exception:
        db.session.rollback()
    return jsonify({"status": "success"}), 200

def build_push_preview(text, limit=100):
    """Single-line, trimmed preview for a notification body."""
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= limit else t[:limit - 1].rstrip() + "…"

@app.route('/api/teams/<int:team_id>/messages', methods=['POST'])
def post_team_message(team_id):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    import time
    print(f"[HIT] {time.time():.3f} POST /teams/{team_id}/messages "
          f"ct={request.content_type!r} cl={request.content_length} "
          f"te={request.headers.get('Transfer-Encoding')!r}",
          flush=True)

    sender_id = session['user_id']

    membership = TeamMember.query.filter_by(user_id=sender_id, team_id=team_id).first()
    if not membership:
        return jsonify({"error": "You are not in this team"}), 403

    # JSON (text only) or multipart (text + file)
    upload = None
    if (request.mimetype or '').startswith('multipart/'):
        form = request.form
        body = (form.get('body') or '').strip()
        reply_to_id = form.get('reply_to_id')
        try:
            raw_mentions = json.loads(form.get('mentions') or '[]')
        except (ValueError, TypeError):
            raw_mentions = []
        upload = request.files.get('file')
        if upload is not None and not upload.filename:
            upload = None
    else:
        data = request.get_json(silent=True) or {}
        body = (data.get('body') or '').strip()
        reply_to_id = data.get('reply_to_id')
        raw_mentions = data.get('mentions') or []

    if reply_to_id in ('', 'null', 'undefined'):
        reply_to_id = None

    if not body and upload is None:
        return jsonify({"error": "Message cannot be empty"}), 400
    if len(body) > 1000:
        return jsonify({"error": "Message too long (max 1000 chars)"}), 400

    # ── Reply target (must be in the same team) ──
    if reply_to_id is not None:
        try:
            reply_to_id = int(reply_to_id)
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid reply target"}), 400
        if not TeamMessage.query.filter_by(id=reply_to_id, team_id=team_id).first():
            return jsonify({"error": "Reply target not found"}), 400

    mention_ids = _clean_mentions(team_id, raw_mentions, sender_id)

    attachment = None
    if upload is not None:
        attachment, err = _save_chat_upload(upload)
        if err:
            return jsonify({"error": err}), 400

    try:
        msg = TeamMessage(
            team_id=team_id,
            user_id=sender_id,
            body=body,
            reply_to_id=reply_to_id,
            mentions=json.dumps(mention_ids) if mention_ids else None,
            attachment_file=attachment["file"] if attachment else None,
            attachment_name=attachment["name"] if attachment else None,
            attachment_mime=attachment["mime"] if attachment else None,
            attachment_size=attachment["size"] if attachment else None,
        )
        db.session.add(msg)
        db.session.commit()

        TEAM_TYPING_STATE.get(team_id, {}).pop(sender_id, None)
        u = User.query.get(sender_id)

        # -----------------------------------------
        # SEND PUSH NOTIFICATIONS TO OTHER MEMBERS
        # -----------------------------------------
        try:
            team_members = TeamMember.query.filter(
                TeamMember.team_id == team_id,
                TeamMember.user_id != sender_id
            ).all()

            viewing = viewing_user_ids(team_id)
            all_recipient_ids = [m.user_id for m in team_members]
            recipient_ids = [i for i in all_recipient_ids if i not in viewing]
            skipped = [i for i in all_recipient_ids if i in viewing]

            sender_name = u.name if u else "A team member"
            team = Team.query.get(team_id)
            team_label = team.name if team else 'Team'
            is_dm = bool(team and team.is_direct)

                        # 🚨 ADD THIS: Find the specific name to show in the header for DMs
            if is_dm:
                # Find the other member in this DM
                other_member = TeamMember.query.filter(
                    TeamMember.team_id == team_id, 
                    TeamMember.user_id != sender_id
                ).first()
                
                if other_member:
                    other_user = User.query.get(other_member.user_id)
                    # For the receiver, the title should be the SENDER's name
                    # (Wait, if I receive a message, I want to see YOUR name).
                    # But your payload sends "name": sender_name. That IS the sender's name.
                    pass

            # DMs have no mentions; everyone gets a normal push
            mentioned = set() if is_dm else set(mention_ids)
            mention_recipients = [i for i in recipient_ids if i in mentioned]
            normal_recipients = [i for i in recipient_ids if i not in mentioned]

            def tokens_for(ids):
                if not ids:
                    return []
                return [t.token for t in
                        PushToken.query.filter(PushToken.user_id.in_(ids)).all()]

            normal_tokens = tokens_for(normal_recipients)
            mention_tokens = tokens_for(mention_recipients)

            preview_src = body
            if attachment:
                label = _attachment_label(attachment["is_image"], attachment["name"])
                preview_src = f"{label}: {body}" if body else label
            preview = build_push_preview(preview_src, limit=120)
            reply_mark = "↩️ " if reply_to_id else ""

            # 🚨 REPLACE YOUR OLD PAYLOAD WITH THIS ONE 🚨
            payload = {
                "screen": "team-chat", 
                "team_id": team_id,
                "message_id": msg.id, 
                "dm": is_dm,
                # If it's a DM, the receiver wants to see the SENDER's name.
                # If it's a group, they want to see the TEAM's name.
                "name": sender_name if is_dm else team_label 
            }
            # 🚨 END OF REPLACEMENT 🚨

            if normal_tokens:
                send_expo_push(
                    normal_tokens,
                    title=sender_name if is_dm else team_label,
                    body=(f"{reply_mark}{preview}" if is_dm
                          else f"{sender_name}: {reply_mark}{preview}"),
                    data_payload=payload,
                )
            if mention_tokens:
                send_expo_push(
                    mention_tokens,
                    title=f"🔔 {team_label}",
                    body=f"{sender_name} mentioned you: {preview}",
                    data_payload=payload,
                )

            print(f"[push] team={team_id} notify={recipient_ids} skipped_viewing={skipped} "
                  f"normal={len(normal_tokens)} mention={len(mention_tokens)}")
        except Exception as push_error:
            print(f"❌ Team chat push notification failed: {push_error}")

        return jsonify({
            "status": "success",
            "message": _serialize_messages([msg], sender_id, team_id)[0],
        }), 201
    
    except Exception as e:
        db.session.rollback()
        if attachment:
            _remove_chat_file(attachment["file"])
        print(f"❌ Post team message failed: {e}")
        return jsonify({"status": "error", "message": "Send failed"}), 500

@app.route('/api/teams/<int:team_id>/messages/<int:message_id>', methods=['PUT'])
def edit_team_message(team_id, message_id):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401
    uid = session['user_id']

    if not TeamMember.query.filter_by(user_id=uid, team_id=team_id).first():
        return jsonify({"error": "You are not in this team"}), 403

    msg = TeamMessage.query.filter_by(id=message_id, team_id=team_id).first()
    if not msg:
        return jsonify({"error": "Message not found"}), 404
    if msg.user_id != uid:
        return jsonify({"error": "You can only edit your own messages"}), 403
    if msg.deleted_at:
        return jsonify({"error": "This message was deleted"}), 400

    data = request.get_json(silent=True) or {}
    body = (data.get('body') or '').strip()
    if not body and not msg.attachment_file:
        return jsonify({"error": "Message cannot be empty"}), 400
    if len(body) > 1000:
        return jsonify({"error": "Message too long (max 1000 chars)"}), 400

    try:
        if body != (msg.body or ''):
            msg.body = body
            if isinstance(data.get('mentions'), list):
                ids = _clean_mentions(team_id, data['mentions'], uid)
                msg.mentions = json.dumps(ids) if ids else None
            msg.edited_at = datetime.utcnow()
            db.session.commit()
        return jsonify({"status": "success", "message": _serialize_messages([msg], uid, team_id)[0]}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Edit message failed: {e}")
        return jsonify({"error": "Edit failed"}), 500

@app.route('/api/teams/<int:team_id>/messages/<int:message_id>', methods=['DELETE'])
def delete_team_message(team_id, message_id):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401
    uid = session['user_id']

    if not TeamMember.query.filter_by(user_id=uid, team_id=team_id).first():
        return jsonify({"error": "You are not in this team"}), 403

    msg = TeamMessage.query.filter_by(id=message_id, team_id=team_id).first()
    if not msg:
        return jsonify({"error": "Message not found"}), 404
    if msg.user_id != uid:
        return jsonify({"error": "You can only delete your own messages"}), 403

    try:
        if not msg.deleted_at:
            old_file = msg.attachment_file
            msg.deleted_at = datetime.utcnow()
            msg.body = ""
            msg.mentions = None
            msg.attachment_file = None
            msg.attachment_name = None
            msg.attachment_mime = None
            msg.attachment_size = None
            db.session.commit()
            _remove_chat_file(old_file)
        return jsonify({"status": "success", "message": _serialize_messages([msg])[0]}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Delete message failed: {e}")
        return jsonify({"error": "Delete failed"}), 500

from flask import jsonify

@app.route('/api/chat-files/<filename>')
def get_chat_file(filename):
    if not STORED_NAME_RE.match(filename):
        abort(404)

    ext = filename.rsplit('.', 1)[-1].lower()
    params = {
        'Bucket': B2_BUCKET,
        'Key': B2_PREFIX + filename,
        'ResponseContentType': mimetypes.guess_type(filename)[0] or 'application/octet-stream',
        'ResponseContentDisposition': 'inline',
    }
    if request.args.get('dl') == '1':
        dl_name = secure_filename(request.args.get('name', '')) or filename
        params['ResponseContentDisposition'] = f'attachment; filename="{dl_name}"'
    try:
        url = s3.generate_presigned_url('get_object', Params=params, ExpiresIn=SIGNED_URL_TTL)
    except Exception as e:
        print(f"❌ presign failed: {e}")
        abort(404)

    # If the client requests JSON (we will update the frontend to do this)
    if request.args.get('json') == '1':
        return jsonify({"url": url}), 200

    return redirect(url, code=302)

@app.route('/join-team')
def join_team_redirect():
    code = request.args.get('code', '').strip().upper()
    safe_code = quote(code, safe='')
    # Modify to teams (corresponding to app/teams/index.tsx)
    return redirect(f"taskcaremobile://teams?prefill={safe_code}")

@app.route('/api/teams/rename', methods=['POST'])
def rename_team():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    new_name = (data.get('name') or '').strip()
    team_id = data.get('team_id')                       # ✅ NEW

    if not team_id:
        return jsonify({"error": "team_id is required"}), 400
    if not new_name:
        return jsonify({"error": "Team name is required"}), 400
    if len(new_name) < 2:
        return jsonify({"error": "Team name must be at least 2 characters"}), 400
    if len(new_name) > 150:
        return jsonify({"error": "Team name must be 150 characters or fewer"}), 400

    membership = TeamMember.query.filter_by(
        user_id=session['user_id'], team_id=team_id
    ).first()                                           # ✅ SPECIFIC team
    if not membership:
        return jsonify({"error": "You are not in this team"}), 404
    if membership.role != 'admin':
        return jsonify({"error": "Only team admins can rename the team"}), 403

    team = Team.query.get(team_id)
    if not team:
        return jsonify({"error": "Team not found"}), 404

    try:
        team.name = new_name
        db.session.commit()
        return jsonify({
            "status": "success",
            "message": "Team renamed successfully",
            "team": {"id": team.id, "name": team.name},
        }), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Rename team failed: {e}")
        return jsonify({"error": "Rename failed"}), 500


def _build_user_history_payload(target_user: User):
    """Shared history payload for both admin & team-admin views."""
    now = now_ist_naive()
    ONLINE_WINDOW = timedelta(minutes=15)

    # ✅ LOGIC FIX: Check is_signed_in FIRST
    if target_user.is_signed_in is False:
        if target_user.last_status_change:
            status_state = "signed_out"
            status_label = f"Signed out · {_humanize(now - target_user.last_status_change)} ago"
        else:
            status_state = "offline"
            status_label = "Offline"
    elif not target_user.last_seen:
        status_state = "never"
        status_label = "Not active yet"
    else:
        delta = now - target_user.last_seen
        if delta <= ONLINE_WINDOW:
            status_state = "online"
            status_label = "Active now"
        else:
            status_state = "offline"
            status_label = f"Last seen {_humanize(delta)} ago"

    today = datetime.now(IST).date()
    existing_logs = StepLog.query.filter_by(user_id=target_user.id).all()
    logs_dict = {l.date: l for l in existing_logs}
    all_dates = sorted(logs_dict.keys(), reverse=True)

    history_data = []
    total_walking = 0
    total_treadmill = 0

    for target_date in all_dates:
        row = logs_dict[target_date]
        w = row.walking_steps or 0
        t = row.treadmill_steps or 0
        total_walking += w
        total_treadmill += t
        history_data.append({
            "date": target_date.strftime('%d %b'),
            "date_iso": target_date.isoformat(),
            "date_full": target_date.strftime('%d %b %Y'),
            "year": target_date.year,
            "steps": w + t,
            "walking_steps": w,
            "treadmill_steps": t,
            "target_steps": (
                target_user.target_steps
                if target_date == today
                else (row.target_steps or 5000)
            ),
        })

    combined = total_walking + total_treadmill

    summary = {
        "walking_steps":   format_metric(total_walking),
        "treadmill_steps": format_metric(total_treadmill),
        "walking_km":      format_metric(round(total_walking   * 0.000762, 2)),
        "walking_cal":     format_metric(round(total_walking   * 0.04)),
        "treadmill_km":    format_metric(round(total_treadmill * 0.000762, 2)),
        "treadmill_cal":   format_metric(round(total_treadmill * 0.0575)),
        "combined_steps":  format_metric(combined),
        "combined_km":     format_metric(round(combined * 0.000762, 2)),
        "combined_cal":    format_metric(
            round(total_walking * 0.04) + round(total_treadmill * 0.0575)
        ),
        "days_tracked":    len(all_dates),
    }

    return jsonify({
        "status": "success",
        "server_now": now.isoformat() + "+05:30",
        "user": {
            "id": target_user.id,
            "name": target_user.name,
            "email": target_user.email,
            "last_seen": target_user.last_seen.isoformat() if target_user.last_seen else None,
            "last_status_change": target_user.last_status_change.isoformat() if target_user.last_status_change else None,
            "is_signed_in": bool(target_user.is_signed_in),
            "target_steps": target_user.target_steps or 5000,
            "status_state": status_state,
            "status_label": status_label,
            "avatar_url": _avatar_url(target_user),      # <--- ADD THIS
            "avatar_key": target_user.avatar_file,
        },
        "history": history_data,
        "summary": summary,
    }), 200

@app.route('/api/admin/users/<int:user_id>/history', methods=['GET'])
def admin_user_history(user_id):
    if 'user_id' not in session:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401
    current = User.query.get(session['user_id'])
    if not _is_admin(current):
        return jsonify({"status": "error", "message": "Forbidden"}), 403
    target = User.query.get(user_id)
    if not target:
        return jsonify({"status": "error", "message": "User not found"}), 404
    return _build_user_history_payload(target)


@app.route('/api/teams/member/<int:member_id>/history', methods=['GET'])
def team_member_history(member_id):
    if 'user_id' not in session:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    # ✅ Get the team_id passed from the frontend
    team_id = request.args.get('team_id', type=int)
    if not team_id:
        return jsonify({"status": "error", "message": "team_id is required"}), 400

    # ✅ Find the CALLER's membership for THIS SPECIFIC team
    caller = TeamMember.query.filter_by(user_id=session['user_id'], team_id=team_id).first()
    if not caller:
        return jsonify({"status": "error", "message": "You are not in this team"}), 403

    is_self = (member_id == session['user_id'])
    is_admin = (caller.role == 'admin')

    # Admin can view anyone in the team; a member can only view themselves
    if not is_admin and not is_self:
        return jsonify({
            "status": "error",
            "message": "Detailed history is private. Ask the team admin."
        }), 403

    # Ensure the target user is actually in this team
    if not TeamMember.query.filter_by(team_id=team_id, user_id=member_id).first():
        return jsonify({"status": "error", "message": "User is not in your team"}), 404

    target = User.query.get(member_id)
    if not target:
        return jsonify({"status": "error", "message": "User not found"}), 404

    return _build_user_history_payload(target)

@app.route('/api/teams/create', methods=['POST'])
def create_team():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    # ✅ Enforce the 10-team limit
    if _group_team_count(session['user_id']) >= MAX_TEAMS_PER_USER:
        return jsonify({"error": "You can only be in a maximum of 10 teams. Please contact admin."}), 403

    data = request.get_json()
    name = data.get('name', '').strip()
    if not name:
        return jsonify({"error": "Team name is required"}), 400

    try:
        new_team = Team(name=name, created_by=session['user_id'])
        db.session.add(new_team)
        db.session.flush()

        admin_member = TeamMember(team_id=new_team.id, user_id=session['user_id'], role='admin')
        db.session.add(admin_member)

        db.session.commit()
        return jsonify({"status": "success", "message": "Team created!", "join_code": new_team.join_code}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500

@app.route('/api/teams/delete', methods=['DELETE'])
def delete_my_team():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    # ✅ Frontend must pass the team_id of the team being deleted
    team_id = request.args.get('team_id', type=int)
    if not team_id:
        return jsonify({"error": "team_id is required"}), 400

    membership = TeamMember.query.filter_by(user_id=session['user_id'], team_id=team_id).first()
    if not membership:
        return jsonify({"error": "You are not in this team"}), 404

    if membership.role != 'admin':
        return jsonify({"error": "Only team admins can delete the team"}), 403

    team = Team.query.get(team_id)
    if not team:
        return jsonify({"error": "Team not found"}), 404

    # delete_my_team
    try:
        team_name = team.name
        _purge_team(team)
        return jsonify({"status": "success", "message": f"Team '{team_name}' has been deleted"}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Delete team failed: {e}")
        return jsonify({"error": "Delete failed"}), 500

@app.route('/api/teams/members/<int:member_id>', methods=['DELETE'])
def remove_team_member(member_id):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    # ✅ Frontend must pass the team_id
    team_id = request.args.get('team_id', type=int)
    if not team_id:
        return jsonify({"error": "team_id is required"}), 400

    # Check requester's admin status IN THIS SPECIFIC TEAM
    current_member = TeamMember.query.filter_by(user_id=session['user_id'], team_id=team_id).first()
    if not current_member or current_member.role != 'admin':
        return jsonify({"error": "Only team admins can remove members"}), 403

    if member_id == session['user_id']:
        return jsonify({"error": "You cannot remove yourself."}), 400

    target_member = TeamMember.query.filter_by(team_id=team_id, user_id=member_id).first()
    if not target_member:
        return jsonify({"error": "Member not found in your team"}), 404

    try:
        db.session.delete(target_member) # ONLY deletes the membership
        db.session.commit()
        return jsonify({"status": "success", "message": "Member removed successfully"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500

@app.route('/api/teams/join', methods=['POST'])
def join_team():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json()
    code = data.get('code', '').strip().upper()

    if not code:
        return jsonify({"error": "Team code is required"}), 400

    team = Team.query.filter_by(join_code=code).first()
    if not team or team.is_direct:
        return jsonify({"error": "Invalid team code"}), 404

    # Check if already in THIS specific team
    existing = TeamMember.query.filter_by(user_id=session['user_id'], team_id=team.id).first()
    if existing:
        return jsonify({"error": "You are already in this team"}), 400

    # ✅ Enforce the 10-team limit (group teams only, DMs don't count)
    if _group_team_count(session['user_id']) >= MAX_TEAMS_PER_USER:
        return jsonify({"error": "You can only be in a maximum of 10 teams. Please contact admin."}), 403

    try:
        new_member = TeamMember(team_id=team.id, user_id=session['user_id'], role='member')
        db.session.add(new_member)
        db.session.commit()
        return jsonify({"status": "success", "message": f"Joined {team.name}!"}), 200
    except Exception as e:
        db.session.rollback()
        return jsonify({"error": str(e)}), 500

# ======================
# ADMIN CONFIG & Routes
# ======================
ADMIN_EMAILS = {
    "kumarajay69206@gmail.com",
    "kumar.ajaysah2003@gmail.com",
}

def _is_admin(user) -> bool:
    return bool(user and user.email and user.email.lower() in ADMIN_EMAILS)


@app.route('/api/superadmin/teams/<int:team_id>', methods=['GET'])
def superadmin_get_team(team_id):
    if 'user_id' not in session or not session.get('super_admin_access'):
        return jsonify({"error": "Super Admin Access Required"}), 403

    team = Team.query.get(team_id)
    if not team:
        return jsonify({"error": "Team not found"}), 404

    now = now_ist_naive()
    today = datetime.now(IST).date()

    ONLINE_WINDOW = timedelta(minutes=15)

    members_data = []

    # ----------------------------------
    # FETCH TODAY'S STEP LOGS IN ONE QUERY
    # ----------------------------------

    member_ids = [m.user_id for m in team.members]

    today_logs = StepLog.query.filter(
        StepLog.user_id.in_(member_ids),
        StepLog.date == today
    ).all()

    # Map today's steps by user ID
    steps_by_user = {}

    for log in today_logs:
        steps_by_user[log.user_id] = (
            steps_by_user.get(log.user_id, 0)
            + (log.walking_steps or 0)
            + (log.treadmill_steps or 0)
        )

    # ----------------------------------
    # BUILD TEAM MEMBERS
    # ----------------------------------

    for m in team.members:

        u = User.query.get(m.user_id)

        if not u:
            continue

        # Today's combined steps
        steps_today = steps_by_user.get(u.id, 0)

        # ----------------------------------
        # DERIVE USER STATUS
        # ----------------------------------

        if not u.last_seen:

            state, label = "never", "Not active yet"

        elif u.is_signed_in is False and u.last_status_change:

            cd = now - u.last_status_change

            if cd <= ONLINE_WINDOW:

                state = "signed_out"
                label = f"Signed out · {_humanize(cd)} ago"

            else:

                delta = now - u.last_seen

                state = (
                    "online"
                    if delta <= ONLINE_WINDOW
                    else "offline"
                )

                label = (
                    "Active now"
                    if state == "online"
                    else f"Last seen {_humanize(delta)} ago"
                )

        else:

            delta = now - u.last_seen

            state = (
                "online"
                if delta <= ONLINE_WINDOW
                else "offline"
            )

            label = (
                "Active now"
                if state == "online"
                else f"Last seen {_humanize(delta)} ago"
            )

        # ----------------------------------
        # MEMBER RESPONSE
        # ----------------------------------

        members_data.append({

            "user_id": u.id,
            "name": u.name,
            "email": u.email,

            "role": m.role,

            # NEW: Leaderboard steps
            "steps_today": steps_today,

            # Existing status information
            "state": state,
            "label": label,

            "is_signed_in": bool(u.is_signed_in),

            "last_seen": (
                u.last_seen.isoformat()
                if u.last_seen else None
            ),

            "last_status_change": (
                u.last_status_change.isoformat()
                if u.last_status_change else None
            ),

        })

    # ----------------------------------
    # FINAL RESPONSE
    # ----------------------------------

    return jsonify({

        "status": "success",

        "team": {

            "id": team.id,
            "name": team.name,
            "join_code": team.join_code,

            "members": members_data,

        },

    }), 200

@app.route('/api/superadmin/teams/<int:team_id>/transfer-admin', methods=['POST'])
def superadmin_transfer_admin(team_id):
    if 'user_id' not in session or not session.get('super_admin_access'):
        return jsonify({"error": "Super Admin Access Required"}), 403

    team = Team.query.get(team_id)
    if not team:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    new_admin_id = data.get('user_id')

    if not new_admin_id:
        return jsonify({"error": "user_id is required"}), 400

    # ✅ New admin must already be a member of this team
    new_admin_membership = TeamMember.query.filter_by(
        team_id=team_id, user_id=new_admin_id
    ).first()

    if not new_admin_membership:
        return jsonify({"error": "User is not a member of this team"}), 404

    # ✅ Don't noop
    if new_admin_membership.role == 'admin':
        return jsonify({"error": "User is already the team admin"}), 400

    try:
        # Demote all current admins → 'member'
        TeamMember.query.filter_by(team_id=team_id, role='admin').update(
            {"role": "member"}
        )

        # Promote chosen user → 'admin'
        new_admin_membership.role = 'admin'

        db.session.commit()
        return jsonify({
            "status": "success",
            "message": f"User #{new_admin_id} is now the team admin",
            "team_id": team_id,
            "new_admin_id": new_admin_id,
        }), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Transfer admin failed: {e}")
        return jsonify({"status": "error", "message": "Transfer failed"}), 500

@app.route('/api/superadmin/teams/<int:team_id>/members/<int:user_id>', methods=['DELETE'])
def superadmin_remove_team_member(team_id, user_id):
    if 'user_id' not in session or not session.get('super_admin_access'):
        return jsonify({"error": "Super Admin Access Required"}), 403

    team = Team.query.get(team_id)
    if not team:
        return jsonify({"error": "Team not found"}), 404

    membership = TeamMember.query.filter_by(team_id=team_id, user_id=user_id).first()
    if not membership:
        return jsonify({"error": "User is not a member of this team"}), 404

    if membership.role == 'admin':
        return jsonify({
            "error": "Cannot remove the team admin. Transfer admin role first or delete the team."
        }), 400

    try:
        # ✅ Only removes the team membership — user account stays intact
        db.session.delete(membership)
        db.session.commit()
        return jsonify({
            "status": "success",
            "message": f"User #{user_id} removed from team #{team_id}"
        }), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Superadmin remove team member failed: {e}")
        return jsonify({"status": "error", "message": "Remove failed"}), 500

@app.route('/api/superadmin/teams/<int:team_id>/members', methods=['POST'])
def superadmin_add_team_member(team_id):
    if 'user_id' not in session or not session.get('super_admin_access'):
        return jsonify({"error": "Super Admin Access Required"}), 403

    team = Team.query.get(team_id)
    if not team:
        return jsonify({"error": "Team not found"}), 404

    data = request.get_json(silent=True) or {}
    user_id = data.get('user_id')
    if not user_id:
        return jsonify({"error": "user_id is required"}), 400

    target = User.query.get(user_id)
    if not target:
        return jsonify({"error": "User not found"}), 404

    # Already a member?
    existing = TeamMember.query.filter_by(team_id=team_id, user_id=user_id).first()
    if existing:
        return jsonify({"error": "User is already a member of this team"}), 400

    try:
        db.session.add(TeamMember(team_id=team_id, user_id=user_id, role='member'))
        db.session.commit()
        return jsonify({
            "status": "success",
            "message": f"{target.name} added to {team.name}"
        }), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Add team member failed: {e}")
        return jsonify({"status": "error", "message": "Add failed"}), 500

@app.route('/api/teams/leave', methods=['POST'])
def leave_team():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    try:
        team_id = int(data.get('team_id'))
    except (TypeError, ValueError):
        return jsonify({"error": "team_id is required"}), 400

    membership = TeamMember.query.filter_by(user_id=uid, team_id=team_id).first()
    if not membership:
        return jsonify({"error": "You are not in this team"}), 404

    team = Team.query.get(team_id)
    if not team or team.is_direct:
        return jsonify({"error": "This chat can't be left"}), 400

    if membership.role == 'admin':
        return jsonify({
            "error": "Admins can't leave. Transfer the admin role or delete the team."
        }), 403

    try:
        db.session.delete(membership)
        TeamPresence.query.filter_by(team_id=team_id, user_id=uid).delete()
        db.session.commit()
        TEAM_TYPING_STATE.get(team_id, {}).pop(uid, None)
        return jsonify({"status": "success", "message": f"You left {team.name}"}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Leave team failed: {e}")
        return jsonify({"error": "Could not leave the team"}), 500

@app.route('/api/teams/transfer-admin', methods=['POST'])
def team_transfer_admin():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    team_id = data.get('team_id')
    new_admin_id = data.get('user_id')

    if not team_id or not new_admin_id:
        return jsonify({"error": "team_id and user_id are required"}), 400

    # ✅ Caller must be the admin of THIS team
    caller = TeamMember.query.filter_by(
        user_id=session['user_id'], team_id=team_id
    ).first()
    if not caller or caller.role != 'admin':
        return jsonify({"error": "Only the team admin can transfer admin role"}), 403

    if int(new_admin_id) == int(session['user_id']):
        return jsonify({"error": "You are already the team admin"}), 400

    target = TeamMember.query.filter_by(
        team_id=team_id, user_id=new_admin_id
    ).first()
    if not target:
        return jsonify({"error": "User is not a member of this team"}), 404

    try:
        # Demote current admin(s) → member
        TeamMember.query.filter_by(team_id=team_id, role='admin').update(
            {"role": "member"}
        )
        # Promote target → admin
        target.role = 'admin'
        db.session.commit()
        return jsonify({
            "status": "success",
            "message": f"User #{new_admin_id} is now the team admin",
            "team_id": team_id,
            "new_admin_id": new_admin_id,
        }), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Team transfer admin failed: {e}")
        return jsonify({"status": "error", "message": "Transfer failed"}), 500

@app.route('/api/admin/users', methods=['GET'])
def admin_list_users():
    if 'user_id' not in session:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    current = User.query.get(session['user_id'])
    if not _is_admin(current):
        return jsonify({"status": "error", "message": "Forbidden"}), 403

    now = now_ist_naive()
    ONLINE_WINDOW = timedelta(minutes=15)

    def _derive(u):
        # ✅ Check if they explicitly logged out first
        if u.is_signed_in is False:
            if u.last_status_change:
                change_delta = now - u.last_status_change
                return ("signed_out", f"Signed out · {_humanize(change_delta)} ago")
            return ("signed_out", "Offline")

        if not u.last_seen:
            return ("never", "Not active yet")

        delta = now - u.last_seen
        if delta <= ONLINE_WINDOW:
            return ("online", "Active now")
        return ("offline", f"Last seen {_humanize(delta)} ago")

    users = User.query.order_by(User.id.asc()).all()

    # Get today's date in IST
    today = datetime.now(IST).date()

    # Fetch today's step logs for all users in one query
    user_ids = [u.id for u in users]

    today_logs = StepLog.query.filter(
        StepLog.user_id.in_(user_ids),
        StepLog.date == today
    ).all() if user_ids else []

    # Aggregate walking + treadmill steps for each user
    steps_by_user = {}

    for log in today_logs:
        steps_by_user[log.user_id] = (
            steps_by_user.get(log.user_id, 0)
            + (log.walking_steps or 0)
            + (log.treadmill_steps or 0)
        )

    out = []
    for u in users:
        state, label = _derive(u)

        # Calculate age
        created_delta = now - (u.created_at or now)
        if created_delta.days > 0:
            created_label = f"{created_delta.days}d ago"
        elif created_delta.seconds > 3600:
            created_label = f"{created_delta.seconds // 3600}h ago"
        else:
            created_label = f"{created_delta.seconds // 60}m ago"

        out.append({
            "id": u.id,
            "name": u.name,
            "email": u.email,
            "target_steps": u.target_steps or 5000,
            "is_signed_in": u.is_signed_in,
            "last_status_change": u.last_status_change.isoformat() if u.last_status_change else None,
            "last_seen": u.last_seen.isoformat() if u.last_seen else None,
            "state": state,
            "label": label,
            "created_at_label": created_label,
            "steps_today": steps_by_user.get(u.id, 0),
            "is_admin": _is_admin(u)
        })

    return jsonify({"status": "success",
                    "server_now": now.isoformat() + "+05:30",
                    "users": out}), 200

@app.route('/api/admin/users/<int:user_id>/reset-password', methods=['POST'])
def admin_reset_user_password(user_id):

    # Verify logged-in admin
    if 'user_id' not in session:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    current = User.query.get(session['user_id'])

    if not _is_admin(current):
        return jsonify({"status": "error", "message": "Access denied"}), 403

    data = request.get_json(silent=True) or {}
    new_password = data.get('password', '').strip()

    if len(new_password) < 6:
        return jsonify({
            "status": "error",
            "message": "Password must contain at least 6 characters."
        }), 400

    target_user = User.query.get(user_id)

    if not target_user:
        return jsonify({"status": "error", "message": "User not found"}), 404

    try:
        target_user.password = generate_password_hash(new_password)

        db.session.commit()

        return jsonify({
            "status": "success",
            "message": "User password reset successfully."
        }), 200

    except Exception as e:
        db.session.rollback()
        print(f"Admin password reset error: {e}")

        return jsonify({
            "status": "error",
            "message": "Unable to reset password."
        }), 500

@app.route('/api/admin/users/<int:user_id>', methods=['DELETE'])
def admin_delete_user(user_id):
    if 'user_id' not in session:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    current = User.query.get(session['user_id'])
    if not _is_admin(current):
        return jsonify({"status": "error", "message": "Forbidden"}), 403

    target = User.query.get(user_id)
    if not target:
        return jsonify({"status": "error", "message": "User not found"}), 404

    # Guard: don't let an admin delete themselves
    if target.id == current.id:
        return jsonify({"status": "error", "message": "You cannot delete your own account"}), 400

    # Guard: don't allow deleting another admin
    if _is_admin(target):
        return jsonify({"status": "error", "message": "Cannot delete another admin"}), 400

    # Block if they own a group team (transfer admin or delete the team first)
    owned = Team.query.filter_by(created_by=target.id, is_direct=False).first()
    if owned:
        return jsonify({"status": "error",
                        "message": f"User created team '{owned.name}'. Transfer or delete it first."}), 400

    try:
        # Delete their DMs entirely
        dm_teams = (Team.query
                    .join(TeamMember, TeamMember.team_id == Team.id)
                    .filter(TeamMember.user_id == target.id, Team.is_direct == True)
                    .all())
        for t in dm_teams:
            _purge_team(t)

        TeamPresence.query.filter_by(user_id=target.id).delete()
        TeamMessage.query.filter_by(user_id=target.id).delete()
        TeamMember.query.filter_by(user_id=target.id).delete()
        PushToken.query.filter_by(user_id=target.id).delete()
        StepLog.query.filter_by(user_id=target.id).delete()
        StepSyncEvent.query.filter_by(user_id=target.id).delete()
        Todo.query.filter_by(user_id=target.id).delete()
        ReelDaily.query.filter_by(user_id=target.id).delete()
        for (fn,) in db.session.query(Story.file).filter_by(user_id=target.id).all():
            _remove_story_file(fn)
        Story.query.filter_by(user_id=target.id).delete()
        _remove_avatar_file(target.avatar_file)
        db.session.delete(target)
        db.session.commit()
        return jsonify({"status": "success", "message": f"User #{user_id} deleted"}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Delete user failed: {e}")
        return jsonify({"status": "error", "message": "Delete failed"}), 500
 
# ======================
# API ENDPOINTS
# ======================

# This route returns the current day's step data and allows the front-end to specify which step mode (walking or treadmill) to display.
@app.route('/api/steps/data', methods=['GET'])
def get_steps_data():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    user = User.query.get(session['user_id'])
    today = datetime.now(IST).date()
    log = StepLog.query.filter_by(user_id=user.id, date=today).first()

    # Extract values safely or default to 0
    w_steps = log.walking_steps if log else 0
    t_steps = log.treadmill_steps if log else 0

    # Read what active view mode the user is toggled into from front-end query param
    mode = request.args.get('mode', 'walking')

    if mode == 'treadmill':
        display_steps = t_steps
        distance_km = t_steps * 0.000762
    else:
        display_steps = w_steps
        distance_km = w_steps * 0.000762

    return jsonify({
        "status": "success",
        "target_steps": user.target_steps,
        "current_steps": display_steps,     # Isolated steps for current view mode
        "distance_km": round(distance_km, 2),
        "walking_steps": w_steps,
        "treadmill_steps": t_steps
    }), 200

@app.route('/api/steps/native-token', methods=['GET'])
def get_native_sync_token():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401
    token = sync_token_serializer.dumps({"user_id": session['user_id']})
    return jsonify({"status": "success", "token": token}), 200

@app.route('/api/steps/sync/native', methods=['POST'])
def sync_steps_native():
    """
    Called by react-native-step-tracker-pro's WorkManager job.
    Auth: Authorization: Bearer <sync_token> header.
    Payload: {source, sentAt, records: [{date, steps, distance, calories}]}
    Idempotent: Idempotency-Key header from the plugin.
    """
    # 1. Authenticate via Authorization header
    auth = request.headers.get('Authorization', '')

    print(f"🚨 NATIVE SYNC: auth_header='{auth[:30]}...' len={len(auth)}")

    # ✅ ADD THIS LINE
    print(f"🚨 RAW BODY: {request.get_data(as_text=True)}")

    if not auth.startswith('Bearer '):
        return jsonify({"error": "Missing or invalid Authorization header"}), 401

    token = auth[7:].strip()
    try:
        payload = sync_token_serializer.loads(token, max_age=180 * 24 * 60 * 60)
        user_id = int(payload['user_id'])
    except (BadSignature, KeyError, TypeError, ValueError):
        return jsonify({"error": "Invalid or expired token"}), 401

    user = User.query.get(user_id)
    if not user:
        return jsonify({"error": "Unauthorized"}), 401

    # 2. Parse the plugin's payload
    body = request.get_json(silent=True) or {}
    records = body.get('records', [])
    if not isinstance(records, list):
        return jsonify({"error": "Invalid payload"}), 400

    idempotency_key = request.headers.get('Idempotency-Key', '')

    # 3. Process each day (cumulative totals — replace, not add)
    applied = 0
    for rec in records:
        try:
            date_str = rec.get('date')
            native_total = int(rec.get('steps', 0))

            if not date_str:
                continue

            try:
                rec_date = datetime.strptime(date_str, '%Y-%m-%d').date()
            except ValueError:
                continue

            if native_total <= 0:
                continue

            log = StepLog.query.filter_by(user_id=user_id, date=rec_date).first()

            # The plugin sends CUMULATIVE daily totals, not deltas.
            # So we SET (not add) the value, and attribute it all to walking
            # (the plugin doesn't split walking/treadmill).
            if log:
                # Only update if native is HIGHER than what we have —
                # this handles the case where JS path already recorded some steps
                existing_total = (log.walking_steps or 0) + (log.treadmill_steps or 0)
                if native_total > existing_total:
                    # Add the delta to walking
                    log.walking_steps = (log.walking_steps or 0) + (native_total - existing_total)
                    log.target_steps = user.target_steps
                    applied += native_total - existing_total
            else:
                log = StepLog(
                    user_id=user_id,
                    walking_steps=native_total,
                    treadmill_steps=0,
                    date=rec_date,
                    target_steps=user.target_steps,
                )
                db.session.add(log)
                applied += native_total

        except Exception as e:
            print(f"native sync record error: {e}")
            continue

    db.session.commit()
    return jsonify({"status": "success", "applied_steps": applied}), 200

# NEW: This route allows the mobile app to sync step data for the current day, with separate handling for walking and treadmill steps. It checks if the user is authenticated, retrieves the step delta and mode from the request, and updates or creates a StepLog entry for today. It also includes a cleanup mechanism to delete logs older than 15 days.
@app.route('/api/steps/sync', methods=['POST'])
def sync_steps():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    step_delta = data.get('delta', data.get('steps', 0))
    mode = data.get('mode', 'walking')
    event_id = data.get('event_id')

    if not event_id or not isinstance(event_id, str) or not event_id.strip():
        return jsonify({"error": "event_id is required"}), 400
    if not isinstance(step_delta, int) or isinstance(step_delta, bool) or step_delta <= 0:
        return jsonify({"error": "delta must be a positive integer"}), 400
    if mode not in ('walking', 'treadmill'):
        return jsonify({"error": "mode must be walking or treadmill"}), 400

    user_id = session['user_id']
    user = User.query.get(user_id)
    if user is None:
        return jsonify({"error": "Unauthorized"}), 401

    # Retries must be safe: the client keeps an event until it receives a
    # successful response, so a timed-out request can arrive more than once.
    existing_event = StepSyncEvent.query.filter_by(
        event_id=event_id,
        user_id=user_id
    ).first() if event_id else None
    if existing_event:
        log = StepLog.query.filter_by(
            user_id=user_id,
            date=datetime.now(IST).date()
        ).first()
        return jsonify({
            "status": "success",
            "duplicate": True,
            "walking_steps": log.walking_steps if log else 0,
            "treadmill_steps": log.treadmill_steps if log else 0
        }), 200
    now_ist = datetime.now(IST)
    today = now_ist.date()

    # Ghost jump midnight layout wrapper check
    if now_ist.hour == 0 and now_ist.minute < 15:
        today_log = StepLog.query.filter_by(user_id=user_id, date=today).first()
        if not today_log or (today_log.walking_steps == 0 and today_log.treadmill_steps == 0):
            today = today - timedelta(days=1)

    log = StepLog.query.filter_by(user_id=user_id, date=today).first()

    if log:
        if mode == 'treadmill':
            log.treadmill_steps = (log.treadmill_steps or 0) + step_delta
        else:
            log.walking_steps = (log.walking_steps or 0) + step_delta
        log.target_steps = user.target_steps
    else:
        # Create fresh row configuration
        w_init = step_delta if mode == 'walking' else 0
        t_init = step_delta if mode == 'treadmill' else 0
        log = StepLog(
            user_id=user_id,
            walking_steps=w_init,
            treadmill_steps=t_init,
            date=today,
            target_steps=user.target_steps
        )
        db.session.add(log)

    if event_id:
        db.session.add(StepSyncEvent(event_id=event_id, user_id=user_id))

    db.session.commit()
    return jsonify({
        "status": "success",
        "walking_steps": log.walking_steps,
        "treadmill_steps": log.treadmill_steps
    }), 200

# 📊 FIXED: Dynamically calculates and returns Lifetime sequential days with fully separated mode tracking data

@app.route('/api/steps/performance', methods=['GET'])
def get_performance():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    user = User.query.get(session['user_id'])
    today = datetime.now(IST).date()
    logs_dict = {l.date: l for l in StepLog.query.filter_by(user_id=user.id).all()}
    reel_by_date = {r.date: (r.seconds or 0)
                    for r in ReelDaily.query.filter_by(user_id=user.id).all()}
    total_reel = sum(reel_by_date.values())

    all_dates = sorted(set(logs_dict) | set(reel_by_date), reverse=True)

    history_data = []
    total_walking = 0
    total_treadmill = 0

    for target_date in all_dates:
        db_row = logs_dict.get(target_date)
        w_steps = (db_row.walking_steps or 0) if db_row else 0
        t_steps = (db_row.treadmill_steps or 0) if db_row else 0
        total_walking += w_steps
        total_treadmill += t_steps

        if target_date == today:
            current_target = user.target_steps or 5000
        else:
            current_target = (db_row.target_steps if db_row else None) or user.target_steps or 5000

        reel_secs = reel_by_date.get(target_date, 0)
        history_data.append({
            "date": target_date.strftime('%d %b'),
            "date_iso": target_date.isoformat(),
            "date_full": target_date.strftime('%d %b %Y'),
            "year": target_date.year,
            "steps": w_steps + t_steps,
            "walking_steps": w_steps,
            "treadmill_steps": t_steps,
            "target_steps": current_target,
            # get_performance, per-day row
            "reel_seconds": reel_secs,
            "reel_hours": round(reel_secs / 3600, 2),
            "reel_time": format_reel_duration(reel_secs),
        })

    combined = total_walking + total_treadmill
    summary = {
        "walking_steps":   format_metric(total_walking),
        "treadmill_steps": format_metric(total_treadmill),
        "walking_km":      format_metric(round(total_walking   * 0.000762, 2)),
        "walking_cal":     format_metric(round(total_walking   * 0.04)),
        "treadmill_km":    format_metric(round(total_treadmill * 0.000762, 2)),
        "treadmill_cal":   format_metric(round(total_treadmill * 0.0575)),
        "combined_steps":  format_metric(combined),
        "combined_km":     format_metric(round(combined * 0.000762, 2)),
        "combined_cal":    format_metric(round(total_walking * 0.04) + round(total_treadmill * 0.0575)),
        "days_tracked":    len(logs_dict),          # step days only, unchanged meaning
        "reel_seconds":    total_reel,
        "reel_hours":      round(total_reel / 3600, 2),
        "reel_time":       format_reel_duration(total_reel),
    }

    return jsonify({"status": "success", "history": history_data, "summary": summary}), 200

# Update target steps by user (This allows users to set their own goals from the mobile app)
@app.route('/api/steps/update-target', methods=['POST'])
def update_target():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json()
    new_target = data.get('target', 5000)

    user = User.query.get(session['user_id'])
    user.target_steps = new_target
    db.session.commit()
    return jsonify({"status": "success", "message": "Target updated"}), 200

# ======================
# PUSH NOTIFICATION REGISTRATION
# ======================
@app.route('/api/push-token', methods=['POST'])
def register_push_token():
    if 'user_id' not in session:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    token = data.get('token', '').strip()
    platform = data.get('platform', 'android')

    if not token:
        return jsonify({"status": "error", "message": "Token is required"}), 400

    if len(token) > 200:
        return jsonify({"status": "error", "message": "Token too long"}), 400

    try:
        user_id = session['user_id']

        # Delete this user's old tokens AND any row that already holds this
        # token (e.g. another user previously logged in on this phone)
        PushToken.query.filter(
            (PushToken.user_id == user_id) | (PushToken.token == token)
        ).delete(synchronize_session=False)

        # Add the brand new token
        db.session.add(PushToken(
            user_id=user_id,
            token=token,
            platform=platform,
        ))

        db.session.commit()
        return jsonify({"status": "success", "message": "Token registered"}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ Push token registration failed: {e}")
        return jsonify({"status": "error", "message": "Registration failed"}), 500

# Open app using web route for email app
@app.route('/contact-support')
def contact_support():
    # Redirects to the support section of your app
    print("Attempting to open the Eamil application.")
    return redirect("taskcaremobile://support")

# Open app using web route for dashboard redirection
@app.route('/open-app')
def open_app():
    # ✅ Updated scheme path from 'login' to 'dashboard' to target the home file directly
    print("Attempting to open the FitWisely Dashboard application. If installed, you will be redirected shortly.")
    return redirect("taskcaremobile://dashboard")

# ======================
# AUTH API ENDPOINTS
# ======================

from flask import render_template  # Make sure this is at the top of your file

@app.route('/', methods=['GET'])
def default():
    # Renders the beautiful HTML page instead of raw JSON
    return render_template('index.html')

# ============================================
# ✅ EMAIL VALIDATION FUNCTION
# ============================================

import re
from email_validator import validate_email, EmailNotValidError

# List of disposable email domains
DISPOSABLE_DOMAINS = {
    'tempmail.com', '10minutemail.com', 'throwaway.com', 'guerrillamail.com',
    'mailinator.com', 'yopmail.com', 'getnada.com', 'temp-mail.org',
    'mailnator.com', 'trashmail.com', 'spambox.us', 'spamgourmet.com',
    'mailexpire.com', 'spambox.fr', 'spambox.info', 'spambox.me',
    'spambox.xyz', 'tempmail.net', 'tempinbox.com'
}

# Role-based emails to reject
ROLE_EMAILS = {
    'admin', 'support', 'info', 'contact', 'noreply', 'no-reply',
    'help', 'sales', 'marketing', 'webmaster', 'postmaster'
}

def validate_email_address(email, check_disposable=True, check_role=True):
    """
    Clean email validation checking syntax, account roles, disposable domains, and DNS/MX deliverability.

    Returns:
        tuple: (is_valid, message, normalized_email)
    """
    if not email:
        return False, "Email is required", None

    # Clean and lower case
    email = email.strip().lower()

    # 1. BASIC FORMAT VALIDATION
    email_pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    if not re.match(email_pattern, email):
        return False, "Invalid email format. Please enter a valid email address.", None

    # Extract local part and domain
    try:
        local_part, domain = email.split('@')
    except ValueError:
        return False, "Invalid email format", None

    # 2. LENGTH CHECKS
    if len(local_part) > 64:
        return False, "Email local part is too long (max 64 characters)", None

    if len(domain) > 255:
        return False, "Email domain is too long (max 255 characters)", None

    # 3. CHECK ROLE-BASED EMAILS
    if check_role and local_part in ROLE_EMAILS:
        return False, "Please use a personal email address instead of a role-based one (admin@, info@, etc.)", None

    # 4. CHECK DISPOSABLE EMAILS
    if check_disposable and domain in DISPOSABLE_DOMAINS:
        return False, "Disposable/temporary email addresses are not allowed. Please use a permanent email.", None

    # 5. COMPREHENSIVE EMAIL-VALIDATOR CHECK (Handles MX and deliverability checks internally)
    try:
        valid = validate_email(email, check_deliverability=True)
        return True, "Email is valid", valid.normalized

    except EmailNotValidError as e:
        error_msg = str(e)

        # User-friendly error messages
        if "domain does not exist" in error_msg.lower() or "no mx record" in error_msg.lower():
            return False, f"The domain '{domain}' does not exist or cannot receive emails. Please check for typos.", None
        elif "disposable email address" in error_msg.lower():
            return False, "Please use a permanent email address, not a temporary one.", None
        elif "mailbox does not exist" in error_msg.lower():
            return False, "This email address does not appear to be valid.", None
        else:
            return False, f"Invalid email: {error_msg}", None

    except Exception as e:
        return False, f"Email validation failed: {str(e)}", None

# ============================================
# UPDATED SIGNUP ROUTE WITH COMPLETE VALIDATION
# ============================================

@app.route('/api/signup', methods=['POST'])
def signup():
    data = request.get_json() or {}
    name = data.get('name', '').strip()
    email = data.get('email', '').strip().lower()
    confirm_email = data.get('cemail', '').strip().lower()
    password = data.get('password')

    # 1. Basic field checks
    if not name:
        return jsonify({"status": "error", "message": "Full name is required"}), 400
    if len(name) < 2:
        return jsonify({"status": "error", "message": "Name must be at least 2 characters long"}), 400
    if not email:
        return jsonify({"status": "error", "message": "Email is required"}), 400
    if not confirm_email:
        return jsonify({"status": "error", "message": "Please confirm your email"}), 400
    if email != confirm_email:
        return jsonify({"status": "error", "message": "Emails do not match"}), 400
    if not password:
        return jsonify({"status": "error", "message": "Password is required"}), 400
    if len(password) < 6:
        return jsonify({"status": "error", "message": "Password must be at least 6 characters long"}), 400

    common_passwords = {'password', '12345678', 'qwerty123', 'admin123', 'password123'}
    if password in common_passwords:
        return jsonify({"status": "error", "message": "Password is too common. Please choose a stronger password"}), 400

    # 2. Email validation
    is_valid, error_msg, normalized_email = validate_email_address(email)
    if not is_valid:
        return jsonify({
            "status": "error",
            "message": error_msg,
            "code": "INVALID_EMAIL"
        }), 400
    email = normalized_email

    # 3. Check if user exists
    if User.query.filter_by(email=email).first():
        return jsonify({
            "status": "error",
            "message": "This email is already registered. Please login or use a different email.",
            "code": "EMAIL_EXISTS"
        }), 400

    # 4. Create user
    try:
        new_user = User(
            name=name,
            email=email,
            password=generate_password_hash(password)
        )
        db.session.add(new_user)
        db.session.commit()

        # ── Fire-and-forget registration emails (non-blocking) ──
        total_users = User.query.count()
        threading.Thread(
            target=send_registration_emails,
            args=(new_user.name, new_user.email, new_user.id, total_users),
            daemon=True,
        ).start()

        return jsonify({
            "status": "success",
            "message": "Account created successfully! Please login.",
            "user": {
                "id": new_user.id,
                "name": new_user.name,
                "email": new_user.email
            }
        }), 201

    except Exception as e:
        db.session.rollback()
        print(f"❌ Database error during signup: {str(e)}")
        return jsonify({
            "status": "error",
            "message": "An error occurred during registration. Please try again.",
            "code": "DATABASE_ERROR"
        }), 500

# ======================
# 📧 REGISTRATION EMAIL HELPERS
# ======================

def build_welcome_email_html(user_name: str, user_email: str) -> str:
    """Professional welcome email HTML for new users."""
    app_url = "https://TaskCare360.pythonanywhere.com/open-app"

    return f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
                max-width: 600px; margin: 0 auto; padding: 24px; color: #1a1a2e;">

        <!-- Header -->
        <div style="background: linear-gradient(135deg, #4ecca3 0%, #2d9970 100%);
                    padding: 32px 24px; border-radius: 20px 20px 0 0; text-align: center;">
            <div style="font-size: 48px; line-height: 1; margin-bottom: 8px;">🎯</div>
            <h1 style="color: #ffffff; font-size: 26px; font-weight: 800;
                       margin: 0; letter-spacing: 0.5px;">
                Welcome to FitWisely!
            </h1>
            <p style="color: #e8fff5; font-size: 14px; margin: 8px 0 0 0; font-weight: 500;">
                Your health & productivity journey starts now 🚀
            </p>
        </div>

        <!-- Body -->
        <div style="background-color: #ffffff; padding: 32px 24px;
                    border: 1px solid #e2e8f0; border-top: none;">

            <h2 style="color: #0f172a; font-size: 20px; font-weight: 800;
                       margin: 0 0 8px 0;">
                Hi {user_name} 👋
            </h2>
            <p style="color: #475569; font-size: 15px; line-height: 1.6;
                      margin: 0 0 24px 0;">
                Thanks for joining <strong>FitWisely</strong>! You've just unlocked a smarter way
                to track your fitness, stay productive, and hit your daily goals.
            </p>

            <!-- Feature list -->
            <div style="background-color: #f8fafc; border-radius: 16px;
                        padding: 20px; margin-bottom: 24px;
                        border: 1px solid #e2e8f0;">
                <h3 style="color: #0f172a; font-size: 15px; font-weight: 800;
                           margin: 0 0 14px 0; letter-spacing: 0.3px;">
                    ✨ Here's what you can do:
                </h3>

                <table style="width: 100%; border-collapse: collapse;" cellpadding="0" cellspacing="0">
                    <tr>
                        <td style="width: 40px; vertical-align: top; padding: 8px 0;">
                            <span style="font-size: 22px;">👟</span>
                        </td>
                        <td style="padding: 8px 0;">
                            <strong style="color: #0f172a; font-size: 14px;">Track Every Step</strong>
                            <div style="color: #64748b; font-size: 13px; margin-top: 2px;">
                                Auto-count walking & treadmill activity in real time.
                            </div>
                        </td>
                    </tr>
                    <tr>
                        <td style="width: 40px; vertical-align: top; padding: 8px 0;">
                            <span style="font-size: 22px;">📝</span>
                        </td>
                        <td style="padding: 8px 0;">
                            <strong style="color: #0f172a; font-size: 14px;">Manage Daily Tasks</strong>
                            <div style="color: #64748b; font-size: 13px; margin-top: 2px;">
                                Organize, complete and celebrate your wins.
                            </div>
                        </td>
                    </tr>
                    <tr>
                        <td style="width: 40px; vertical-align: top; padding: 8px 0;">
                            <span style="font-size: 22px;">🎯</span>
                        </td>
                        <td style="padding: 8px 0;">
                            <strong style="color: #0f172a; font-size: 14px;">Hit Your Goals</strong>
                            <div style="color: #64748b; font-size: 13px; margin-top: 2px;">
                                Set step targets and get progress reminders.
                            </div>
                        </td>
                    </tr>
                    <tr>
                        <td style="width: 40px; vertical-align: top; padding: 8px 0;">
                            <span style="font-size: 22px;">📊</span>
                        </td>
                        <td style="padding: 8px 0;">
                            <strong style="color: #0f172a; font-size: 14px;">See Your Progress</strong>
                            <div style="color: #64748b; font-size: 13px; margin-top: 2px;">
                                Beautiful history views, distance, calories & more.
                            </div>
                        </td>
                    </tr>
                </table>
            </div>

            <!-- Getting started -->
            <div style="border-left: 4px solid #4ecca3; padding: 4px 0 4px 14px;
                        margin-bottom: 28px;">
                <p style="color: #0f172a; font-size: 14px; font-weight: 700;
                          margin: 0 0 4px 0;">
                    ⚡ Quick start
                </p>
                <p style="color: #475569; font-size: 13px; line-height: 1.6; margin: 0;">
                    1. Install the FitWisely mobile app<br/>
                    2. Log in with your email: <strong>{user_email}</strong><br/>
                    3. Grant step-tracking permissions<br/>
                    4. Hit your first daily goal! 🎉
                </p>
            </div>

            <!-- CTA Button -->
            <div style="text-align: center; margin: 32px 0 20px 0;">
                <a href="{app_url}"
                   style="background-color: #4ecca3; color: #0f172a;
                          padding: 16px 44px; text-decoration: none;
                          border-radius: 12px; font-size: 16px; font-weight: 800;
                          display: inline-block; letter-spacing: 0.4px;
                          box-shadow: 0 6px 20px rgba(78, 204, 163, 0.35);">
                    Open FitWisely →
                </a>
            </div>

            <p style="color: #94a3b8; font-size: 12px; text-align: center;
                      margin: 16px 0 0 0;">
                ⏱️ Takes less than 2 minutes to get started.
            </p>
        </div>

        <!-- Footer -->
        <div style="background-color: #0f172a; padding: 24px;
                    border-radius: 0 0 20px 20px; text-align: center;">
            <p style="color: #94a3b8; font-size: 13px; margin: 0 0 8px 0;">
                Need help? We're here for you.
            </p>
            <p style="color: #64748b; font-size: 11px; margin: 0;">
                Reply to this email or reach us at
                <a href="mailto:info.fitwisely@gmail.com"
                   style="color: #4ecca3; text-decoration: none;">info.fitwisely@gmail.com</a>
            </p>
            <hr style="border: none; border-top: 1px solid #1e293b;
                       margin: 16px 0;" />
            <p style="color: #64748b; font-size: 10px; margin: 0;
                      line-height: 1.5;">
                FitWisely — Your Health & Productivity Partner 🚀<br/>
                You're receiving this because you signed up for FitWisely.
            </p>
        </div>
    </div>
    """


def build_admin_notification_html(user_name: str, user_email: str,
                                   user_id: int, total_users: int) -> str:
    """Internal notification HTML for admin team."""
    now_ist = datetime.now(IST)
    signup_time = now_ist.strftime("%d %b %Y at %I:%M %p IST")

    login_url = "https://TaskCare360.pythonanywhere.com/open-app"

    return f"""
    <div style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
                max-width: 600px; margin: 0 auto; padding: 24px; color: #1a1a2e;">

        <!-- Header -->
        <div style="background-color: #1e293b; padding: 24px;
                    border-radius: 20px 20px 0 0; text-align: center;">
            <div style="font-size: 36px; margin-bottom: 6px;">🎉</div>
            <h1 style="color: #ffffff; font-size: 22px; font-weight: 800;
                       margin: 0; letter-spacing: 0.3px;">
                New User Registered!
            </h1>
            <p style="color: #94a3b8; font-size: 13px; margin: 6px 0 0 0;">
                FitWisely · Admin Notification
            </p>
        </div>

        <!-- Body -->
        <div style="background-color: #ffffff; padding: 28px 20px;
                    border: 1px solid #e2e8f0; border-top: none;">

            <p style="color: #475569; font-size: 14px; line-height: 1.6;
                      margin: 0 0 20px 0;">
                A new user just joined the platform. Here are the details:
            </p>

            <!-- User details card -->
            <div style="background-color: #f8fafc; border-radius: 16px;
                        padding: 16px; border: 1px solid #e2e8f0;
                        margin-bottom: 20px;">
                <table style="width: 100%; border-collapse: collapse;" cellpadding="0" cellspacing="0">
                    <tr>
                        <td style="padding: 8px 0; color: #64748b; font-size: 13px;
                                   font-weight: 600; width: 90px; white-space: nowrap;">👤 Name</td>
                        <td style="padding: 8px 0; color: #0f172a; font-size: 14px;
                                   font-weight: 700;">{user_name}</td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; color: #64748b; font-size: 13px;
                                   font-weight: 600; border-top: 1px solid #e2e8f0; white-space: nowrap;">📧 Email</td>
                        <td style="padding: 8px 0; color: #0f172a; font-size: 14px;
                                   font-weight: 700; border-top: 1px solid #e2e8f0; word-break: break-all;">{user_email}</td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; color: #64748b; font-size: 13px;
                                   font-weight: 600; border-top: 1px solid #e2e8f0; white-space: nowrap;">🆔 User ID</td>
                        <td style="padding: 8px 0; color: #0f172a; font-size: 14px;
                                   font-weight: 700; border-top: 1px solid #e2e8f0;">#{user_id}</td>
                    </tr>
                    <tr>
                        <td style="padding: 8px 0; color: #64748b; font-size: 13px;
                                   font-weight: 600; border-top: 1px solid #e2e8f0; white-space: nowrap;">🕐 Registered</td>
                        <td style="padding: 8px 0; color: #0f172a; font-size: 14px;
                                   font-weight: 700; border-top: 1px solid #e2e8f0; white-space: nowrap;">{signup_time}</td>
                    </tr>
                </table>
            </div>

            <!-- Stats -->
            <div style="display: inline-block; background-color: #ecfdf5;
                        color: #065f46; padding: 10px 18px; border-radius: 10px;
                        font-size: 13px; font-weight: 700; border: 1px solid #a7f3d0;">
                📈 Total registered users: <strong>{total_users}</strong>
            </div>

            <!-- CTA -->
            <div style="text-align: center; margin: 28px 0 12px 0;">
                <a href="{login_url}"
                   style="background-color: #4ecca3; color: #0f172a;
                          padding: 14px 32px; text-decoration: none;
                          border-radius: 10px; font-size: 14px; font-weight: 800;
                          display: inline-block; letter-spacing: 0.3px;">
                    View in Admin Panel →
                </a>
            </div>
        </div>

        <!-- Footer -->
        <div style="background-color: #f1f5f9; padding: 18px 24px;
                    border-radius: 0 0 20px 20px; text-align: center;">
            <p style="color: #64748b; font-size: 11px; margin: 0;">
                This is an automated notification from FitWisely.
            </p>
        </div>
    </div>
    """

def send_registration_emails(user_name: str, user_email: str,
                              user_id: int, total_users: int):
    """
    Send welcome email to new user + notification to all admins.
    This is fire-and-forget — failures are logged but not raised.
    """
    sender_email = (os.getenv('EMAIL_USER') or '').replace(' ', '')
    sender_password = (os.getenv('EMAIL_PASS') or '').replace(' ', '')

    if not sender_email or not sender_password:
        print("❌ [registration-email] SMTP credentials missing — skipping")
        return

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465,
                               context=ssl.create_default_context(),
                               timeout=20) as server:
            server.login(sender_email, sender_password)

            # ── 1. Welcome email to USER ──
            try:
                welcome_msg = MIMEMultipart("alternative")
                welcome_msg['From'] = f"FitWisely <{sender_email}>"
                welcome_msg['To'] = user_email
                welcome_msg['Subject'] = f"🎯 Welcome to FitWisely, {user_name}!"
                welcome_msg.attach(
                    MIMEText(build_welcome_email_html(user_name, user_email),
                             'html', 'utf-8')
                )
                server.send_message(welcome_msg)
                print(f"✅ [registration-email] Welcome email sent to {user_email}")
            except Exception as e:
                print(f"❌ [registration-email] Welcome email failed for {user_email}: {e}")

            # ── 2. Admin notification ──
            try:
                admin_html = build_admin_notification_html(
                    user_name, user_email, user_id, total_users
                )
                admin_msg = MIMEMultipart("alternative")
                admin_msg['From'] = f"FitWisely Alerts <{sender_email}>"
                admin_msg['To'] = ", ".join(ADMIN_EMAILS)
                admin_msg['Subject'] = f"🎉 New signup: {user_name} ({user_email})"
                admin_msg.attach(MIMEText(admin_html, 'html', 'utf-8'))
                server.send_message(admin_msg)
                print(f"✅ [registration-email] Admin notification sent to {len(ADMIN_EMAILS)} admins")
            except Exception as e:
                print(f"❌ [registration-email] Admin notification failed: {e}")

    except smtplib.SMTPAuthenticationError as e:
        print(f"❌ [registration-email] SMTP auth failed: {e}")
    except (OSError, ssl.SSLError) as e:
        print(f"❌ [registration-email] SMTP network error: {e}")
    except Exception as e:
        print(f"❌ [registration-email] Unexpected error: {e}")


def verify_recaptcha(token):
    if not token:
        return False

    secret_key = os.getenv("RECAPTCHA_V2_SECRET_KEY") # Get this from the v2 Admin Console

    if not secret_key:
        print("Missing reCAPTCHA v2 Secret Key")
        return False

    # Standard v2 verification endpoint
    url = "https://www.google.com/recaptcha/api/siteverify"

    try:
        response = requests.post(
            url,
            data={
                "secret": secret_key,
                "response": token
            },
            timeout=10
        )

        result = response.json()
        # v2 returns "success": true/false
        return result.get("success", False)

    except Exception as e:
        print(f"reCAPTCHA verification error: {e}")
        return False

@app.route('/api/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}

    # Verify CAPTCHA before checking credentials
    captcha_token = data.get("captcha_token")

    if not verify_recaptcha(captcha_token):
        return jsonify({
            "status": "error",
            "message": "CAPTCHA verification failed. Please try again."
        }), 403

    user = User.query.filter_by(
        email=data.get('email', '').lower()
    ).first()

    if user and check_password_hash(user.password, data.get('password')):
        session.clear()
        session.modified = True
        session['user_id'] = user.id
        session['username'] = user.name
        session.permanent = True

        user.is_signed_in = True
        user.last_status_change = now_ist_naive()
        user.last_seen = now_ist_naive()
        db.session.commit()

        return jsonify({
            "status": "success",
            "user": {"id": user.id, "name": user.name},
            "step_sync_token": sync_token_serializer.dumps({
                "user_id": user.id
            }),
        }), 200

    return jsonify({
        "status": "error",
        "message": "Invalid email or password"
    }), 401

# Dashboard route for testing session persistence
@app.route('/api/dashboard', methods=['GET'])
def get_dashboard_data():
    if 'user_id' not in session:
        return jsonify({"status": "error", "message": "Unauthorized"}), 401

    # Get the tasks for the logged-in user
    user_id = session['user_id']
    all_tasks = Todo.query.filter_by(user_id=user_id).order_by(Todo.SNo.desc()).all()

    all_tasks = Todo.query.filter_by(user_id=user_id, is_deleted=False).order_by(Todo.SNo.desc()).all()

    # Send JSON back to the Android App
    return jsonify({
        "status": "success",
        "username": session.get('username'),
        "tasks": [{"SNo": t.SNo,
        "title": t.title,
        "desc": t.desc,
        "is_completed": t.is_completed, # ✅ FIXED: Sent boolean mapping to mobile
        "date_created": t.date_created.isoformat(),
        "date_updated": t.date_updated.isoformat() if t.date_updated else None} for t in all_tasks]
    }), 200

# ======================
# PROFILE PICTURE
# ======================
AVATAR_PREFIX = 'avatars/'
AVATAR_EXTS = {'jpg', 'jpeg', 'png'}
AVATAR_MIMES = {'image/jpeg', 'image/jpg', 'image/png'}
MAX_AVATAR_BYTES = 5 * 1024 * 1024      # input limit; stored result is ~50 KB
AVATAR_SIZE = 512
AVATAR_NAME_RE = re.compile(r'^[a-f0-9]{32}\.jpg$')

def _read_image_bytes():
    """Accepts multipart 'file' OR JSON {"image_base64": "..."}."""
    f = request.files.get('file')
    if f is not None and f.filename:
        return f.read(MAX_AVATAR_BYTES + 1)
    j = request.get_json(silent=True) or {}
    b64 = j.get('image_base64') or ''
    if not isinstance(b64, str) or not b64:
        return b''
    if b64.startswith('data:') and ',' in b64:
        b64 = b64.split(',', 1)[1]
    try:
        return base64.b64decode(b64)
    except Exception:
        return b''

def _avatar_url(user):
    if not user or not user.avatar_file or not AVATAR_NAME_RE.match(user.avatar_file):
        return None
    try:
        return s3.generate_presigned_url(
            'get_object',
            Params={'Bucket': B2_BUCKET,
                    'Key': AVATAR_PREFIX + user.avatar_file,
                    'ResponseContentType': 'image/jpeg'},
            ExpiresIn=SIGNED_URL_TTL,
        )
    except Exception as e:
        print(f"❌ avatar presign failed: {e}")
        return None

def _avatar_payload(user):
    url = _avatar_url(user)
    return {"avatar_url": url, "avatar_key": user.avatar_file if url else None}

def _remove_avatar_file(name):
    if name and AVATAR_NAME_RE.match(name):
        try:
            s3.delete_object(Bucket=B2_BUCKET, Key=AVATAR_PREFIX + name)
        except Exception as e:
            print(f"❌ avatar delete failed: {e}")

@app.route('/api/profile/avatar', methods=['GET'])
def get_avatar():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401
    user = User.query.get(uid)
    if not user:
        return jsonify({"error": "User not found"}), 404
    return jsonify({"status": "success", **_avatar_payload(user)}), 200

@app.route('/api/profile/avatar', methods=['POST'])
def upload_avatar():
    uid = session.get('user_id')
    print(f"[avatar] hit uid={uid} ct={request.content_type!r} len={request.content_length}", flush=True)
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401
    user = User.query.get(uid)
    if not user:
        return jsonify({"error": "User not found"}), 404

    data = _read_image_bytes()
    if not data:
        return jsonify({"error": "No image received"}), 400
    if len(data) > MAX_AVATAR_BYTES:
        return jsonify({"error": "Image too large (max 5 MB)"}), 413

    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in ('JPEG', 'PNG'):
            raise ValueError("bad format")
        img = ImageOps.exif_transpose(img)
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            img = img.convert('RGBA')
            bg = Image.new('RGB', img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            img = bg
        else:
            img = img.convert('RGB')
        img = ImageOps.fit(img, (AVATAR_SIZE, AVATAR_SIZE), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, 'JPEG', quality=82, optimize=True)
        out.seek(0)
    except (UnidentifiedImageError, ValueError, OSError, Image.DecompressionBombError):
        return jsonify({"error": "Invalid or unsupported image. Use a JPG or PNG."}), 400

    new_name = f"{secrets.token_hex(16)}.jpg"
    try:
        s3.upload_fileobj(out, B2_BUCKET, AVATAR_PREFIX + new_name,
                          ExtraArgs={'ContentType': 'image/jpeg'})
    except Exception as e:
        print(f"❌ avatar upload failed: {e}")
        return jsonify({"error": "Upload failed. Please try again."}), 502

    old = user.avatar_file
    try:
        user.avatar_file = new_name
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        _remove_avatar_file(new_name)
        print(f"❌ avatar save failed: {e}")
        return jsonify({"error": "Could not save your photo"}), 500

    if old and old != new_name:
        _remove_avatar_file(old)
    return jsonify({"status": "success", **_avatar_payload(user)}), 200

@app.route('/api/profile/avatar', methods=['DELETE'])
def delete_avatar():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401
    user = User.query.get(uid)
    if not user:
        return jsonify({"error": "User not found"}), 404
    old = user.avatar_file
    try:
        user.avatar_file = None
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"❌ avatar remove failed: {e}")
        return jsonify({"error": "Could not remove your photo"}), 500
    _remove_avatar_file(old)
    return jsonify({"status": "success", "avatar_url": None, "avatar_key": None}), 200

# ======================
# STORY STARTS
# ======================
STORY_PREFIX = 'stories/'
STORY_TTL = timedelta(hours=24)
MAX_ACTIVE_STORIES = 5
STORY_NAME_RE = re.compile(r'^[a-f0-9]{32}\.(jpg|mp4|mov)$')
VIDEO_EXTS = {'mp4', 'mov'}
MAX_VIDEO_BYTES = 10 * 1024 * 1024
MAX_VIDEO_SECONDS = 30

MAX_STORY_IMAGE_BYTES = 30 * 1024 * 1024  # 30 MB
MAX_STORY_VIDEO_BYTES = 50 * 1024 * 1024  # 50 MB

def _story_ctype(name):
    ext = name.rsplit('.', 1)[-1].lower()
    return {'mp4': 'video/mp4', 'mov': 'video/quicktime'}.get(ext, 'image/jpeg')

class Story(db.Model):
    __tablename__ = 'story'
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False, index=True)
    file = db.Column(db.String(80), nullable=False)
    caption = db.Column(db.String(200), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    viewed_by = db.Column(db.Text, nullable=True)
    media_type = db.Column(db.String(20), nullable=False, default='image')
    duration_seconds = db.Column(db.Integer, nullable=True)
    expires_at = db.Column(db.DateTime, nullable=True, index=True)
    is_deleted = db.Column(db.Boolean, nullable=False, default=False)

    user = db.relationship('User', backref=db.backref('stories', lazy=True))


def _save_video_story(uid, f, caption, duration):
    ext = os.path.splitext(f.filename or '')[1].lower().lstrip('.')
    mime = (f.mimetype or '').lower()

    if ext not in VIDEO_EXTS:
        ext = {
            'video/mp4': 'mp4',
            'video/quicktime': 'mov'
        }.get(mime, '')

    if ext not in VIDEO_EXTS:
        return jsonify({"error": "Only MP4 or MOV videos are allowed"}), 400

    # Validate file size before reading
    try:
        f.stream.seek(0, os.SEEK_END)
        video_size = f.stream.tell()
        f.stream.seek(0)

        if video_size > MAX_STORY_VIDEO_BYTES:
            return jsonify({
                "error": "Video too large (maximum 50 MB)"
            }), 413

    except (OSError, AttributeError):
        return jsonify({
            "error": "Could not validate video size. Please try again."
        }), 400

    data = f.read(MAX_STORY_VIDEO_BYTES + 1)

    if not data:
        return jsonify({"error": "The video is empty"}), 400

    if len(data) > MAX_STORY_VIDEO_BYTES:
        return jsonify({
            "error": "Video too large (maximum 50 MB)"
        }), 413

    if data[4:8] != b'ftyp':
        return jsonify({
            "error": "Invalid or unsupported video"
        }), 400

    if duration is not None and duration > MAX_VIDEO_SECONDS + 1:
        return jsonify({
            "error": f"Video too long (max {MAX_VIDEO_SECONDS} seconds)"
        }), 400

    name = f"{secrets.token_hex(16)}.{ext}"

    try:
        s3.upload_fileobj(
            io.BytesIO(data),
            B2_BUCKET,
            STORY_PREFIX + name,
            ExtraArgs={'ContentType': _story_ctype(name)}
        )

    except Exception as e:
        print(f"❌ story video upload failed: {e}")
        return jsonify({
            "error": "Upload failed. Please try again."
        }), 502

    try:
        db.session.add(
            Story(
                user_id=uid,
                file=name,
                caption=caption,
                media_type='video',
                duration_seconds=duration or None
            )
        )
        db.session.commit()

    except Exception as e:
        db.session.rollback()
        _remove_story_file(name)
        print(f"❌ story video save failed: {e}")

        return jsonify({
            "error": "Could not save your story"
        }), 500

    return jsonify({"status": "success"}), 201

def _active_stories():
    return Story.query.filter(
        Story.is_deleted == False,
        Story.created_at >= datetime.utcnow() - STORY_TTL,
    )

def _purge_expired_stories():
    try:
        cutoff = datetime.utcnow() - STORY_TTL
        old = Story.query.filter(Story.created_at < cutoff).limit(50).all()
        files = [s.file for s in old]
        for s in old:
            db.session.delete(s)
        db.session.commit()
        for f in files:
            _remove_story_file(f)
        return len(files)
    except Exception as e:
        db.session.rollback()
        print(f"❌ story purge failed: {e}")
        return 0

def _story_url(name):
    if not name or not STORY_NAME_RE.match(name):
        return None
    try:
        return s3.generate_presigned_url(
            'get_object',
            Params={'Bucket': B2_BUCKET, 'Key': STORY_PREFIX + name,
                    'ResponseContentType': 'image/jpeg'},
            ExpiresIn=SIGNED_URL_TTL)
    except Exception as e:
        print(f"❌ story presign failed: {e}")
        return None

def _remove_story_file(name):
    if name and STORY_NAME_RE.match(name):
        try:
            s3.delete_object(Bucket=B2_BUCKET, Key=STORY_PREFIX + name)
        except Exception as e:
            print(f"❌ story delete failed: {e}")

def _load_views(story):
    try:
        v = json.loads(story.viewed_by) if story.viewed_by else {}
    except (ValueError, TypeError):
        v = {}
    if isinstance(v, list):                      # legacy format
        v = {str(i): None for i in v}
    return v if isinstance(v, dict) else {}

# ---------- automatic Backblaze cleanup (runs when someone uploads a story) ----------
STORY_CLEANUP_INTERVAL = 600                 # at most once per 10 min per worker
STORY_ORPHAN_GRACE = timedelta(hours=1)      # never touch files newer than this
STORY_CLEANUP_MAX_DELETES = 500              # cap per run
_story_cleanup_lock = threading.Lock()
_story_cleanup_last = 0.0

def _cleanup_story_storage():
    """
    1. Purge expired story rows (and their files).
    2. Compare files in B2 under stories/ with rows in the DB.
    3. Permanently delete every B2 file/version that has no DB row.
    """
    global _story_cleanup_last
    if not _story_cleanup_lock.acquire(blocking=False):
        return                                   # another cleanup is running
    try:
        if time.time() - _story_cleanup_last < STORY_CLEANUP_INTERVAL:
            return
        _story_cleanup_last = time.time()

        with app.app_context():
            try:
                # 1) expired rows
                for _ in range(20):
                    if _purge_expired_stories() == 0:
                        break

                # 2) what the DB still needs
                keep = {f for (f,) in db.session.query(Story.file).all()}

                # 3) everything in B2 under stories/ (live files, old versions, hide markers)
                entries = []
                paginator = s3.get_paginator('list_object_versions')
                for page in paginator.paginate(Bucket=B2_BUCKET, Prefix=STORY_PREFIX):
                    entries.extend(page.get('Versions') or [])
                    entries.extend(page.get('DeleteMarkers') or [])

                b2_names = {x['Key'][len(STORY_PREFIX):] for x in entries}
                print(f"[story-cleanup] files in B2={len(b2_names)} rows in DB={len(keep)}", flush=True)

                # 4) delete the ones with no DB row
                cutoff = datetime.now(ZoneInfo("UTC")) - STORY_ORPHAN_GRACE
                deleted = 0
                for x in entries:
                    name = x['Key'][len(STORY_PREFIX):]
                    if name in keep or not STORY_NAME_RE.match(name):
                        continue
                    if x['LastModified'] > cutoff:       # maybe an upload still in progress
                        continue
                    if deleted >= STORY_CLEANUP_MAX_DELETES:
                        break
                    try:
                        s3.delete_object(Bucket=B2_BUCKET, Key=x['Key'],
                                         VersionId=x['VersionId'])
                        deleted += 1
                    except Exception as err:
                        print(f"❌ story cleanup delete failed for {x['Key']}: {err}")
                print(f"[story-cleanup] permanently deleted {deleted} orphan file version(s)", flush=True)
            except Exception as err:
                print(f"❌ story cleanup failed: {err}")
            finally:
                db.session.remove()
    finally:
        _story_cleanup_lock.release()

@app.route('/api/stories', methods=['POST'])
def upload_story():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    threading.Thread(target=_cleanup_story_storage, daemon=True).start()

    j = request.get_json(silent=True) or {}
    caption = ((request.form.get('caption') or j.get('caption') or '')).strip()[:200] or None

    print("Received caption:", repr(request.form.get("caption")))

    cutoff = datetime.utcnow() - STORY_TTL
    active = Story.query.filter(Story.user_id == uid, Story.created_at >= cutoff,
                                Story.is_deleted == False).count()
    if active >= MAX_ACTIVE_STORIES:
        return jsonify({"error": f"You can have at most {MAX_ACTIVE_STORIES} active stories"}), 400

    f = request.files.get('file')
    media_type = "image" # Default to image

    if f is not None and f.filename:
        ext = os.path.splitext(f.filename)[1].lower().lstrip('.')
        mime = (f.mimetype or '').lower()
        
        # 🚨 Check if it's a video
        if ext in VIDEO_EXTS or mime in ('video/mp4', 'video/quicktime'):
            media_type = "video"

            try:
                duration = float(request.form.get('duration') or 0) or None
            except (ValueError, TypeError):
                return jsonify({"error": "Invalid video duration"}), 400

            return _save_video_story(uid, f, caption, duration)
            
        if ext not in ('jpg', 'jpeg', 'png') and mime not in ('image/jpeg', 'image/jpg', 'image/png'):
            return jsonify({"error": "Only PNG, JPG or JPEG images are allowed"}), 400
        data = f.read(MAX_STORY_IMAGE_BYTES + 1)
    else:
        data = _read_image_bytes()          # old base64 clients still work

    if not data:
        return jsonify({"error": "No image received"}), 400
    if len(data) > MAX_STORY_IMAGE_BYTES:
        return jsonify({"error": "Image too large (max 30 MB)"}), 413
    
    try:
        img = Image.open(io.BytesIO(data))
        if img.format not in ('JPEG', 'PNG'):
            raise ValueError("bad format")
        img = ImageOps.exif_transpose(img)
        if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
            img = img.convert('RGBA')
            bg = Image.new('RGB', img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            img = bg
        else:
            img = img.convert('RGB')
        img.thumbnail((1080, 1920), Image.LANCZOS)
        out = io.BytesIO()
        img.save(out, 'JPEG', quality=80, optimize=True)
        out.seek(0)
    except (UnidentifiedImageError, ValueError, OSError, Image.DecompressionBombError):
        return jsonify({"error": "Invalid or unsupported image. Use PNG, JPG or JPEG."}), 400

    name = f"{secrets.token_hex(16)}.jpg"
    try:
        s3.upload_fileobj(out, B2_BUCKET, STORY_PREFIX + name,
                          ExtraArgs={'ContentType': 'image/jpeg'})
    except Exception as e:
        print(f"❌ story upload failed: {e}")
        return jsonify({"error": "Upload failed. Please try again."}), 502

    try:
        new_story = Story(user_id=uid, file=name, caption=caption)
        db.session.add(new_story)
        db.session.commit()

        # --- SEND PUSH NOTIFICATIONS TO TEAMMATES ---
        try:
            uploader = User.query.get(uid)
            uploader_name = uploader.name if uploader else "Someone"
            
            # 1. Find all teams the uploader belongs to
            my_team_ids = [tm.team_id for tm in TeamMember.query.filter_by(user_id=uid).all()]
            
            if my_team_ids:
                # 2. Find all unique users in those teams (excluding the uploader)
                teammates = TeamMember.query.filter(
                    TeamMember.team_id.in_(my_team_ids), 
                    TeamMember.user_id != uid
                ).all()
                
                recipient_ids = list({m.user_id for m in teammates})
                
                # 3. Get their push tokens
                tokens = [t.token for t in PushToken.query.filter(PushToken.user_id.in_(recipient_ids)).all()]
                
                # 4. Send the notification
                if tokens:
                    # 🚨 SHORT & PUNCHY TEXT
                    if media_type == "video":
                        title_text = f"🎥 {uploader_name} posted a video"
                        body_text = "Tap to watch their story now"
                    else:
                        title_text = f"📸 {uploader_name} posted a photo"
                        body_text = "Tap to view their story now"
                    
                    send_expo_push(
                        tokens,
                        title=title_text,
                        body=body_text,
                        data_payload={
                            "screen": "story",
                            "user_id": uploader.id,
                            "name": uploader_name,
                            "media_type": media_type
                        }
                    )
                    print(f"✅ {media_type.capitalize()} Story push sent to {len(tokens)} devices.")
                else:
                    print("⚠️ No push tokens found for teammates.")
            else:
                print("⚠️ User is not in any teams.")
                
        except Exception as push_err:
            print(f"❌ Story push notification failed: {push_err}")

    except Exception as e:
        db.session.rollback()
        _remove_story_file(name)
        print(f"❌ story save failed: {e}")
        return jsonify({"error": "Could not save your story"}), 500
        
    return jsonify({"status": "success"}), 201

@app.route('/api/stories', methods=['GET'])
def list_stories():
    uid = session.get('user_id')
    if not uid:
        return jsonify({"status": "error", "error": "Unauthorized"}), 401

    _purge_expired_stories()

    group_ids = [r[0] for r in (db.session.query(TeamMember.team_id)
                 .join(Team, Team.id == TeamMember.team_id)
                 .filter(TeamMember.user_id == uid, Team.is_direct == False).all())]
    visible = {uid}
    if group_ids:
        visible |= {r[0] for r in db.session.query(TeamMember.user_id)
                    .filter(TeamMember.team_id.in_(group_ids)).all()}

    stories = (_active_stories().filter(Story.user_id.in_(visible))
               .order_by(Story.created_at.asc()).all())
    by_user = {}
    for s in stories:
        by_user.setdefault(s.user_id, []).append(s)

    users = {u.id: u for u in User.query.filter(User.id.in_(visible)).all()}

    def build(u, items):
        return {
            "user_id": u.id,
            "name": u.name,
            "avatar_url": _avatar_url(u),
            "avatar_key": u.avatar_file,
            "is_me": u.id == uid,
            "stories": [{
                "id": s.id,
                "key": s.file,
                "url": _story_url(s.file),
                "caption": s.caption,
                "media_type": s.media_type or 'image',
                "duration_seconds": s.duration_seconds,
                "created_at": _iso_utc(s.created_at),
                "seen": str(uid) in _load_views(s),
                "views": len(_load_views(s)) if u.id == uid else None,
            } for s in items],
        }

    groups = []
    if uid in users:
        groups.append(build(users[uid], by_user.get(uid, [])))
    others = [(u2, items) for u2, items in by_user.items() if u2 != uid and u2 in users]
    others.sort(key=lambda p: p[1][-1].created_at, reverse=True)
    for u2, items in others:
        groups.append(build(users[u2], items))

    return jsonify({"status": "success", "groups": groups}), 200

@app.route('/api/stories/<int:story_id>/view', methods=['POST'])
def mark_story_viewed(story_id):
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    story = Story.query.filter_by(id=story_id, is_deleted=False).first()
    if not story:
        return jsonify({"error": "Story not found"}), 404
    if story.user_id == uid:
        return jsonify({"status": "success"}), 200
    if not _share_a_team(uid, story.user_id):
        return jsonify({"error": "Forbidden"}), 403

    try:
        views = _load_views(story)
        if str(uid) not in views:
            views[str(uid)] = _iso_utc(datetime.utcnow())
            story.viewed_by = json.dumps(views)
            db.session.commit()
        return jsonify({"status": "success"}), 200
    except Exception as e:
        db.session.rollback()
        print(f"❌ mark viewed failed: {e}")
        return jsonify({"error": "Failed"}), 500

MAX_STORY_REPLY_CHARS = 500

def _get_or_create_dm(uid, other_id):
    """Returns (team, error). Same logic as dm_start."""
    key = f"{min(uid, other_id)}_{max(uid, other_id)}"
    team = Team.query.filter_by(dm_key=key).first()
    if team:
        return team, None
    try:
        team = Team(name="Direct", created_by=uid, is_direct=True, dm_key=key)
        db.session.add(team)
        db.session.flush()
        db.session.add(TeamMember(team_id=team.id, user_id=uid, role='member'))
        db.session.add(TeamMember(team_id=team.id, user_id=other_id, role='member'))
        db.session.commit()
        return team, None
    except IntegrityError:           # the other person created it first
        db.session.rollback()
        return Team.query.filter_by(dm_key=key).first(), None
    except Exception as e:
        db.session.rollback()
        print(f"❌ story DM create failed: {e}")
        return None, "Could not start chat"


@app.route('/api/stories/<int:story_id>/reply', methods=['POST'])
def reply_to_story(story_id):
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401

    story = _active_stories().filter(Story.id == story_id).first()
    if not story:
        return jsonify({"error": "This story is no longer available"}), 404
    if story.user_id == uid:
        return jsonify({"error": "You can't reply to your own story"}), 400
    if not _share_a_team(uid, story.user_id):
        return jsonify({"error": "Forbidden"}), 403

    data = request.get_json(silent=True) or {}
    text = (data.get('text') or '').strip()
    reaction = (data.get('reaction') or '').strip()

    if reaction:
        if len(reaction) > 8:
            return jsonify({"error": "Invalid reaction"}), 400
        body = reaction
        push_body_tail = f"reacted {reaction} to your story"
    elif text:
        if len(text) > MAX_STORY_REPLY_CHARS:
            return jsonify({"error": f"Reply too long (max {MAX_STORY_REPLY_CHARS} chars)"}), 400
        body = text
        push_body_tail = f"replied to your story: {text}"
    else:
        return jsonify({"error": "Reply cannot be empty"}), 400

    team, err = _get_or_create_dm(uid, story.user_id)
    if err or not team:
        return jsonify({"error": err or "Could not start chat"}), 500

    sender = User.query.get(uid)
    try:
        msg = TeamMessage(
            team_id=team.id, user_id=uid, body=body,
            story_id=story.id,
            story_owner_id=story.user_id,
            story_caption=(story.caption or None),
            story_media_type=story.media_type,
        )
        db.session.add(msg)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"❌ story reply save failed: {e}")
        return jsonify({"error": "Send failed"}), 500

    # ---- push to the story author (skip if they're viewing this chat) ----
    try:
        if story.user_id not in viewing_user_ids(team.id):
            tokens = [t.token for t in
                      PushToken.query.filter_by(user_id=story.user_id).all()]
            if tokens:
                sender_name = sender.name if sender else "Someone"
                send_expo_push(
                    tokens,
                    title=sender_name,
                    body=build_push_preview(push_body_tail, limit=120),
                    data_payload={
                        "screen": "team-chat",
                        "team_id": team.id,
                        "message_id": msg.id,
                        "dm": True,
                        "name": sender_name,   # DM: receiver sees the sender's name
                    },
                )
    except Exception as push_err:
        print(f"❌ Story reply push failed: {push_err}")

    return jsonify({"status": "success", "team_id": team.id}), 201

@app.route('/api/stories/<int:story_id>/viewers', methods=['GET'])
def story_viewers(story_id):
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401
    s = Story.query.filter_by(id=story_id, user_id=uid, is_deleted=False).first()
    if not s:
        return jsonify({"error": "Story not found"}), 404

    views = _load_views(s)
    ids = [int(k) for k in views if str(k).isdigit()]
    users = {u.id: u for u in User.query.filter(User.id.in_(ids)).all()} if ids else {}
    out = [{
        "user_id": int(k),
        "name": users[int(k)].name,
        "avatar_url": _avatar_url(users[int(k)]),
        "avatar_key": users[int(k)].avatar_file,
        "viewed_at": t,
    } for k, t in views.items() if str(k).isdigit() and int(k) in users]
    out.sort(key=lambda x: x["viewed_at"] or "", reverse=True)
    return jsonify({"status": "success", "viewers": out}), 200
    
@app.route('/api/stories/<int:story_id>', methods=['DELETE'])
def delete_story(story_id):
    uid = session.get('user_id')
    if not uid:
        return jsonify({"error": "Unauthorized"}), 401
    s = Story.query.filter_by(id=story_id, user_id=uid).first()
    if not s:
        return jsonify({"error": "Story not found"}), 404
    name = s.file
    try:
        db.session.delete(s)
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        print(f"❌ story delete failed: {e}")
        return jsonify({"error": "Delete failed"}), 500
    _remove_story_file(name)
    return jsonify({"status": "success"}), 200

#==========================================
# STORY ENDS
#==========================================

# Fetch user profile data
@app.route('/api/profile', methods=['GET'])
def get_profile():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({"status": "error", "message": "Session expired"}), 401

    user = User.query.get(user_id)
    if not user:
        session.clear()
        return jsonify({"status": "error", "message": "User not found"}), 401

    return jsonify({
        "status": "success",
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "is_admin": _is_admin(user),
            **_avatar_payload(user),
        }
    }), 200

# Update profile details
@app.route('/api/profile/update', methods=['POST'])
def update_profile():
    user_id = session.get('user_id')
    if not user_id:
        return jsonify({"status": "error", "message": "Session expired"}), 401

    user = User.query.get(user_id)
    if not user:
        session.clear()
        return jsonify({"status": "error", "message": "User not found"}), 401

    data = request.get_json() or {}
    new_name = data.get('name', '').strip()
    new_email = data.get('email', '').strip().lower()

    if not new_name or not new_email:
        return jsonify({"status": "error", "message": "Name and email are required"}), 400

    # Check if the new email is already taken by another account
    existing_user = User.query.filter(User.email == new_email, User.id != user.id).first()
    if existing_user:
        return jsonify({"status": "error", "message": "Email is already in use"}), 400

    user.name = new_name
    user.email = new_email
    session['username'] = new_name  # Keep session username synced

    db.session.commit()

    return jsonify({
        "status": "success",
        "message": "Profile updated successfully",
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "is_admin": _is_admin(user),
            **_avatar_payload(user),
        }
    }), 200



# ======================
# LOGOUT API
# ======================

@app.route('/api/logout', methods=['GET', 'POST'])
def logout():
    user_id = session.get('user_id')
    if user_id:
        user = User.query.get(user_id)
        if user:
            # ✅ FORCE OFFLINE STATUS
            user.is_signed_in = False

            # Update last_status_change so the UI shows "Signed out X ago"
            user.last_status_change = now_ist_naive()

            # Stop pushes to this phone after logout
            PushToken.query.filter_by(user_id=user.id).delete()

            db.session.commit()

    session.clear()
    session.modified = True

    response = jsonify({"status": "success", "message": "Logged out successfully"})
    response.delete_cookie('session', path='/', domain=None, secure=True, httponly=True, samesite='None')
    response.delete_cookie('session', path='/', domain=None, secure=False, httponly=True, samesite='Lax')
    return response, 200

# ======================
# TASK API ENDPOINTS
# ======================

@app.route('/api/tasks', methods=['GET'])
def get_tasks():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    todos = Todo.query.filter_by(user_id=session['user_id'], is_deleted=False).order_by(Todo.SNo.desc()).all()

    return jsonify([{
        "SNo": t.SNo, "title": t.title, "desc": t.desc,
        "date_created": t.date_created.isoformat()
    } for t in todos])

@app.route('/api/addTodo', methods=['POST'])
def add_todo():
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json()
    if not data:
        return jsonify({"status": "error", "message": "No data provided"}), 400

    # 1. Extract and Sanitize (Store in variables)
    title = data.get('title', '').strip()
    desc = data.get('desc', '').strip()

    # 2. Strict Validation (Check the clean variables)
    if not title:
        return jsonify({"status": "error", "message": "Title is required!"}), 400
    if not desc:
        return jsonify({"status": "error", "message": "Description is required!"}), 400

    try:
        new_todo = Todo(
            title=title,  # FIXED: Use the 'title' variable you just stripped
            desc=desc,    # FIXED: Use the 'desc' variable you just stripped
            user_id=session['user_id'],
            date_created=datetime.now(IST).date()
        )
        db.session.add(new_todo)
        db.session.commit()
        return jsonify({"status": "success", "message": "Task added!"}), 201
    except Exception as e:
        db.session.rollback() # Important for keeping the DB healthy
        return jsonify({"status": "error", "message": str(e)}), 500

# 🔥 NEW SEPARATE API ROUTE FOR TOGGLING STATE ONLY
@app.route('/api/tasks/toggle/<int:SNo>', methods=['POST'])
def api_toggle_task_complete(SNo):
    try:
        if 'user_id' not in session:
            return jsonify({"status": "error", "message": "Unauthorized access"}), 401

        todo = Todo.query.filter_by(SNo=SNo, user_id=session['user_id']).first()
        if not todo:
            return jsonify({"status": "error", "message": "Task not found"}), 404

        # Simply invert the current boolean flag
        todo.is_completed = not todo.is_completed
        todo.date_updated = datetime.now(IST).date()

        db.session.commit()
        return jsonify({
            "status": "success",
            "message": "Status updated successfully",
            "is_completed": todo.is_completed
        }), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/delete/<int:sno>', methods=['DELETE'])
def delete_todo(sno):
    if 'user_id' not in session:
        return jsonify({"error": "Unauthorized"}), 401

    todo = Todo.query.filter_by(SNo=sno, user_id=session['user_id']).first()
    if todo:
        # ✅ CHANGE: Soft delete instead of hard delete
        todo.is_deleted = True
        db.session.commit()
        return jsonify({"status": "success", "message": "Deleted"}), 200
    return jsonify({"error": "Not found"}), 404

# ======================
# FORGOT PASSWORD API
# ======================

import traceback   # add this to your imports

def send_otp(email):
    otp = str(random.randint(100000, 999999))
    sender_email = (os.getenv('EMAIL_USER') or '').replace(' ', '')
    sender_password = (os.getenv('EMAIL_PASS') or '').replace(' ', '')

    # 🔎 Sanity-check that credentials are even loaded
    print("=" * 60)
    print("SMTP DEBUG")
    print(f"  EMAIL_USER set      : {bool(sender_email)}  ({sender_email})")
    print(f"  EMAIL_PASS set      : {bool(sender_password)}  (len={len(sender_password) if sender_password else 0})")
    print(f"  recipient           : {email}")
    print("=" * 60)

    if not sender_email or not sender_password:
        print("❌ SMTP Error: EMAIL_USER or EMAIL_PASS environment variable is missing")
        return None

    msg = EmailMessage()
    msg.set_content(f"Your FitWisely OTP is: {otp}\n\nValid for 3 minutes.")
    msg['Subject'] = "FitWisely: Password Reset OTP"
    msg['From'] = sender_email
    msg['To'] = email

    try:
        context = ssl.create_default_context()
        print("→ Connecting to smtp.gmail.com:465 ...")
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context, timeout=15) as server:
            print("→ Connected. Logging in ...")
            server.login(sender_email, sender_password)
            print("→ Logged in. Sending message ...")
            server.send_message(msg)
            print("→ Message sent.")
        return otp

    # ---- FULL, EXACT ERROR REPORTING ----
    except smtplib.SMTPAuthenticationError as e:
        print("❌ SMTPAuthenticationError (bad username/app password)")
        print(f"   smtp_code  : {e.smtp_code}")
        print(f"   smtp_error : {e.smtp_error!r}")
        traceback.print_exc()
        return None

    except smtplib.SMTPException as e:
        print("❌ SMTPException")
        print(f"   type       : {type(e).__name__}")
        print(f"   smtp_code  : {getattr(e, 'smtp_code', 'n/a')}")
        print(f"   smtp_error : {getattr(e, 'smtp_error', 'n/a')!r}")
        traceback.print_exc()
        return None

    except (OSError, ssl.SSLError) as e:
        print("❌ Network / SSL error")
        print(f"   type       : {type(e).__name__}")
        print(f"   errno      : {getattr(e, 'errno', 'n/a')}")
        print(f"   strerror   : {getattr(e, 'strerror', 'n/a')}")
        traceback.print_exc()
        return None

    except Exception as e:
        print("❌ Unexpected SMTP error")
        print(f"   type       : {type(e).__name__}")
        traceback.print_exc()
        return None

# 1. Request OTP
@app.route('/api/forgot_password', methods=['POST'])
def api_forgot_password():
    data = request.get_json()
    email = data.get('email', "").strip().lower()

    if not email:
        return jsonify({"status": "error", "message": "Email is required"}), 400

    # ✅ Use the same validation
    is_valid, error_msg, corrected_email = validate_email_address(email)

    if not is_valid:
        return jsonify({"status": "error", "message": error_msg}), 400

    if corrected_email and corrected_email != email:
        email = corrected_email

    user = User.query.filter_by(email=email).first()

    if not user:
        # Don't reveal if email exists or not (security)
        return jsonify({"status": "success", "message": "If the email exists, an OTP has been sent"}), 200

    otp_code = send_otp(email)
    if otp_code:
        user.otp = otp_code
        user.otp_expiry = datetime.now() + timedelta(minutes=5)
        db.session.commit()
        return jsonify({"status": "success", "message": "OTP sent successfully"}), 200

    return jsonify({"status": "error", "message": "Failed to send OTP"}), 500

# 2. Verify OTP (As you wrote it, it's perfect once the DB is populated)
@app.route('/api/verify_otp', methods=['POST'])
def api_verify_otp():
    data = request.get_json()
    email = data.get('email')
    entered_otp = data.get('otp', '').strip()

    user = User.query.filter_by(email=email).first()

    if not user or not user.otp:
        return jsonify({"status": "error", "message": "The OTP has expired or does not exist. Please request a new verification code."}), 400

    if datetime.now() > user.otp_expiry:
        return jsonify({"status": "error", "message": "OTP expired"}), 400

    if user.otp == entered_otp:
        return jsonify({"status": "success", "message": "OTP verified"}), 200

    return jsonify({"status": "error", "message": "Invalid OTP"}), 400

# 3. Reset Password
@app.route('/api/reset_password', methods=['POST'])
def api_reset_password():
    data = request.get_json() or {}
    email = (data.get('email') or '').strip().lower()
    otp = (data.get('otp') or '').strip()
    password = data.get('password') or ''

    if len(password) < 6:
        return jsonify({"status": "error", "message": "Password must be at least 6 characters"}), 400

    user = User.query.filter_by(email=email).first()
    if (not user or not user.otp or not user.otp_expiry
            or datetime.now() > user.otp_expiry
            or not hmac.compare_digest(user.otp, otp)):
        return jsonify({"status": "error", "message": "Invalid or expired OTP"}), 400

    user.password = generate_password_hash(password)
    user.otp = None
    user.otp_expiry = None
    db.session.commit()
    return jsonify({"status": "success", "message": "Password updated"}), 200

# ======================
# UPDATE TODO API
# ======================
# Synchronized API Route for Mobile Update
@app.route('/api/update/<int:SNo>', methods=['POST'])
def api_update_todo(SNo):
    try:
        # 1. Authentication check (Mirroring your web logic)
        if 'user_id' not in session:
            return jsonify({"status": "error", "message": "Please log in to update tasks!"}), 401

        # 2. Get the todo item with ownership check
        todo = Todo.query.filter_by(SNo=SNo, user_id=session['user_id']).first()
        if not todo:
            return jsonify({"status": "error", "message": "Task not found!"}), 404

        # 3. Get JSON data from mobile request
        data = request.get_json()
        title = data.get('title', '').strip()
        desc = data.get('desc', '').strip()

        # 4. Input validation (Mirroring your web logic)
        if not title:
            return jsonify({"status": "error", "message": "Title cannot be empty!"}), 400

        # 5. Timezone logic (Fixing the 'ist' not defined error)
        # Ensure 'ist' is defined at the top of your app.py: ist = pytz.timezone('Asia/Kolkata')
        global IST
        current_ist_date = datetime.now(IST).date()

        # 6. Update fields
        todo.title = title
        todo.desc = desc
        todo.date_updated = current_ist_date

        db.session.commit()
        return jsonify({"status": "success", "message": "Task updated successfully!"}), 200

    except Exception as e:
        db.session.rollback()
        return jsonify({"status": "error", "message": str(e)}), 500

from sqlalchemy import func # Ensure this is imported at the top of your app.py

@app.route('/api/public/stats', methods=['GET'])
def public_stats():
    try:
        # 1. Existing counts
        total_users = db.session.query(User).count()
        total_steps = db.session.query(
            func.coalesce(func.sum(StepLog.walking_steps), 0) +
            func.coalesce(func.sum(StepLog.treadmill_steps), 0)
        ).scalar() or 0
        tasks_handled = db.session.query(Todo).count()

        # 2. New counts: Total Teams
        total_teams = db.session.query(Team).filter_by(is_direct=False).count()

        # 3. New counts: Total API Calls (from the AppStat table we created)
        stat = AppStat.query.filter_by(key='total_api_calls').first()
        total_api_calls = stat.value if stat else 0
        total_reel_seconds = int( db.session.query(func.coalesce(func.sum(ReelDaily.seconds), 0)).scalar() or 0 )
        total_stories = Story.query.filter(
            Story.created_at >= datetime.utcnow() - timedelta(hours=24)
        ).count()        

        total_music_tracks = MusicTrack.query.count()
        total_music_playlists = MusicPlaylist.query.count()
        official_music_playlists = MusicPlaylist.query.filter_by(is_official=True).count()
        total_track_likes = MusicTrackLike.query.count()

        return jsonify({
            "status": "success",
            # Raw values
            "total_users": int(total_users),
            "total_steps": int(total_steps),
            "tasks_handled": int(tasks_handled),
            "total_teams": int(total_teams),           # ✅ Added
            "total_api_calls": int(total_api_calls),   # ✅ Added
            "total_reel_seconds": total_reel_seconds,

            "total_music_tracks": total_music_tracks,
            "total_music_playlists": total_music_playlists,
            "official_music_playlists": official_music_playlists,
            "total_track_likes": total_track_likes,

            # ✅ Pre-formatted display strings
            "display": {
                "total_users":   format_compact_number(total_users),
                "total_steps":   format_compact_number(total_steps),
                "tasks_handled": format_compact_number(tasks_handled),
                "total_teams":   format_compact_number(total_teams),      # ✅ Added
                "total_api_calls": format_compact_number(total_api_calls), # ✅ Added
                "total_reel_time": format_reel_duration(total_reel_seconds),
                "total_music_tracks": f"{total_music_tracks:,}",
                "total_music_playlists": f"{total_music_playlists:,}",
                "official_music_playlists": f"{official_music_playlists:,}",
                "total_track_likes": f"{total_track_likes:,}",
                "total_stories": format_compact_number(total_stories),
            },
        }), 200
    except Exception as e:
        print(f"❌ Public stats error: {e}")
        return jsonify({"status": "error", "error": str(e)}), 500
    
# ======================
# INITIALIZATION
# ======================
# This function compiles the user's daily fitness stats and pending tasks into a beautifully formatted HTML email, and sends it to their registered email address. It handles both the case where the user has no step data for the day (showing 0 steps) and the case where they have pending tasks (listing them in a table). The email also includes a prominent button that deep-links back into the FitWisely app for maximum engagement.
from datetime import timedelta

def _dynamic_stat_font_px(formatted_value: str, base_px: int = 17, min_px: int = 12) -> int:
    """Scale font size down slightly when formatted numbers get long (e.g. 1,000,000+)."""
    length = len(str(formatted_value))
    if length <= 6:
        return base_px
    if length <= 9:
        return max(min_px, base_px - 2)
    return max(min_px, base_px - 4)


# Weekly email report for the steps (Monday to Sunday, walking steps only)
def send_weekly_progress_report():
    sender_email = (os.getenv('EMAIL_USER') or '').replace(' ', '')
    sender_password = (os.getenv('EMAIL_PASS') or '').replace(' ', '')
    login_url = "https://TaskCare360.pythonanywhere.com/open-app"

    sent_to = []
    skipped = []
    failed = []

    if not sender_email or not sender_password:
        print("❌ Email credentials missing")
        return {
            "error": "Email credentials missing",
            "total_users": 0,
            "emails_sent": 0,
            "sent_to": sent_to,
            "skipped": skipped,
            "failed": failed,
        }

    try:
        users = User.query.all()
        if not users:
            print("No users found")
            return {
                "error": "No users found",
                "total_users": 0,
                "emails_sent": 0,
                "sent_to": sent_to,
                "skipped": skipped,
                "failed": failed,
            }

        # Monday (weekday 0) through Sunday (weekday 6) of the current week
        today = datetime.now(IST).date()
        week_start = today - timedelta(days=today.weekday())
        week_end = week_start + timedelta(days=6)
        week_dates = [week_start + timedelta(days=i) for i in range(7)]
        week_range_label = f"{week_start.strftime('%d %b')} – {week_end.strftime('%d %b %Y')}"

        with smtplib.SMTP("smtp.gmail.com", 587) as server:
            server.starttls()
            server.login(sender_email, sender_password)

            for user in users:
                try:
                    logs = StepLog.query.filter(
                        StepLog.user_id == user.id,
                        StepLog.date >= week_start,
                        StepLog.date <= week_end,
                    ).all()
                    logs_by_date = {log.date: log for log in logs}

                    default_target = int(user.target_steps) if user.target_steps else 5000

                    # Extract walking-only steps daywise (newest first)
                    day_entries = []
                    total_walk_steps = 0
                    active_days = 0

                    for d in reversed(week_dates):
                        log = logs_by_date.get(d)
                        raw_walk = int((log.walking_steps or 0) if log else 0)
                        walk_steps = raw_walk if raw_walk > 0 else 0

                        raw_target = getattr(log, "target_steps", None) if log else None
                        day_target = (
                            int(raw_target)
                            if (raw_target and int(raw_target) > 0)
                            else default_target
                        )

                        walk_km = round(walk_steps * 0.000762, 2)
                        walk_cal = int(walk_steps * 0.04)

                        if walk_steps > 0:
                            active_days += 1
                            total_walk_steps += walk_steps
                            pace_val = round(1000 / (walk_steps * 0.000762), 1)
                            pace_str = f"{pace_val:.1f}"
                            steps_per_km = round(walk_steps / max(0.01, walk_km))
                            steps_left = max(0, day_target - walk_steps)
                        else:
                            pace_str = "0.0"
                            steps_per_km = 0
                            steps_left = day_target

                        progress_pct = (
                            min(int((walk_steps / day_target) * 100), 100)
                            if day_target > 0
                            else 0
                        )

                        day_entries.append({
                            "date": d,
                            "walk_steps": walk_steps,
                            "walk_km": walk_km,
                            "walk_cal": walk_cal,
                            "pace_str": pace_str,
                            "steps_per_km": steps_per_km,
                            "steps_left": steps_left,
                            "day_target": day_target,
                            "progress_pct": progress_pct,
                        })

                    tasks = (
                        Todo.query.filter_by(
                            user_id=user.id,
                            is_completed=False,
                            is_deleted=False,
                        )
                        .order_by(Todo.SNo.desc())
                        .all()
                    )

                    is_empty_user = (total_walk_steps == 0 and not tasks)
                    if is_empty_user:
                        print(
                            f"📨 Weekly nudge email for {user.name} ({user.email}): "
                            f"No walking steps this week and no pending tasks."
                        )

                    if total_walk_steps > 0:
                        total_walk_km = round(total_walk_steps * 0.000762, 2)
                        total_walk_cal = int(total_walk_steps * 0.04)
                        avg_weekly_steps = round(total_walk_steps / 7)
                        weekly_target = default_target * 7
                        weekly_steps_left = max(0, weekly_target - total_walk_steps)
                        weekly_progress_pct = (
                            min(int((total_walk_steps / weekly_target) * 100), 100)
                            if weekly_target > 0
                            else 0
                        )

                        sum_steps_str = f"{total_walk_steps:,}"
                        sum_km_str = f"{total_walk_km:.2f}"
                        sum_steps_px = _dynamic_stat_font_px(sum_steps_str, base_px=16, min_px=12)
                        sum_km_px = _dynamic_stat_font_px(sum_km_str, base_px=16, min_px=12)

                        daywise_cards_html = ""
                        for entry in day_entries:
                            left_color = "#4ecca3" if entry["steps_left"] == 0 else "#ff6b35"

                            steps_str = f"{entry['walk_steps']:,}"
                            km_str = f"{entry['walk_km']:.2f}"
                            cal_str = f"{entry['walk_cal']:,}"
                            steps_km_str = f"{entry['steps_per_km']:,}"
                            left_str = f"{entry['steps_left']:,}"
                            goal_str = f"{entry['day_target']:,}"

                            steps_px = _dynamic_stat_font_px(steps_str, base_px=16, min_px=12)
                            km_px = _dynamic_stat_font_px(km_str, base_px=16, min_px=12)
                            cal_px = _dynamic_stat_font_px(cal_str, base_px=16, min_px=12)
                            pace_px = _dynamic_stat_font_px(entry["pace_str"], base_px=16, min_px=12)
                            spm_px = _dynamic_stat_font_px(steps_km_str, base_px=16, min_px=12)
                            goal_row_px = _dynamic_stat_font_px(steps_str, base_px=13, min_px=11)

                            daywise_cards_html += f"""
                            <div style="background-color: rgba(255, 255, 255, 0.04); padding: 14px; border-radius: 16px; border: 1px solid rgba(255, 255, 255, 0.10); margin-bottom: 14px; overflow: hidden;">
                                <div style="font-size: 14px; color: #ffffff; font-weight: 800; margin-bottom: 10px; letter-spacing: 0.2px; line-height: 1.3;">
                                    📅 {entry['date'].strftime('%a, %d %b %Y')}
                                </div>
                                <table style="width: 100%; table-layout: fixed; border-collapse: collapse;" cellpadding="0" cellspacing="0">
                                    <tr>
                                        <td style="width: 49%; vertical-align: top; padding-right: 5px;">
                                            <div style="margin-bottom: 6px; padding-left: 2px;">
                                                <span style="color: #4ecca3; font-size: 11px; font-weight: 800; letter-spacing: 0.6px; white-space: nowrap;">🚶 WALKING</span>
                                            </div>
                                            <div style="background-color: rgba(255, 255, 255, 0.03); padding: 10px; border-radius: 12px; border: 1px solid rgba(255, 255, 255, 0.07); overflow-wrap: anywhere;">
                                                <div style="font-size: {steps_px}px; font-weight: bold; color: #ffffff; line-height: 1.25;">{steps_str}</div>
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 700; letter-spacing: 0.5px; margin-bottom: 8px; line-height: 1.3;">STEPS</div>

                                                <div style="font-size: {km_px}px; font-weight: bold; color: #ffffff; line-height: 1.25;">{km_str} <span style="font-size: 10px; color: #a4b0be; font-weight: 500;">KM</span></div>
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 700; letter-spacing: 0.5px; margin-bottom: 8px; line-height: 1.3;">DISTANCE</div>

                                                <div style="font-size: {cal_px}px; font-weight: bold; color: #ff6b35; line-height: 1.25;">{cal_str} <span style="font-size: 10px; color: #a4b0be; font-weight: 500;">CAL</span></div>
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 700; letter-spacing: 0.5px; line-height: 1.3;">ENERGY</div>
                                            </div>
                                        </td>
                                        <td style="width: 2%;"></td>
                                        <td style="width: 49%; vertical-align: top; border-left: 1px solid rgba(255, 255, 255, 0.12); padding-left: 8px;">
                                            <div style="margin-bottom: 6px; padding-left: 2px;">
                                                <span style="color: #4ecca3; font-size: 11px; font-weight: 800; letter-spacing: 0.6px; white-space: nowrap;">⏱️ METRICS</span>
                                            </div>
                                            <div style="background-color: rgba(255, 255, 255, 0.03); padding: 10px; border-radius: 12px; border: 1px solid rgba(255, 255, 255, 0.07); overflow-wrap: anywhere;">
                                                <div style="font-size: {pace_px}px; font-weight: bold; color: #ffffff; line-height: 1.25;">{entry['pace_str']}</div>
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 700; letter-spacing: 0.5px; margin-bottom: 8px; line-height: 1.3;">PACE (MIN/KM)</div>

                                                <div style="font-size: {spm_px}px; font-weight: bold; color: #ffffff; line-height: 1.25;">{steps_km_str}</div>
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 700; letter-spacing: 0.5px; margin-bottom: 8px; line-height: 1.3;">STEPS / KM</div>

                                                <div style="font-size: 16px; font-weight: bold; color: #4ecca3; line-height: 1.25;">{entry['progress_pct']}% <span style="font-size: 10px; color: #a4b0be; font-weight: 500;">DONE</span></div>
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 700; letter-spacing: 0.5px; line-height: 1.3;">GOAL PROGRESS</div>
                                            </div>
                                        </td>
                                    </tr>
                                </table>

                                <div style="height: 1px; background-color: rgba(255, 255, 255, 0.12); margin: 12px 0 10px 0;"></div>
                                <div style="color: #4ecca3; font-size: 11px; font-weight: 800; letter-spacing: 0.8px; margin-bottom: 8px; line-height: 1.3;">DAILY GOAL PROGRESS</div>

                                <table style="width: 100%; table-layout: fixed; border-collapse: collapse;" cellpadding="0" cellspacing="0">
                                    <tr>
                                        <td style="width: 68%; vertical-align: middle; padding-right: 8px; overflow-wrap: anywhere;">
                                            <div style="font-size: {goal_row_px}px; font-weight: 800; color: #ffffff; line-height: 1.4;">
                                                {steps_str} <span style="font-size: 9px; color: #a4b0be; font-weight: 700;">TOTAL STEPS</span>
                                            </div>
                                            <div style="font-size: {goal_row_px}px; font-weight: 800; color: {left_color}; margin-top: 3px; line-height: 1.4;">
                                                {left_str} <span style="font-size: 9px; color: #a4b0be; font-weight: 700;">STEPS LEFT</span>
                                            </div>
                                            <div style="font-size: {goal_row_px}px; font-weight: 800; color: #ffffff; margin-top: 3px; line-height: 1.4;">
                                                {goal_str} <span style="font-size: 9px; color: #a4b0be; font-weight: 700;">DAILY GOAL</span>
                                            </div>
                                        </td>
                                        <td style="width: 32%; vertical-align: middle; text-align: right;">
                                            <div style="display: inline-block; padding: 8px 12px; background-color: rgba(255, 255, 255, 0.05); border-radius: 20px; border: 2px solid #4ecca3; white-space: nowrap;">
                                                <strong style="color: #ffffff; font-size: 14px; font-weight: 800; line-height: 1.2;">{entry['progress_pct']}%</strong>
                                            </div>
                                        </td>
                                    </tr>
                                </table>
                            </div>
                            """

                        fitness_html = f"""
                        <div style="background-color: #16213e; padding: 20px 16px; border-radius: 22px; border: 1.5px solid rgba(255, 255, 255, 0.12); max-width: 460px; margin: 0 auto 20px auto; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; box-shadow: 0 10px 25px rgba(0,0,0,0.35); color: #ffffff; overflow: hidden;">
                            <div style="font-size: 18px; color: #ffffff; font-weight: 800; margin-bottom: 14px; text-align: center; letter-spacing: 0.3px; line-height: 1.3;">
                                📊 Your Fitness Overview
                            </div>

                            <div style="background-color: #1a1a1a; padding: 14px; border-radius: 18px; border: 1.5px solid rgba(78, 204, 163, 0.28); margin-bottom: 16px;">
                                <div style="padding-bottom: 10px; margin-bottom: 12px; border-bottom: 1px solid rgba(78, 204, 163, 0.18);">
                                    <div style="color: #4ecca3; font-size: 14px; font-weight: 800; letter-spacing: 0.8px; line-height: 1.3;">
                                        🏆 WEEKLY WALKING SUMMARY
                                    </div>
                                    <div style="color: #a4b0be; font-size: 11px; margin-top: 2px; line-height: 1.35;">
                                        {week_range_label} · Mon–Sun Walking Only
                                    </div>
                                </div>

                                <div style="background-color: rgba(0, 0, 0, 0.35); padding: 12px 8px; border-radius: 14px; border: 1px solid rgba(255, 255, 255, 0.08);">
                                    <table style="width: 100%; table-layout: fixed; border-collapse: collapse;" cellpadding="0" cellspacing="0">
                                        <tr>
                                            <td style="width: 34%; text-align: center; padding: 0 4px; overflow-wrap: anywhere;">
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 800; letter-spacing: 0.6px; line-height: 1.3;">WALKING STEPS</div>
                                                <div style="color: #ffffff; font-size: {sum_steps_px}px; font-weight: 800; margin-top: 3px; line-height: 1.25;">{sum_steps_str}</div>
                                            </td>
                                            <td style="width: 33%; text-align: center; padding: 0 4px; border-left: 1px solid rgba(255,255,255,0.12); border-right: 1px solid rgba(255,255,255,0.12); overflow-wrap: anywhere;">
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 800; letter-spacing: 0.6px; line-height: 1.3;">DISTANCE</div>
                                                <div style="color: #ffffff; font-size: {sum_km_px}px; font-weight: 800; margin-top: 3px; line-height: 1.25;">{sum_km_str} <span style="font-size: 10px; color: #a4b0be;">KM</span></div>
                                            </td>
                                            <td style="width: 33%; text-align: center; padding: 0 4px; overflow-wrap: anywhere;">
                                                <div style="color: #a4b0be; font-size: 9px; font-weight: 800; letter-spacing: 0.6px; line-height: 1.3;">DAYS ACTIVE</div>
                                                <div style="color: #4ecca3; font-size: 16px; font-weight: 800; margin-top: 3px; line-height: 1.25;">{active_days}/7</div>
                                            </td>
                                        </tr>
                                    </table>
                                </div>

                                <div style="margin-top: 10px; padding-top: 10px; border-top: 1px solid rgba(255,255,255,0.1); font-size: 11px; color: #a4b0be; text-align: center; line-height: 1.5; overflow-wrap: anywhere;">
                                    Avg/Day: <strong style="color: #ffffff;">{avg_weekly_steps:,}</strong> ·
                                    Energy: <strong style="color: #ff6b35;">{total_walk_cal:,} CAL</strong> ·
                                    Weekly Left: <strong style="color: #ffffff;">{weekly_steps_left:,}</strong> ({weekly_progress_pct}%)
                                </div>
                            </div>

                            <div style="height: 1.5px; background-color: rgba(255, 255, 255, 0.15); margin: 14px 0;"></div>
                            <h4 style="color: #4ecca3; font-size: 12px; font-weight: 800; letter-spacing: 1px; margin: 0 0 12px 0; text-align: left; line-height: 1.3;">DAYWISE WALKING & METRICS</h4>

                            {daywise_cards_html}

                            <div style="text-align: center; margin-top: 20px;">
                                <a href="{login_url}" style="background-color: #4ecca3; color: #1a1a2e; padding: 13px 30px; text-decoration: none; border-radius: 12px; font-size: 14px; font-weight: bold; display: inline-block; box-shadow: 0 4px 12px rgba(78, 204, 163, 0.3); letter-spacing: 0.3px;">
                                    Open FitWisely
                                </a>
                            </div>
                        </div>
                        """
                    elif is_empty_user:
                        fitness_html = f"""
                        <div style="background-color: #16213e; padding: 26px 20px; border-radius: 22px; border: 1.5px solid rgba(255, 255, 255, 0.12); max-width: 460px; margin: 0 auto 20px auto; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; box-shadow: 0 10px 25px rgba(0,0,0,0.35); color: #ffffff; text-align: center;">
                            <div style="font-size: 40px; margin-bottom: 10px;">👋</div>
                            <h3 style="color: #ffffff; font-size: 18px; font-weight: 800; margin: 0 0 10px 0; letter-spacing: 0.2px; line-height: 1.3;">
                                Hi {user.name}, let's make this week count!
                            </h3>
                            <p style="color: #a4b0be; font-size: 13px; line-height: 1.6; margin: 0 0 18px 0;">
                                No walking steps or open tasks were recorded for {week_range_label}. Open the app to:
                            </p>
                            <div style="text-align: left; display: inline-block; margin: 0 auto 20px auto;">
                                <p style="color: #ffffff; font-size: 13px; margin: 0 0 10px 0; line-height: 1.4;">
                                    📝 <strong>Add a task</strong> to stay on track
                                </p>
                                <p style="color: #ffffff; font-size: 13px; margin: 0 0 10px 0; line-height: 1.4;">
                                    🚶 <strong>Walk</strong> to log your daily walking steps
                                </p>
                                <p style="color: #ffffff; font-size: 13px; margin: 0; line-height: 1.4;">
                                    🎯 <strong>Aim for</strong> {default_target:,} walking steps/day
                                </p>
                            </div>
                            <div style="text-align: center; margin-top: 10px;">
                                <a href="{login_url}" style="background-color: #4ecca3; color: #1a1a2e; padding: 13px 30px; text-decoration: none; border-radius: 12px; font-size: 14px; font-weight: bold; display: inline-block; box-shadow: 0 4px 12px rgba(78, 204, 163, 0.3); letter-spacing: 0.3px;">
                                    Open FitWisely
                                </a>
                            </div>
                        </div>
                        """
                    else:
                        fitness_html = f"""
                        <div style="background-color: #16213e; padding: 20px 16px; border-radius: 22px; border: 1.5px dashed rgba(255, 255, 255, 0.15); max-width: 460px; margin: 0 auto 20px auto; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; text-align: center; color: #a4b0be;">
                            <div style="font-size: 15px; color: #ffffff; font-weight: 800; margin-bottom: 12px; text-align: left; line-height: 1.3;">
                                📆 Weekly Walking Report ({week_range_label})
                            </div>
                            <p style="font-size: 13px; color: rgba(255,255,255,0.5); margin: 18px 0; line-height: 1.5;">
                                💤 No walking steps logged during this weekly period yet.
                            </p>
                            <div style="text-align: center; margin-top: 12px;">
                                <a href="{login_url}" style="background-color: rgba(255,255,255,0.08); color: #ffffff; padding: 10px 24px; text-decoration: none; border-radius: 10px; font-size: 13px; font-weight: bold; display: inline-block; border: 1px solid rgba(255,255,255,0.15);">
                                    Sync Steps Now
                                </a>
                            </div>
                        </div>
                        """

                    if is_empty_user:
                        task_content = ""
                    elif not tasks:
                        task_content = """
                        <div style="text-align: center; padding: 20px; border: 1px dashed #ddd; border-radius: 8px; font-family: Arial, sans-serif;">
                            🎉 Great job! No pending tasks. Keep it up!
                        </div>
                        """
                    else:
                        task_rows = ""
                        for task in tasks:
                            task_rows += f"""
                            <tr>
                                <td style="border:1px solid #ddd;padding:8px;">{task.title}</td>
                                <td style="border:1px solid #ddd;padding:8px;">{task.desc or 'No description'}</td>
                                <td style="border:1px solid #ddd;padding:8px;">{task.date_created.strftime('%Y-%m-%d')}</td>
                            </tr>
                            """

                        task_content = f"""
                        <h3 style="color: #333; font-family: Arial, sans-serif;">📋 Pending Tasks</h3>
                        <table style="border-collapse: collapse; width: 100%; font-family: Arial, sans-serif;">
                            <thead>
                                <tr style="background-color: #f2f2f2;">
                                    <th style="border:1px solid #ddd;padding:8px;text-align:left;">Title</th>
                                    <th style="border:1px solid #ddd;padding:8px;text-align:left;">Description</th>
                                    <th style="border:1px solid #ddd;padding:8px;text-align:left;">Date</th>
                                </tr>
                            </thead>
                            <tbody>{task_rows}</tbody>
                        </table>
                        <p style="font-family: Arial, sans-serif;"><strong>Total pending tasks:</strong> {len(tasks)}</p>
                        """

                    html_body = f"""
                    <div style="font-family: Arial, sans-serif; max-width: 600px; margin: auto; color: #333;">
                        <h2>Hello, {user.name}! 👋</h2>
                        <p>Here's your weekly progress report ({week_range_label}):</p>

                        {fitness_html}

                        {task_content}

                        <hr style="margin: 30px 0;">
                        <p style="font-size: 12px; color: #888; text-align: center;">
                            FitWisely — Your health & productivity partner 🚀
                        </p>
                    </div>
                    """

                    if is_empty_user:
                        subject = f"👋 Let's get moving this week ({week_start.strftime('%b %d')} – {week_end.strftime('%b %d')})"
                    else:
                        subject = f"📊 Weekly Progress - {week_start.strftime('%b %d')} – {week_end.strftime('%b %d')}"

                    msg = MIMEMultipart("alternative")
                    msg['From'] = f"FitWisely Progress <{sender_email}>"
                    msg['To'] = user.email
                    msg['Subject'] = subject
                    msg.attach(MIMEText(html_body, 'html', 'utf-8'))

                    server.send_message(msg)
                    sent_to.append({
                        "email": user.email,
                        "name": user.name,
                        "type": "nudge" if is_empty_user else "weekly_report",
                    })
                    print(f"✅ Weekly email sent to {user.email} ({'nudge' if is_empty_user else 'report'})")

                except Exception as e:
                    print(f"❌ Failed to send weekly report to {user.email}: {str(e)}")
                    failed.append({"email": user.email, "error": str(e)})
                    continue

            print(
                f"📧 Weekly Done — sent: {len(sent_to)} | skipped: {len(skipped)} "
                f"| failed: {len(failed)} | total users: {len(users)}"
            )
            return {
                "error": None,
                "total_users": len(users),
                "emails_sent": len(sent_to),
                "sent_to": sent_to,
                "skipped": skipped,
                "failed": failed,
            }

    except Exception as e:
        print(f"❌ Fatal error in send_weekly_progress_report: {str(e)}")
        return {
            "error": str(e),
            "total_users": 0,
            "emails_sent": 0,
            "sent_to": sent_to,
            "skipped": skipped,
            "failed": failed,
        }

# 🧪 Trigger emails instantly via browser or cronjob
import hmac
import os
from flask import jsonify

@app.route('/api/send-weekly-email/<secret_code>')
def send_weekly_email_by_path(secret_code):
    print("🚀 Cron/URL trigger: Executing weekly email sequence...")
    try:
        expected_secret = (os.getenv("REPORT_SECRET") or "").strip()
        provided_secret = (secret_code or "").strip()

        if not expected_secret:
            return jsonify({
                "status": "error",
                "message": "REPORT_SECRET is not set or accessible.",
            }), 500

        if not provided_secret or not hmac.compare_digest(provided_secret, expected_secret):
            return jsonify({
                "status": "error",
                "message": "Unauthorized.",
            }), 401

        result = send_weekly_progress_report()

        if result.get("error"):
            return jsonify({
                "status": "error",
                "message": result["error"],
                "summary": result,
            }), 500

        return jsonify({
            "status": "success" if result["emails_sent"] > 0 else "info",
            "message": (
                f"Sent {result['emails_sent']} report(s) out of "
                f"{result['total_users']} user(s)."
            ),
            "summary": {
                "total_users": result["total_users"],
                "emails_sent": result["emails_sent"],
                "skipped_count": len(result["skipped"]),
                "failed_count": len(result["failed"]),
                "sent_to": result["sent_to"],
                "skipped": result["skipped"],
                "failed": result["failed"],
            },
        }), 200

    except Exception as err:
        return jsonify({
            "status": "error",
            "message": f"Direct execution crash: {str(err)}",
        }), 500

# ======================
# PUSH NOTIFICATION SENDER
# ======================
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"

def send_expo_push(tokens, title, body, data_payload=None, collapse_id=None):
    """
    Send a push notification to one or more Expo push tokens.
    Returns True if at least one device was accepted by Expo.
    """
    if not tokens:
        return False

    if isinstance(tokens, str):
        tokens = [tokens]

    # de-dupe, keep order, valid tokens only
    valid = [t for t in dict.fromkeys(tokens)
             if t and t.startswith(("ExponentPushToken", "ExpoPushToken"))]
    if not valid:
        return False

    any_ok = False
    for i in range(0, len(valid), 100):          # Expo max 100 per request
        chunk = valid[i:i + 100]
        messages = []
        for t in chunk:
            msg = {
                "to": t,
                "sound": "default",
                "title": title,
                "body": body,
                "data": data_payload or {"screen": "steps"},
                "priority": "high",
                "channelId": "default-v2",
            }
            if collapse_id:                       # only add when provided
                msg["collapseId"] = collapse_id
            messages.append(msg)

        try:
            r = requests.post(
                EXPO_PUSH_URL,
                json=messages,
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                timeout=10,
            )
            if r.status_code != 200:
                print(f"❌ Expo push error {r.status_code}: {r.text}")
                continue

            tickets = r.json().get("data", [])
            dead = []
            for token, ticket in zip(chunk, tickets):
                if ticket.get("status") == "ok":
                    any_ok = True
                else:
                    err = (ticket.get("details") or {}).get("error")
                    print(f"❌ Push failed for {token[:25]}…: {err or ticket.get('message')}")
                    if err == "DeviceNotRegistered":
                        dead.append(token)

            if dead:
                PushToken.query.filter(PushToken.token.in_(dead)).delete(
                    synchronize_session=False
                )
                db.session.commit()

            print(f"✅ Push batch: {len(chunk)} sent, {len(dead)} dead removed")
        except Exception as e:
            db.session.rollback()
            print(f"❌ Push send exception: {e}")

    return any_ok

def build_step_message(current, target):
    """Build a clear, professional, and highly engaging message for every 5%."""
    if target <= 0:
        return ("🎯 Daily Step Target", "Target step goal is not set.")

    remaining = max(0, target - current)
    percent = min(100, int((current / target) * 100))

    # ✅ Generate a clean visual progress bar (10 blocks)
    filled_blocks = int(percent / 10)
    bar = "▰" * filled_blocks + "▱" * (10 - filled_blocks)
    progress_line = f"[{bar}] {percent}%"

    # Helper to keep format consistent
    def format_body(action_text):
        return (
            f"{progress_line}\n"
            f"{action_text} You've logged {current:,} steps. "
            f"Only {remaining:,} left to hit your {target:,} target."
        )

    # 1. Starting / Zero steps
    if current == 0 or percent < 1:
        return (
            "📍 Ready to begin",
            f"{progress_line}\n"
            f"Lace up and take your first steps toward a {target:,} target!"
        )

    # 2. 1% - 4%
    if percent < 5:
        return ("🌿 Great start", format_body("Keep the momentum going!"))

    # 3. 5% - 9%
    if percent < 10:
        return ("🐣 First 5% down", format_body("You're building a habit—push forward!"))

    # 4. 10% - 14%
    if percent < 15:
        return ("🚶 Finding your stride", format_body("Maintain this steady pace!"))

    # 5. 15% - 19%
    if percent < 20:
        return ("⚡ Picking up speed", format_body("Accelerate your efforts!"))

    # 6. 20% - 24%
    if percent < 25:
        return ("📈 Gaining ground", format_body("Don't stop now—keep pushing!"))

    # 7. 25% - 29%
    if percent < 30:
        return ("⛅ Quarter mark", format_body("Stay focused and drive forward!"))

    # 8. 30% - 34%
    if percent < 35:
        return ("🔥 Warming up", format_body("Your body is finding its flow!"))

    # 9. 35% - 39%
    if percent < 40:
        return ("🏃 In the zone", format_body("Keep this incredible rhythm!"))

    # 10. 40% - 44%
    if percent < 45:
        return ("💪 Strong progress", format_body("Power through the next stretch!"))

    # 11. 45% - 49%
    if percent < 50:
        return ("🎯 Almost halfway", format_body("Eyes on the prize—dig deep!"))

    # 12. 50% - 54%
    if percent < 55:
        return ("🔆 Halfway there", format_body("You've conquered the peak—finish strong!"))

    # 13. 55% - 59%
    if percent < 60:
        return ("🏅 Over the hump", format_body("Double down on your effort!"))

    # 14. 60% - 64%
    if percent < 65:
        return ("👊 More than half", format_body("Build your endurance—keep moving!"))

    # 15. 65% - 69%
    if percent < 70:
        return ("🚀 Cruising", format_body("Don't look back—drive it home!"))

    # 16. 70% - 74%
    if percent < 75:
        return ("🦅 Soaring high", format_body("Make every single step count!"))

    # 17. 75% - 79%
    if percent < 80:
        return ("🌟 Home stretch", format_body("Push to your absolute limit!"))

    # 18. 80% - 84%
    if percent < 85:
        return ("🔥 On fire", format_body("Visualize the finish line—sprint!"))

    # 19. 85% - 89%
    if percent < 90:
        return ("🥇 Going for gold", format_body("Give it everything you've got!"))

    # 20. 90% - 94%
    if percent < 95:
        return ("⚡ Final countdown", format_body("You're so close—empty the tank!"))

    # 21. 95% - 99%
    if percent < 100:
        return ("🏁 Finish line ahead", format_body("Leave nothing behind—secure the win!"))

    # 22. Goal Achieved / Exceeded (100%+)
    extra = current - target
    exceeded_text = f" (+{extra:,} extra)" if extra > 0 else ""

    return (
        "👑 Goal achieved!",
        f"{progress_line}\n"
        f"Target secured! You hit {current:,} steps today{exceeded_text}, conquering your {target:,} target."
    )

# ======================
# 2-HOUR PUSH SCHEDULER
# ======================
import time # Make sure to add this at the top of your file if it's not there

def send_periodic_step_pushes():
    with app.app_context():
        start_time = time.time() # ⏱️ Start the timer
        now_ist = datetime.now(IST)

        # Only run between 4 AM and 12 PM
        if not (4 <= now_ist.hour <= 23):
            print(f"⏸ Outside active window (hour={now_ist.hour}). No pushes sent.")
            return "Message: Outside active window."

        today = now_ist.date()
        sent_count = 0
        all_messages = [] # Collect all messages here
        email_mapping = {} # ✅ Track which message belongs to which email

        users = User.query.all()
        for user in users:
            token_row = PushToken.query.filter_by(user_id=user.id).first()
            if not token_row or not token_row.token.startswith("ExponentPushToken"):
                continue

            log = StepLog.query.filter_by(user_id=user.id, date=today).first()
            current = 0
            if log:
                current = (log.walking_steps or 0) + (log.treadmill_steps or 0)

            target = user.target_steps or 5000
            title, body = build_step_message(current, target)

            # ✅ Get user email (Assuming your User model has an 'email' column)
            user_email = getattr(user, 'email', f"User_ID_{user.id}")

            # ✅ Add to the list
            all_messages.append({
                "to": token_row.token,
                "sound": "default",
                "title": title,
                "body": body,
                "data": {"screen": "steps"},
                "priority": "high",
                "channelId": "default-v2",
            })

            # ✅ Map the token to the email so we know who succeeded
            email_mapping[token_row.token] = user_email

        successful_emails = [] # List to store emails of successful sends

        # ✅ Now send them in batches of 100
        if all_messages:
            for i in range(0, len(all_messages), 100):
                batch = all_messages[i:i + 100]
                try:
                    r = requests.post(
                        EXPO_PUSH_URL,
                        json=batch,
                        headers={"Accept": "application/json", "Content-Type": "application/json"},
                        timeout=10,
                    )
                    if r.status_code == 200:
                        sent_count += len(batch)
                        # ✅ If the batch succeeds, add all those emails to the success list
                        for msg in batch:
                            token = msg["to"]
                            if token in email_mapping:
                                successful_emails.append(email_mapping[token])
                    else:
                        print(f"❌ Expo push error {r.status_code}: {r.text}")
                except Exception as e:
                    print(f"❌ Push send exception: {e}")

        # ⏱️ Calculate total time taken
        end_time = time.time()
        time_taken = round(end_time - start_time, 2)

        # ✅ Prepare the final response
        response_message = f"Sent {sent_count} reminders at {now_ist.strftime('%Y-%m-%d %H:%M')} in {time_taken} seconds."

        if successful_emails:
            # Join emails with commas. (If you have 100s of users, this might make the cron-job.org response very long)
            response_message += f" | Emails: {', '.join(successful_emails)}"
        else:
            response_message += " | No emails sent."

        print(f"📲 {response_message}")
        return response_message

@app.route('/api/send-step-push/<secret>')
def send_step_push_now(secret):
    expected = app.config.get('SCHEDULER_SECRET') or ''

    # ✅ Safe debug logging
    print("🔐 Auth check:")
    print(f"   provided = '{secret[:10]}...' (len={len(secret)})")
    print(f"   expected = '{expected[:10]}...' (len={len(expected)})")
    print(f"   match    = {secret == expected}")

    if not expected or secret != expected:
        print(f"❌ Unauthorized attempt from {request.remote_addr}")
        abort(403)

    print("🚀 Manual trigger: sending step pushes...")
    try:
        sent_notifications = send_periodic_step_pushes()
        return jsonify({
            "status": "success",
            "message": sent_notifications
        }), 200
    except Exception as e:
        import traceback
        traceback.print_exc()
        print(f"❌ Manual push trigger failed: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

def initialize_database():
    with app.app_context():
        # Create newly added tables when the WSGI app starts in production.
        db.create_all()
        print("✅ Database initialized successfully")


# PythonAnywhere loads this module through WSGI instead of __main__.
# Run the idempotent table creation there as well so new sync tables exist
# before the first mobile synchronization request.
initialize_database()

if __name__ == '__main__':
    # 0.0.0.0 is critical for the Android emulator to find your laptop
    debug_mode = os.getenv('DEBUG', 'False').lower() == 'true'

    app.run(host='0.0.0.0', port=5000, debug=debug_mode)