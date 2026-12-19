from __future__ import annotations

import json
import hashlib
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Iterator

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
DB_PATH = Path(os.getenv("LEARNING_DB_PATH", str(DATA_DIR / "tutorflow.sqlite")))
_schema_lock = Lock()
_initialized_db = None
DEFAULT_USER_ID = "demo-default"
DEFAULT_COURSES = [
    ("course-c-programming", "C Programming", "Pointers, arrays, functions, memory basics", "Pointers in C"),
    ("course-electric-circuits", "Electric Circuits", "Ohm's law, KVL, KCL, nodal and mesh analysis", "Ohm's law"),
    ("course-calculus-ii", "Calculus II", "Integration techniques and applications", "Integration by parts"),
]


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db() -> None:
    global _initialized_db
    try:
        identity = (DB_PATH, DB_PATH.stat().st_ino)
    except FileNotFoundError:
        identity = None
    if identity is not None and _initialized_db == identity:
        return
    with _schema_lock:
        if identity is None or _initialized_db != identity:
            _initialize_schema()
            _initialized_db = (DB_PATH, DB_PATH.stat().st_ino)


def _initialize_schema() -> None:
    with _connect() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                google_sub TEXT UNIQUE,
                email TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL DEFAULT 'Student',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS learner_profiles (
                user_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL DEFAULT '',
                explanation_style TEXT NOT NULL DEFAULT 'step_by_step',
                preferred_language TEXT NOT NULL DEFAULT 'vi',
                daily_minutes INTEGER NOT NULL DEFAULT 45,
                study_days TEXT NOT NULL DEFAULT 'weekdays',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS courses (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                default_topic TEXT NOT NULL DEFAULT 'General review',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS chat_sessions (
                id TEXT PRIMARY KEY,
                course TEXT NOT NULL,
                topic TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(session_id) REFERENCES chat_sessions(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS quiz_attempts (
                id TEXT PRIMARY KEY,
                course TEXT NOT NULL,
                topic TEXT NOT NULL,
                question_json TEXT NOT NULL,
                answer TEXT NOT NULL,
                result_json TEXT NOT NULL,
                correct INTEGER NOT NULL,
                score REAL NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS topic_mastery (
                user_id TEXT NOT NULL DEFAULT 'demo-default',
                course TEXT NOT NULL,
                topic TEXT NOT NULL,
                mastery INTEGER NOT NULL,
                confidence REAL NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                correct_streak INTEGER NOT NULL DEFAULT 0,
                misconceptions_json TEXT NOT NULL DEFAULT '[]',
                last_practiced TEXT,
                next_review TEXT,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                course_id TEXT,
                PRIMARY KEY(user_id, course, topic),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS calendar_events (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL DEFAULT 'demo-default',
                course TEXT NOT NULL,
                topic TEXT NOT NULL,
                title TEXT NOT NULL,
                event_type TEXT NOT NULL,
                due_date TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'Personal calendar',
                google_event_id TEXT,
                calendar_id TEXT NOT NULL DEFAULT 'primary',
                start_at TEXT,
                end_at TEXT,
                timezone TEXT,
                status TEXT NOT NULL DEFAULT 'confirmed',
                etag TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                course_id TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS google_calendar_credentials (
                user_id TEXT PRIMARY KEY,
                token_json TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS google_oauth_states (
                state_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                redirect_uri TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS google_calendar_sync (
                user_id TEXT NOT NULL,
                calendar_id TEXT NOT NULL DEFAULT 'primary',
                sync_token TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, calendar_id),
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            );
            """
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO users (id, email, name)
            VALUES (?, 'demo@tutorflow.local', 'Demo student')
            """,
            (DEFAULT_USER_ID,),
        )
        connection.execute(
            "INSERT OR IGNORE INTO learner_profiles (user_id) VALUES (?)",
            (DEFAULT_USER_ID,),
        )
        for course_id, name, description, default_topic in DEFAULT_COURSES:
            connection.execute(
                """
                INSERT OR IGNORE INTO courses (id, name, description, default_topic)
                VALUES (?, ?, ?, ?)
                """,
                (course_id, name, description, default_topic),
            )

        _ensure_column(connection, "chat_sessions", "course_id", "TEXT")
        _ensure_column(connection, "chat_sessions", "user_id", f"TEXT NOT NULL DEFAULT '{DEFAULT_USER_ID}'")
        _ensure_column(connection, "quiz_attempts", "course_id", "TEXT")
        _ensure_column(connection, "quiz_attempts", "user_id", f"TEXT NOT NULL DEFAULT '{DEFAULT_USER_ID}'")
        _migrate_topic_mastery(connection)
        _ensure_column(connection, "calendar_events", "course_id", "TEXT")
        _ensure_column(connection, "calendar_events", "user_id", f"TEXT NOT NULL DEFAULT '{DEFAULT_USER_ID}'")
        _ensure_column(connection, "calendar_events", "google_event_id", "TEXT")
        _ensure_column(connection, "calendar_events", "calendar_id", "TEXT NOT NULL DEFAULT 'primary'")
        _ensure_column(connection, "calendar_events", "start_at", "TEXT")
        _ensure_column(connection, "calendar_events", "end_at", "TEXT")
        _ensure_column(connection, "calendar_events", "timezone", "TEXT")
        _ensure_column(connection, "calendar_events", "status", "TEXT NOT NULL DEFAULT 'confirmed'")
        _ensure_column(connection, "calendar_events", "etag", "TEXT")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_calendar_google_event
            ON calendar_events(user_id, calendar_id, google_event_id)
            WHERE google_event_id IS NOT NULL AND google_event_id <> ''
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_chat_sessions_user ON chat_sessions(user_id, updated_at)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_quiz_attempts_user ON quiz_attempts(user_id, created_at)"
        )


def _ensure_column(connection: sqlite3.Connection, table_name: str, column_name: str, definition: str) -> None:
    columns = {
        row["name"]
        for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name not in columns:
        connection.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")


def _migrate_topic_mastery(connection: sqlite3.Connection) -> None:
    columns = connection.execute("PRAGMA table_info(topic_mastery)").fetchall()
    names = {row["name"] for row in columns}
    primary_key = [row["name"] for row in sorted(columns, key=lambda row: row["pk"]) if row["pk"]]
    if "user_id" in names and primary_key == ["user_id", "course", "topic"]:
        return

    connection.execute("ALTER TABLE topic_mastery RENAME TO topic_mastery_legacy")
    connection.execute(
        """
        CREATE TABLE topic_mastery (
            user_id TEXT NOT NULL DEFAULT 'demo-default',
            course TEXT NOT NULL,
            topic TEXT NOT NULL,
            mastery INTEGER NOT NULL,
            confidence REAL NOT NULL DEFAULT 0,
            attempts INTEGER NOT NULL DEFAULT 0,
            correct_streak INTEGER NOT NULL DEFAULT 0,
            misconceptions_json TEXT NOT NULL DEFAULT '[]',
            last_practiced TEXT,
            next_review TEXT,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            course_id TEXT,
            PRIMARY KEY(user_id, course, topic),
            FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
        )
        """
    )
    legacy_columns = {row["name"] for row in connection.execute("PRAGMA table_info(topic_mastery_legacy)")}
    course_id_expression = "course_id" if "course_id" in legacy_columns else "NULL"
    connection.execute(
        f"""
        INSERT INTO topic_mastery
        (user_id, course, topic, mastery, updated_at, course_id)
        SELECT ?, course, topic, mastery, updated_at, {course_id_expression}
        FROM topic_mastery_legacy
        """,
        (DEFAULT_USER_ID,),
    )
    connection.execute("DROP TABLE topic_mastery_legacy")


def _row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _slug(value: str) -> str:
    normalized = value.lower().strip()
    normalized = "".join(char if char.isalnum() else "-" for char in normalized)
    normalized = "-".join(part for part in normalized.split("-") if part)
    return normalized[:44] or "course"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ensure_user(user_id: str = DEFAULT_USER_ID, email: str = "", name: str = "") -> dict:
    init_db()
    normalized_id = user_id.strip() or DEFAULT_USER_ID
    provided_name = name.strip()
    with _connect() as connection:
        existing = connection.execute(
            """SELECT u.id, u.email, u.name, u.created_at, u.updated_at
               FROM users u JOIN learner_profiles p ON p.user_id = u.id WHERE u.id = ?""",
            (normalized_id,),
        ).fetchone()
        if existing and (not email.strip() or email.strip() == existing["email"]) and (
            not provided_name or provided_name == existing["name"]
        ):
            return _row_to_dict(existing)
        connection.execute(
            """
            INSERT INTO users (id, email, name)
            VALUES (?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                email = CASE WHEN excluded.email <> '' THEN excluded.email ELSE users.email END,
                name = CASE WHEN ? <> '' THEN ? ELSE users.name END,
                updated_at = CURRENT_TIMESTAMP
            """,
            (normalized_id, email.strip(), provided_name or "Student", provided_name, provided_name),
        )
        connection.execute(
            "INSERT OR IGNORE INTO learner_profiles (user_id) VALUES (?)",
            (normalized_id,),
        )
        row = connection.execute(
            "SELECT id, email, name, created_at, updated_at FROM users WHERE id = ?",
            (normalized_id,),
        ).fetchone()
    return _row_to_dict(row)


def upsert_google_user(google_sub: str, email: str, name: str) -> dict:
    init_db()
    subject = google_sub.strip()
    if not subject:
        raise ValueError("Google subject is required")
    user_id = f"google-{hashlib.sha256(subject.encode('utf-8')).hexdigest()[:24]}"
    with _connect() as connection:
        existing = connection.execute(
            "SELECT id FROM users WHERE google_sub = ?",
            (subject,),
        ).fetchone()
        if existing:
            user_id = existing["id"]
        connection.execute(
            """
            INSERT INTO users (id, google_sub, email, name)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                google_sub = excluded.google_sub,
                email = excluded.email,
                name = excluded.name,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, subject, email.strip(), name.strip() or email.strip() or "Student"),
        )
        connection.execute(
            "INSERT OR IGNORE INTO learner_profiles (user_id) VALUES (?)",
            (user_id,),
        )
        row = connection.execute(
            "SELECT id, email, name, created_at, updated_at FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return _row_to_dict(row)


def create_auth_session(user_id: str, lifetime_hours: int = 168) -> str:
    ensure_user(user_id)
    token = secrets.token_urlsafe(40)
    expires_at = (_utc_now() + timedelta(hours=lifetime_hours)).isoformat()
    with _connect() as connection:
        connection.execute(
            "DELETE FROM auth_sessions WHERE expires_at <= ?",
            (_utc_now().isoformat(),),
        )
        connection.execute(
            "INSERT INTO auth_sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
            (_token_hash(token), user_id, expires_at),
        )
    return token


def get_user_by_session(token: str) -> dict | None:
    if not token:
        return None
    init_db()
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT users.id, users.email, users.name, auth_sessions.expires_at
            FROM auth_sessions
            JOIN users ON users.id = auth_sessions.user_id
            WHERE auth_sessions.token_hash = ? AND auth_sessions.expires_at > ?
            """,
            (_token_hash(token), _utc_now().isoformat()),
        ).fetchone()
    return _row_to_dict(row) if row else None


def delete_auth_session(token: str) -> None:
    if not token:
        return
    init_db()
    with _connect() as connection:
        connection.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (_token_hash(token),))


def get_learner_profile(user_id: str = DEFAULT_USER_ID) -> dict:
    ensure_user(user_id)
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT user_id, goal, explanation_style, preferred_language,
                   daily_minutes, study_days, created_at, updated_at
            FROM learner_profiles WHERE user_id = ?
            """,
            (user_id,),
        ).fetchone()
    return _row_to_dict(row)


def update_learner_profile(
    user_id: str,
    goal: str,
    explanation_style: str,
    preferred_language: str,
    daily_minutes: int,
    study_days: str,
) -> dict:
    ensure_user(user_id)
    allowed_styles = {"step_by_step", "concise", "example_first", "socratic"}
    allowed_days = {"weekdays", "daily", "weekends"}
    style = explanation_style if explanation_style in allowed_styles else "step_by_step"
    days = study_days if study_days in allowed_days else "weekdays"
    minutes = max(15, min(240, int(daily_minutes)))
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO learner_profiles
            (user_id, goal, explanation_style, preferred_language, daily_minutes, study_days)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                goal = excluded.goal,
                explanation_style = excluded.explanation_style,
                preferred_language = excluded.preferred_language,
                daily_minutes = excluded.daily_minutes,
                study_days = excluded.study_days,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, goal.strip()[:240], style, preferred_language.strip()[:12] or "vi", minutes, days),
        )
    return get_learner_profile(user_id)


def save_google_oauth_state(user_id: str, state: str, redirect_uri: str, lifetime_minutes: int = 10) -> None:
    ensure_user(user_id)
    expires_at = (_utc_now() + timedelta(minutes=lifetime_minutes)).isoformat()
    with _connect() as connection:
        connection.execute("DELETE FROM google_oauth_states WHERE expires_at <= ?", (_utc_now().isoformat(),))
        connection.execute(
            """
            INSERT INTO google_oauth_states (state_hash, user_id, redirect_uri, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (_token_hash(state), user_id, redirect_uri, expires_at),
        )


def consume_google_oauth_state(state: str) -> dict | None:
    if not state:
        return None
    init_db()
    state_hash = _token_hash(state)
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT user_id, redirect_uri, expires_at
            FROM google_oauth_states
            WHERE state_hash = ? AND expires_at > ?
            """,
            (state_hash, _utc_now().isoformat()),
        ).fetchone()
        connection.execute("DELETE FROM google_oauth_states WHERE state_hash = ?", (state_hash,))
    return _row_to_dict(row) if row else None


def save_google_calendar_token(user_id: str, token: dict) -> None:
    ensure_user(user_id)
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO google_calendar_credentials (user_id, token_json)
            VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                token_json = excluded.token_json,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, _json(token)),
        )


def get_google_calendar_token(user_id: str) -> dict | None:
    init_db()
    with _connect() as connection:
        row = connection.execute(
            "SELECT token_json FROM google_calendar_credentials WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if not row:
        return None
    try:
        return json.loads(row["token_json"])
    except json.JSONDecodeError:
        return None


def delete_google_calendar_token(user_id: str) -> None:
    init_db()
    with _connect() as connection:
        connection.execute("DELETE FROM google_calendar_credentials WHERE user_id = ?", (user_id,))
        connection.execute("DELETE FROM google_calendar_sync WHERE user_id = ?", (user_id,))


def get_google_sync_token(user_id: str, calendar_id: str = "primary") -> str:
    init_db()
    with _connect() as connection:
        row = connection.execute(
            "SELECT sync_token FROM google_calendar_sync WHERE user_id = ? AND calendar_id = ?",
            (user_id, calendar_id),
        ).fetchone()
    return row["sync_token"] if row else ""


def save_google_sync_token(user_id: str, sync_token: str, calendar_id: str = "primary") -> None:
    ensure_user(user_id)
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO google_calendar_sync (user_id, calendar_id, sync_token)
            VALUES (?, ?, ?)
            ON CONFLICT(user_id, calendar_id) DO UPDATE SET
                sync_token = excluded.sync_token,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, calendar_id, sync_token),
        )


def list_courses() -> list[dict]:
    init_db()
    with _connect() as connection:
        rows = connection.execute(
            """
            SELECT id, name, description, default_topic, created_at, updated_at
            FROM courses
            ORDER BY created_at ASC, name ASC
            """
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def create_course(name: str, description: str = "", default_topic: str = "General review") -> dict:
    init_db()
    name = name.strip()
    if not name:
        raise ValueError("Course name is required")
    course_id = f"course-{_slug(name)}-{uuid.uuid4().hex[:6]}"
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO courses (id, name, description, default_topic)
            VALUES (?, ?, ?, ?)
            """,
            (
                course_id,
                name,
                description.strip(),
                default_topic.strip() or "General review",
            ),
        )
        row = connection.execute(
            "SELECT id, name, description, default_topic, created_at, updated_at FROM courses WHERE id = ?",
            (course_id,),
        ).fetchone()
    return _row_to_dict(row)


def get_course(course_id: str | None = None, name: str | None = None) -> dict | None:
    init_db()
    with _connect() as connection:
        if course_id:
            row = connection.execute(
                "SELECT id, name, description, default_topic, created_at, updated_at FROM courses WHERE id = ?",
                (course_id,),
            ).fetchone()
            if row:
                return _row_to_dict(row)
        if name:
            row = connection.execute(
                "SELECT id, name, description, default_topic, created_at, updated_at FROM courses WHERE name = ?",
                (name,),
            ).fetchone()
            if row:
                return _row_to_dict(row)
    return None


def upsert_chat_session(
    session_id: str | None,
    course: str,
    topic: str,
    first_message: str,
    course_id: str | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> str:
    ensure_user(user_id)
    title = first_message.strip().replace("\n", " ")[:80] or topic or "New chat"

    with _connect() as connection:
        if session_id:
            existing = connection.execute(
                "SELECT id FROM chat_sessions WHERE id = ? AND user_id = ?",
                (session_id, user_id),
            ).fetchone()
            if existing:
                connection.execute(
                    """
                    UPDATE chat_sessions
                    SET course = ?, topic = ?, course_id = COALESCE(?, course_id), updated_at = CURRENT_TIMESTAMP
                    WHERE id = ? AND user_id = ?
                    """,
                    (course, topic, course_id, session_id, user_id),
                )
                return session_id

        new_id = uuid.uuid4().hex
        connection.execute(
            """
            INSERT INTO chat_sessions (id, course, topic, title, course_id, user_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (new_id, course, topic, title, course_id, user_id),
        )
        return new_id


def add_chat_message(
    session_id: str,
    role: str,
    content: str,
    metadata: dict | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> dict:
    ensure_user(user_id)
    message_id = uuid.uuid4().hex
    with _connect() as connection:
        session = connection.execute(
            "SELECT id FROM chat_sessions WHERE id = ? AND user_id = ?",
            (session_id, user_id),
        ).fetchone()
        if not session:
            raise ValueError("Chat session does not belong to the current learner")
        connection.execute(
            """
            INSERT INTO chat_messages (id, session_id, role, content, metadata_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (message_id, session_id, role, content, _json(metadata or {})),
        )
        connection.execute(
            "UPDATE chat_sessions SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (session_id,),
        )
        row = connection.execute(
            "SELECT * FROM chat_messages WHERE id = ?",
            (message_id,),
        ).fetchone()
    return _row_to_dict(row)


def list_chat_sessions(
    limit: int = 30,
    course: str | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> list[dict]:
    ensure_user(user_id)
    with _connect() as connection:
        if course:
            rows = connection.execute(
                """
                SELECT id, course, topic, title, created_at, updated_at, course_id
                FROM chat_sessions
                WHERE course = ? AND user_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (course, user_id, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT id, course, topic, title, created_at, updated_at, course_id
                FROM chat_sessions
                WHERE user_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_chat_messages(session_id: str, user_id: str = DEFAULT_USER_ID) -> list[dict]:
    ensure_user(user_id)
    with _connect() as connection:
        rows = connection.execute(
            """
            SELECT chat_messages.id, chat_messages.session_id, chat_messages.role,
                   chat_messages.content, chat_messages.metadata_json,
                   chat_messages.created_at
            FROM chat_messages
            JOIN chat_sessions ON chat_sessions.id = chat_messages.session_id
            WHERE chat_messages.session_id = ? AND chat_sessions.user_id = ?
            ORDER BY chat_messages.created_at ASC
            """,
            (session_id, user_id),
        ).fetchall()

    messages = []
    for row in rows:
        message = _row_to_dict(row)
        try:
            message["metadata"] = json.loads(message.pop("metadata_json") or "{}")
        except json.JSONDecodeError:
            message["metadata"] = {}
        messages.append(message)
    return messages


def get_topic_mastery_record(
    course: str,
    topic: str,
    default: int = 46,
    user_id: str = DEFAULT_USER_ID,
) -> dict:
    ensure_user(user_id)
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT user_id, course, topic, mastery, confidence, attempts, correct_streak,
                   misconceptions_json, last_practiced, next_review, updated_at, course_id
            FROM topic_mastery
            WHERE user_id = ? AND course = ? AND topic = ?
            """,
            (user_id, course, topic),
        ).fetchone()
    if not row:
        return {
            "user_id": user_id,
            "course": course,
            "topic": topic,
            "mastery": default,
            "confidence": 0.0,
            "attempts": 0,
            "correct_streak": 0,
            "misconceptions": [],
            "last_practiced": None,
            "next_review": None,
            "course_id": None,
        }
    result = _row_to_dict(row)
    try:
        result["misconceptions"] = json.loads(result.pop("misconceptions_json") or "[]")
    except json.JSONDecodeError:
        result["misconceptions"] = []
    return result


def get_topic_mastery(
    course: str,
    topic: str,
    default: int = 46,
    user_id: str = DEFAULT_USER_ID,
) -> int:
    return int(get_topic_mastery_record(course, topic, default, user_id)["mastery"])


def update_topic_mastery(
    course: str,
    topic: str,
    mastery: int,
    user_id: str = DEFAULT_USER_ID,
    *,
    confidence: float | None = None,
    attempts: int | None = None,
    correct_streak: int | None = None,
    misconceptions: list[str] | None = None,
    last_practiced: str | None = None,
    next_review: str | None = None,
    course_id: str | None = None,
) -> int:
    ensure_user(user_id)
    mastery = max(0, min(100, int(mastery)))
    current = get_topic_mastery_record(course, topic, mastery, user_id)
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO topic_mastery
            (user_id, course, topic, mastery, confidence, attempts, correct_streak,
             misconceptions_json, last_practiced, next_review, course_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, course, topic) DO UPDATE SET
                mastery = excluded.mastery,
                confidence = excluded.confidence,
                attempts = excluded.attempts,
                correct_streak = excluded.correct_streak,
                misconceptions_json = excluded.misconceptions_json,
                last_practiced = excluded.last_practiced,
                next_review = excluded.next_review,
                course_id = COALESCE(excluded.course_id, topic_mastery.course_id),
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                user_id,
                course,
                topic,
                mastery,
                max(0.0, min(1.0, float(confidence if confidence is not None else current["confidence"]))),
                max(0, int(attempts if attempts is not None else current["attempts"])),
                max(0, int(correct_streak if correct_streak is not None else current["correct_streak"])),
                _json(misconceptions if misconceptions is not None else current["misconceptions"]),
                last_practiced if last_practiced is not None else current["last_practiced"],
                next_review if next_review is not None else current["next_review"],
                course_id,
            ),
        )
    return mastery


def list_topic_mastery(
    limit: int = 100,
    course: str | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> list[dict]:
    init_db()
    with _connect() as connection:
        if course:
            rows = connection.execute(
                """
                SELECT course, topic, mastery, confidence, attempts, correct_streak,
                       misconceptions_json, last_practiced, next_review, updated_at, course_id
                FROM topic_mastery
                WHERE user_id = ? AND course = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (user_id, course, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT course, topic, mastery, confidence, attempts, correct_streak,
                       misconceptions_json, last_practiced, next_review, updated_at, course_id
                FROM topic_mastery
                WHERE user_id = ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
    results = []
    for row in rows:
        result = _row_to_dict(row)
        try:
            result["misconceptions"] = json.loads(result.pop("misconceptions_json") or "[]")
        except json.JSONDecodeError:
            result["misconceptions"] = []
        results.append(result)
    return results


def save_quiz_attempt(
    course: str,
    topic: str,
    question: dict,
    answer: str,
    result: dict,
    course_id: str | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> dict:
    ensure_user(user_id)
    attempt_id = uuid.uuid4().hex
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO quiz_attempts
            (id, course, topic, question_json, answer, result_json, correct, score, course_id, user_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                attempt_id,
                course,
                topic,
                _json(question),
                answer,
                _json(result),
                1 if result.get("correct") else 0,
                float(result.get("score") or 0),
                course_id,
                user_id,
            ),
        )
        row = connection.execute(
            "SELECT id, course, topic, correct, score, created_at FROM quiz_attempts WHERE id = ?",
            (attempt_id,),
        ).fetchone()
    return _row_to_dict(row)


def list_quiz_attempts(
    limit: int = 30,
    course: str | None = None,
    user_id: str = DEFAULT_USER_ID,
) -> list[dict]:
    init_db()
    with _connect() as connection:
        if course:
            rows = connection.execute(
                """
                SELECT id, course, topic, correct, score, created_at, course_id
                FROM quiz_attempts
                WHERE user_id = ? AND course = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (user_id, course, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT id, course, topic, correct, score, created_at, course_id
                FROM quiz_attempts
                WHERE user_id = ?
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
    return [_row_to_dict(row) for row in rows]


def save_calendar_event(
    course: str,
    topic: str,
    title: str,
    event_type: str,
    due_date: str,
    source: str = "Personal calendar",
    course_id: str | None = None,
    user_id: str = DEFAULT_USER_ID,
    google_event_id: str | None = None,
    calendar_id: str = "primary",
    start_at: str | None = None,
    end_at: str | None = None,
    event_timezone: str | None = None,
    status: str = "confirmed",
    etag: str | None = None,
) -> dict:
    ensure_user(user_id)
    event_id = uuid.uuid4().hex
    with _connect() as connection:
        existing = None
        if google_event_id:
            existing = connection.execute(
                """
                SELECT id FROM calendar_events
                WHERE user_id = ? AND calendar_id = ? AND google_event_id = ?
                """,
                (user_id, calendar_id, google_event_id),
            ).fetchone()
        values = (
            course.strip() or "Current course",
            topic.strip() or "General review",
            title.strip() or "Study event",
            event_type.strip() or "assignment",
            due_date.strip(),
            source.strip() or "Personal calendar",
            course_id,
            google_event_id,
            calendar_id or "primary",
            start_at,
            end_at,
            event_timezone,
            status or "confirmed",
            etag,
        )
        if existing:
            event_id = existing["id"]
            connection.execute(
                """
                UPDATE calendar_events SET
                    course = ?, topic = ?, title = ?, event_type = ?, due_date = ?,
                    source = ?, course_id = COALESCE(?, course_id), google_event_id = ?,
                    calendar_id = ?, start_at = ?, end_at = ?, timezone = ?, status = ?,
                    etag = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ?
                """,
                (*values, event_id, user_id),
            )
        else:
            connection.execute(
                """
                INSERT INTO calendar_events
                (id, user_id, course, topic, title, event_type, due_date, source,
                 course_id, google_event_id, calendar_id, start_at, end_at, timezone,
                 status, etag)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (event_id, user_id, *values),
            )
        row = connection.execute(
            """
            SELECT id, course, topic, title, event_type, due_date, source,
                   google_event_id, calendar_id, start_at, end_at, timezone, status,
                   etag, created_at, updated_at, course_id
            FROM calendar_events
            WHERE id = ? AND user_id = ?
            """,
            (event_id, user_id),
        ).fetchone()
    return _row_to_dict(row)


def list_calendar_events(
    limit: int = 50,
    course: str | None = None,
    user_id: str = DEFAULT_USER_ID,
    include_cancelled: bool = False,
) -> list[dict]:
    init_db()
    status_clause = "" if include_cancelled else "AND status <> 'cancelled'"
    with _connect() as connection:
        if course:
            rows = connection.execute(
                f"""
                SELECT id, course, topic, title, event_type, due_date, source,
                       google_event_id, calendar_id, start_at, end_at, timezone, status,
                       etag, created_at, updated_at, course_id
                FROM calendar_events
                WHERE user_id = ? AND course = ? {status_clause}
                ORDER BY due_date ASC, created_at DESC
                LIMIT ?
                """,
                (user_id, course, limit),
            ).fetchall()
        else:
            rows = connection.execute(
                f"""
                SELECT id, course, topic, title, event_type, due_date, source,
                       google_event_id, calendar_id, start_at, end_at, timezone, status,
                       etag, created_at, updated_at, course_id
                FROM calendar_events
                WHERE user_id = ? {status_clause}
                ORDER BY due_date ASC, created_at DESC
                LIMIT ?
                """,
                (user_id, limit),
            ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_calendar_event(event_id: str, user_id: str = DEFAULT_USER_ID) -> dict | None:
    ensure_user(user_id)
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT id, course, topic, title, event_type, due_date, source,
                   google_event_id, calendar_id, start_at, end_at, timezone, status,
                   etag, created_at, updated_at, course_id
            FROM calendar_events WHERE id = ? AND user_id = ?
            """,
            (event_id, user_id),
        ).fetchone()
    return _row_to_dict(row) if row else None


def delete_calendar_event(event_id: str, user_id: str = DEFAULT_USER_ID) -> dict | None:
    ensure_user(user_id)
    with _connect() as connection:
        row = connection.execute(
            """
            SELECT id, google_event_id, calendar_id, title
            FROM calendar_events WHERE id = ? AND user_id = ?
            """,
            (event_id, user_id),
        ).fetchone()
        if row:
            connection.execute(
                "DELETE FROM calendar_events WHERE id = ? AND user_id = ?",
                (event_id, user_id),
            )
    return _row_to_dict(row) if row else None
