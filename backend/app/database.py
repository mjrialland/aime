import os
import json
import sqlite3
import time
import hashlib
import uuid
from typing import List, Dict, Any, Optional
from .config import DB_PATH, AUDIT_LOG_PATH, DEFAULT_PERSONAS, DATA_DIR, LOGS_DIR, ARTIFACTS_DIR, UPLOADS_DIR


def hash_pin(pin: str) -> str:
    """Consistently hashes household PINs using SHA-256 with a salt."""
    salt = "aime_household_pin_salt_2026"
    return hashlib.sha256(f"{salt}:{pin.strip()}".encode("utf-8")).hexdigest()


def ensure_dirs():
    for d in [DATA_DIR, LOGS_DIR, ARTIFACTS_DIR, UPLOADS_DIR]:
        os.makedirs(d, exist_ok=True)


def get_conn() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_conn()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        id TEXT PRIMARY KEY,
        username TEXT UNIQUE NOT NULL,
        display_name TEXT NOT NULL,
        pin_hash TEXT NOT NULL,
        is_admin INTEGER DEFAULT 0,
        avatar_color TEXT DEFAULT '#6366f1',
        created_at REAL,
        updated_at REAL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS user_tokens (
        token TEXT PRIMARY KEY,
        user_id TEXT NOT NULL,
        created_at REAL,
        FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
        id TEXT PRIMARY KEY,
        user_id TEXT DEFAULT 'admin',
        title TEXT NOT NULL,
        created_at REAL,
        updated_at REAL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS session_grounding (
        session_id TEXT PRIMARY KEY,
        topic TEXT NOT NULL,
        summary TEXT NOT NULL,
        key_points TEXT DEFAULT '[]',
        updated_at REAL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS personas (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        role TEXT NOT NULL,
        avatar_color TEXT DEFAULT '#6366f1',
        icon TEXT DEFAULT 'bot',
        tier TEXT DEFAULT 'subagent',
        model_endpoint TEXT DEFAULT 'aime',
        temperature REAL DEFAULT 0.6,
        system_prompt TEXT NOT NULL,
        enabled INTEGER DEFAULT 1,
        created_at REAL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS tasks (
        id TEXT PRIMARY KEY,
        session_id TEXT DEFAULT 'default',
        user_id TEXT DEFAULT 'admin',
        title TEXT NOT NULL,
        user_request TEXT NOT NULL,
        context_summary TEXT DEFAULT '',
        file_name TEXT DEFAULT '',
        status TEXT DEFAULT 'queued',
        active_agents TEXT DEFAULT '[]',
        task_track TEXT DEFAULT 'general',
        is_archived INTEGER DEFAULT 0,
        final_summary TEXT DEFAULT '',
        created_at REAL,
        updated_at REAL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS audit_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT NOT NULL,
        agent_id TEXT NOT NULL,
        agent_name TEXT NOT NULL,
        role TEXT NOT NULL,
        avatar_color TEXT DEFAULT '#6366f1',
        event_type TEXT NOT NULL,
        round_num INTEGER DEFAULT 0,
        recipient TEXT DEFAULT 'all',
        reasoning TEXT DEFAULT '',
        content TEXT NOT NULL,
        latency_ms INTEGER DEFAULT 0,
        created_at REAL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS artifacts (
        id TEXT PRIMARY KEY,
        session_id TEXT DEFAULT 'default',
        task_id TEXT NOT NULL,
        user_id TEXT DEFAULT 'admin',
        title TEXT NOT NULL,
        artifact_type TEXT NOT NULL,
        filename TEXT NOT NULL,
        content TEXT NOT NULL,
        created_by TEXT DEFAULT 'Doer',
        created_at REAL
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS chat_history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT NOT NULL,
        user_id TEXT DEFAULT 'admin',
        sender TEXT NOT NULL,
        content TEXT NOT NULL,
        task_id TEXT DEFAULT '',
        latency_ms INTEGER DEFAULT 0,
        created_at REAL
    )
    """)

    # Column migrations for existing tables
    cur.execute("PRAGMA table_info(sessions)")
    sess_cols = [r["name"] for r in cur.fetchall()]
    if "user_id" not in sess_cols:
        cur.execute("ALTER TABLE sessions ADD COLUMN user_id TEXT DEFAULT 'admin'")

    cur.execute("PRAGMA table_info(tasks)")
    task_cols = [r["name"] for r in cur.fetchall()]
    if "session_id" not in task_cols:
        cur.execute("ALTER TABLE tasks ADD COLUMN session_id TEXT DEFAULT 'default'")
    if "user_id" not in task_cols:
        cur.execute("ALTER TABLE tasks ADD COLUMN user_id TEXT DEFAULT 'admin'")
    if "task_track" not in task_cols:
        cur.execute("ALTER TABLE tasks ADD COLUMN task_track TEXT DEFAULT 'general'")
    if "is_archived" not in task_cols:
        cur.execute("ALTER TABLE tasks ADD COLUMN is_archived INTEGER DEFAULT 0")

    cur.execute("PRAGMA table_info(artifacts)")
    art_cols = [r["name"] for r in cur.fetchall()]
    if "session_id" not in art_cols:
        cur.execute("ALTER TABLE artifacts ADD COLUMN session_id TEXT DEFAULT 'default'")
    if "user_id" not in art_cols:
        cur.execute("ALTER TABLE artifacts ADD COLUMN user_id TEXT DEFAULT 'admin'")

    cur.execute("PRAGMA table_info(chat_history)")
    chat_cols = [r["name"] for r in cur.fetchall()]
    if "user_id" not in chat_cols:
        cur.execute("ALTER TABLE chat_history ADD COLUMN user_id TEXT DEFAULT 'admin'")

    # Seed default admin user (PIN: 1234)
    cur.execute("SELECT count(*) as cnt FROM users WHERE id = 'admin' OR username = 'admin'")
    if cur.fetchone()["cnt"] == 0:
        now = time.time()
        cur.execute("""
        INSERT INTO users (id, username, display_name, pin_hash, is_admin, avatar_color, created_at, updated_at)
        VALUES ('admin', 'admin', 'Household Admin', ?, 1, '#6366f1', ?, ?)
        """, (hash_pin("1234"), now, now))

    # Seed default session if table empty
    cur.execute("SELECT count(*) as cnt FROM sessions")
    if cur.fetchone()["cnt"] == 0:
        now = time.time()
        cur.execute("INSERT INTO sessions (id, user_id, title, created_at, updated_at) VALUES ('default', 'admin', 'Main Chat', ?, ?)", (now, now))

    # Seed or update default personas
    for p in DEFAULT_PERSONAS:
        cur.execute("""
        INSERT INTO personas (id, name, role, avatar_color, icon, tier, model_endpoint, temperature, system_prompt, enabled, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
        ON CONFLICT(id) DO UPDATE SET
            system_prompt=excluded.system_prompt,
            role=excluded.role,
            model_endpoint=excluded.model_endpoint,
            avatar_color=excluded.avatar_color,
            temperature=excluded.temperature
        """, (
            p["id"], p["name"], p["role"], p["avatar_color"], p["icon"],
            p["tier"], p["model_endpoint"], p["temperature"], p["system_prompt"], time.time()
        ))

    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# User Management & Authentication (Household PIN Access Control)
# ---------------------------------------------------------------------------
def list_public_profiles() -> List[Dict[str, Any]]:
    """Returns safe user profiles for the frontend switcher (no pin_hash)."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, username, display_name, is_admin, avatar_color FROM users ORDER BY is_admin DESC, created_at ASC")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def list_users() -> List[Dict[str, Any]]:
    """Admin management view of all users."""
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, username, display_name, is_admin, avatar_color, created_at, updated_at FROM users ORDER BY is_admin DESC, created_at ASC")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, username, display_name, is_admin, avatar_color, created_at, updated_at FROM users WHERE id = ?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def get_user_by_username(username: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, username, display_name, is_admin, avatar_color, created_at, updated_at FROM users WHERE lower(username) = lower(?)", (username.strip(),))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def authenticate_user(username_or_id: str, pin: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE lower(username) = lower(?) OR id = ?", (username_or_id.strip(), username_or_id.strip()))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    hashed = hash_pin(pin)
    if row["pin_hash"] == hashed:
        u = dict(row)
        u.pop("pin_hash", None)
        return u
    return None


def create_user_token(user_id: str) -> str:
    token = f"aime_{uuid.uuid4().hex}"
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute("INSERT INTO user_tokens (token, user_id, created_at) VALUES (?, ?, ?)", (token, user_id, now))
    conn.commit()
    conn.close()
    return token


def get_user_by_token(token: str) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    SELECT u.id, u.username, u.display_name, u.is_admin, u.avatar_color, u.created_at, u.updated_at
    FROM user_tokens t
    JOIN users u ON t.user_id = u.id
    WHERE t.token = ?
    """, (token,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def delete_user_token(token: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM user_tokens WHERE token = ?", (token,))
    conn.commit()
    conn.close()


def create_user(username: str, display_name: str, pin: str, is_admin: bool = False, avatar_color: str = "#6366f1") -> Dict[str, Any]:
    username = username.strip().lower()
    if not username:
        raise ValueError("Username cannot be empty")
    existing = get_user_by_username(username)
    if existing:
        raise ValueError(f"User with username '{username}' already exists")
    user_id = f"user-{uuid.uuid4().hex[:8]}" if username != "admin" else "admin"
    now = time.time()
    pin_h = hash_pin(pin)
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    INSERT INTO users (id, username, display_name, pin_hash, is_admin, avatar_color, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (user_id, username, display_name.strip() or username, pin_h, 1 if is_admin else 0, avatar_color, now, now))
    conn.commit()
    conn.close()
    return get_user_by_id(user_id)


def update_user_pin(user_id: str, new_pin: str) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute("UPDATE users SET pin_hash = ?, updated_at = ? WHERE id = ?", (hash_pin(new_pin), now, user_id))
    changed = cur.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def delete_user(user_id: str) -> bool:
    if user_id == "admin":
        return False
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM user_tokens WHERE user_id = ?", (user_id,))
    cur.execute("DELETE FROM users WHERE id = ?", (user_id,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


# ---------------------------------------------------------------------------
# Sessions Management
# ---------------------------------------------------------------------------
def list_sessions(user_id: Optional[str] = None, filter_user_id: Optional[str] = None, is_admin: bool = False) -> List[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    if is_admin:
        if filter_user_id == "all":
            cur.execute("""
            SELECT s.*, u.display_name as user_display_name, u.avatar_color as user_avatar_color
            FROM sessions s
            LEFT JOIN users u ON s.user_id = u.id
            ORDER BY s.updated_at DESC
            """)
        elif filter_user_id:
            cur.execute("""
            SELECT s.*, u.display_name as user_display_name, u.avatar_color as user_avatar_color
            FROM sessions s
            LEFT JOIN users u ON s.user_id = u.id
            WHERE s.user_id = ?
            ORDER BY s.updated_at DESC
            """, (filter_user_id,))
        else:
            cur.execute("""
            SELECT s.*, u.display_name as user_display_name, u.avatar_color as user_avatar_color
            FROM sessions s
            LEFT JOIN users u ON s.user_id = u.id
            WHERE s.user_id = ? OR s.user_id = 'admin'
            ORDER BY s.updated_at DESC
            """, (user_id or "admin",))
    else:
        effective_user = user_id or "admin"
        cur.execute("""
        SELECT s.*, u.display_name as user_display_name, u.avatar_color as user_avatar_color
        FROM sessions s
        LEFT JOIN users u ON s.user_id = u.id
        WHERE s.user_id = ?
        ORDER BY s.updated_at DESC
        """, (effective_user,))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_session(session_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    SELECT s.*, u.display_name as user_display_name, u.avatar_color as user_avatar_color
    FROM sessions s
    LEFT JOIN users u ON s.user_id = u.id
    WHERE s.id = ?
    """, (session_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def create_session(session_id: str, title: str = "New Chat", user_id: str = "admin") -> Dict[str, Any]:
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute("""
    INSERT INTO sessions (id, user_id, title, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(id) DO UPDATE SET title=excluded.title, updated_at=excluded.updated_at
    """, (session_id, user_id, title, now, now))
    conn.commit()
    conn.close()
    return get_session(session_id)


def update_session_title(session_id: str, title: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?", (title, time.time(), session_id))
    conn.commit()
    conn.close()


def delete_session(session_id: str, user_id: Optional[str] = None, is_admin: bool = False) -> bool:
    sess = get_session(session_id)
    if sess and not is_admin and user_id and sess.get("user_id") != user_id:
        return False
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
    cur.execute("DELETE FROM chat_history WHERE session_id = ?", (session_id,))
    cur.execute("DELETE FROM session_grounding WHERE session_id = ?", (session_id,))
    cur.execute("DELETE FROM artifacts WHERE session_id = ?", (session_id,))
    conn.commit()
    conn.close()
    return True


# ---------------------------------------------------------------------------
# Story / Project Grounding Context for Amy
# ---------------------------------------------------------------------------
def set_session_grounding(session_id: str, topic: str, summary: str, key_points: List[str]):
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute("""
    INSERT INTO session_grounding (session_id, topic, summary, key_points, updated_at)
    VALUES (?, ?, ?, ?, ?)
    ON CONFLICT(session_id) DO UPDATE SET
        topic=excluded.topic,
        summary=excluded.summary,
        key_points=excluded.key_points,
        updated_at=excluded.updated_at
    """, (session_id, topic, summary, json.dumps(key_points), now))
    conn.commit()
    conn.close()


def get_session_grounding(session_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM session_grounding WHERE session_id = ?", (session_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["key_points"] = json.loads(d.get("key_points") or "[]")
    except Exception:
        d["key_points"] = []
    return d


# ---------------------------------------------------------------------------
# Personas
# ---------------------------------------------------------------------------
def get_personas(only_enabled: bool = False) -> List[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    if only_enabled:
        cur.execute("SELECT * FROM personas WHERE enabled = 1 ORDER BY created_at ASC")
    else:
        cur.execute("SELECT * FROM personas ORDER BY created_at ASC")
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_persona(persona_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM personas WHERE id = ?", (persona_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def upsert_persona(p: Dict[str, Any]) -> Dict[str, Any]:
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute("""
    INSERT INTO personas (id, name, role, avatar_color, icon, tier, model_endpoint, temperature, system_prompt, enabled, created_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ON CONFLICT(id) DO UPDATE SET
        name=excluded.name,
        role=excluded.role,
        avatar_color=excluded.avatar_color,
        icon=excluded.icon,
        tier=excluded.tier,
        model_endpoint=excluded.model_endpoint,
        temperature=excluded.temperature,
        system_prompt=excluded.system_prompt,
        enabled=excluded.enabled
    """, (
        p["id"], p["name"], p["role"], p.get("avatar_color", "#6366f1"),
        p.get("icon", "bot"), p.get("tier", "subagent"), p.get("model_endpoint", "aime"),
        float(p.get("temperature", 0.6)), p["system_prompt"], int(p.get("enabled", 1)), now
    ))
    conn.commit()
    conn.close()
    return get_persona(p["id"])


def delete_persona(persona_id: str) -> bool:
    if persona_id in ("amy", "monitor", "skeptic", "builder", "reviewer", "coder", "doer"):
        return False
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM personas WHERE id = ?", (persona_id,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


# ---------------------------------------------------------------------------
# Tasks & Audit Events
# ---------------------------------------------------------------------------
def create_task(
    task_id: str,
    title: str,
    user_request: str,
    context_summary: str = "",
    file_name: str = "",
    active_agents: List[str] = None,
    session_id: str = "default",
    user_id: str = "admin",
    task_track: str = "general"
) -> Dict[str, Any]:
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    agents_json = json.dumps(active_agents or ["monitor", "skeptic", "builder", "reviewer", "coder", "doer"])
    cur.execute("""
    INSERT INTO tasks (id, session_id, user_id, title, user_request, context_summary, file_name, status, active_agents, task_track, is_archived, final_summary, created_at, updated_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, ?, 0, '', ?, ?)
    """, (task_id, session_id, user_id, title, user_request, context_summary, file_name, agents_json, task_track, now, now))
    conn.commit()
    conn.close()
    return get_task(task_id)


def update_task_track(task_id: str, task_track: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("UPDATE tasks SET task_track = ?, updated_at = ? WHERE id = ?", (task_track, time.time(), task_id))
    conn.commit()
    conn.close()


def set_task_archived(task_id: str, is_archived: bool = True) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    val = 1 if is_archived else 0
    cur.execute("UPDATE tasks SET is_archived = ?, updated_at = ? WHERE id = ?", (val, time.time(), task_id))
    changed = cur.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def delete_task(task_id: str) -> bool:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    cur.execute("DELETE FROM audit_events WHERE task_id = ?", (task_id,))
    cur.execute("DELETE FROM artifacts WHERE task_id = ?", (task_id,))
    deleted = cur.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


def update_task_status(task_id: str, status: str, final_summary: str = None, active_agents: List[str] = None):
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    if final_summary is not None and active_agents is not None:
        cur.execute("UPDATE tasks SET status = ?, final_summary = ?, active_agents = ?, updated_at = ? WHERE id = ?",
                    (status, final_summary, json.dumps(active_agents), now, task_id))
    elif final_summary is not None:
        cur.execute("UPDATE tasks SET status = ?, final_summary = ?, updated_at = ? WHERE id = ?",
                    (status, final_summary, now, task_id))
    elif active_agents is not None:
        cur.execute("UPDATE tasks SET status = ?, active_agents = ?, updated_at = ? WHERE id = ?",
                    (status, json.dumps(active_agents), now, task_id))
    else:
        cur.execute("UPDATE tasks SET status = ?, updated_at = ? WHERE id = ?", (status, now, task_id))
    conn.commit()
    conn.close()


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    SELECT t.*, u.display_name as user_display_name
    FROM tasks t
    LEFT JOIN users u ON t.user_id = u.id
    WHERE t.id = ?
    """, (task_id,))
    row = cur.fetchone()
    conn.close()
    if not row:
        return None
    d = dict(row)
    try:
        d["active_agents"] = json.loads(d.get("active_agents") or "[]")
    except Exception:
        d["active_agents"] = []
    return d


def list_tasks(
    limit: int = 50,
    user_id: Optional[str] = None,
    filter_user_id: Optional[str] = None,
    is_admin: bool = False,
    show_archived: bool = False
) -> List[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    archived_val = 1 if show_archived else 0
    if is_admin:
        if filter_user_id == "all":
            cur.execute("""
            SELECT t.*, u.display_name as user_display_name
            FROM tasks t
            LEFT JOIN users u ON t.user_id = u.id
            WHERE COALESCE(t.is_archived, 0) = ?
            ORDER BY t.created_at DESC LIMIT ?
            """, (archived_val, limit))
        elif filter_user_id:
            cur.execute("""
            SELECT t.*, u.display_name as user_display_name
            FROM tasks t
            LEFT JOIN users u ON t.user_id = u.id
            WHERE t.user_id = ? AND COALESCE(t.is_archived, 0) = ?
            ORDER BY t.created_at DESC LIMIT ?
            """, (filter_user_id, archived_val, limit))
        else:
            cur.execute("""
            SELECT t.*, u.display_name as user_display_name
            FROM tasks t
            LEFT JOIN users u ON t.user_id = u.id
            WHERE (t.user_id = ? OR t.user_id = 'admin') AND COALESCE(t.is_archived, 0) = ?
            ORDER BY t.created_at DESC LIMIT ?
            """, (user_id or "admin", archived_val, limit))
    else:
        effective_user = user_id or "admin"
        cur.execute("""
        SELECT t.*, u.display_name as user_display_name
        FROM tasks t
        LEFT JOIN users u ON t.user_id = u.id
        WHERE t.user_id = ? AND COALESCE(t.is_archived, 0) = ?
        ORDER BY t.created_at DESC LIMIT ?
        """, (effective_user, archived_val, limit))

    rows = []
    for r in cur.fetchall():
        d = dict(r)
        try:
            d["active_agents"] = json.loads(d.get("active_agents") or "[]")
        except Exception:
            d["active_agents"] = []
        rows.append(d)
    conn.close()
    return rows


def get_task_export_data(task_id: str) -> Optional[Dict[str, Any]]:
    """Gathers full audit logs, thoughts, sandbox logs, and artifacts for export."""
    task = get_task(task_id)
    if not task:
        return None
    events = get_task_events(task_id)
    artifacts = list_artifacts(task_id=task_id)

    created_str = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(task.get('created_at', time.time())))
    lines = [
        f"# AIME War Room Audit Report — {task.get('title', task_id)}",
        f"- **Task ID**: `{task['id']}`",
        f"- **Track**: `{task.get('task_track', 'general').upper()}`",
        f"- **Status**: `{task.get('status', 'N/A').upper()}`",
        f"- **Created**: {created_str}",
        f"- **Original Request**:\n> {task.get('user_request', '')}\n",
        "---",
        "## 1. Debates, Sandbox Executions & Audit Trail\n"
    ]

    for ev in events:
        role = ev.get("role", "")
        agent = ev.get("agent_name", "")
        round_num = ev.get("round_num", 0)
        ev_type = ev.get("event_type", "").upper()
        ev_time = time.strftime('%H:%M:%S', time.localtime(ev.get('created_at', time.time())))
        lines.append(f"### [{ev_type}] {agent} ({role}) — Round {round_num} ({ev_time})")
        if ev.get("reasoning"):
            lines.append(f"**Thinking / Rationale**:\n```\n{ev['reasoning']}\n```\n")
        lines.append(f"{ev.get('content', '')}\n")
        lines.append("---\n")

    if artifacts:
        lines.append("## 2. Deliverable Artifacts\n")
        for art in artifacts:
            lines.append(f"### {art.get('title', 'Deliverable')} (`{art.get('filename', '')}`)")
            lines.append(f"- **Type**: {art.get('artifact_type', '')}")
            lines.append(f"- **Created By**: {art.get('created_by', '')}\n")
            lines.append("```\n" + art.get("content", "") + "\n```\n")
            lines.append("---\n")

    md_str = "\n".join(lines)
    return {
        "task": task,
        "events": events,
        "artifacts": artifacts,
        "markdown": md_str,
        "markdown_report": md_str
    }

    rows = []
    for r in cur.fetchall():
        d = dict(r)
        try:
            d["active_agents"] = json.loads(d.get("active_agents") or "[]")
        except Exception:
            d["active_agents"] = []
        rows.append(d)
    conn.close()
    return rows


def record_audit_event(
    task_id: str,
    agent_id: str,
    agent_name: str,
    role: str,
    avatar_color: str,
    event_type: str,
    content: str,
    reasoning: str = "",
    round_num: int = 0,
    recipient: str = "all",
    latency_ms: int = 0
) -> Dict[str, Any]:
    ensure_dirs()
    now = time.time()
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    INSERT INTO audit_events (task_id, agent_id, agent_name, role, avatar_color, event_type, round_num, recipient, reasoning, content, latency_ms, created_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (task_id, agent_id, agent_name, role, avatar_color, event_type, round_num, recipient, reasoning, content, latency_ms, now))
    event_id = cur.lastrowid
    conn.commit()
    conn.close()

    event = {
        "id": event_id,
        "task_id": task_id,
        "agent_id": agent_id,
        "agent_name": agent_name,
        "role": role,
        "avatar_color": avatar_color,
        "event_type": event_type,
        "round_num": round_num,
        "recipient": recipient,
        "reasoning": reasoning,
        "content": content,
        "latency_ms": latency_ms,
        "created_at": now
    }

    try:
        with open(AUDIT_LOG_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")
    except Exception:
        pass

    return event


def get_task_events(task_id: str) -> List[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM audit_events WHERE task_id = ? ORDER BY id ASC", (task_id,))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------
def save_artifact(
    artifact_id: str,
    task_id: str,
    title: str,
    artifact_type: str,
    filename: str,
    content: str,
    created_by: str = "Doer",
    session_id: str = "default",
    user_id: str = "admin"
) -> Dict[str, Any]:
    ensure_dirs()
    now = time.time()
    file_path = os.path.join(ARTIFACTS_DIR, filename)
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    INSERT INTO artifacts (id, session_id, task_id, user_id, title, artifact_type, filename, content, created_by, created_at)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (artifact_id, session_id, task_id, user_id, title, artifact_type, filename, content, created_by, now))
    conn.commit()
    conn.close()

    return {
        "id": artifact_id,
        "session_id": session_id,
        "task_id": task_id,
        "user_id": user_id,
        "title": title,
        "artifact_type": artifact_type,
        "filename": filename,
        "content": content,
        "created_by": created_by,
        "created_at": now
    }


def list_artifacts(
    task_id: Optional[str] = None,
    user_id: Optional[str] = None,
    filter_user_id: Optional[str] = None,
    is_admin: bool = False
) -> List[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    if task_id:
        cur.execute("SELECT * FROM artifacts WHERE task_id = ? ORDER BY created_at DESC", (task_id,))
    elif is_admin:
        if filter_user_id == "all":
            cur.execute("""
            SELECT a.*, u.display_name as user_display_name
            FROM artifacts a
            LEFT JOIN users u ON a.user_id = u.id
            ORDER BY a.created_at DESC LIMIT 50
            """)
        elif filter_user_id:
            cur.execute("""
            SELECT a.*, u.display_name as user_display_name
            FROM artifacts a
            LEFT JOIN users u ON a.user_id = u.id
            WHERE a.user_id = ?
            ORDER BY a.created_at DESC LIMIT 50
            """, (filter_user_id,))
        else:
            cur.execute("""
            SELECT a.*, u.display_name as user_display_name
            FROM artifacts a
            LEFT JOIN users u ON a.user_id = u.id
            WHERE a.user_id = ? OR a.user_id = 'admin'
            ORDER BY a.created_at DESC LIMIT 50
            """, (user_id or "admin",))
    else:
        effective_user = user_id or "admin"
        cur.execute("""
        SELECT a.*, u.display_name as user_display_name
        FROM artifacts a
        LEFT JOIN users u ON a.user_id = u.id
        WHERE a.user_id = ?
        ORDER BY a.created_at DESC LIMIT 50
        """, (effective_user,))

    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_latest_session_artifact(session_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    SELECT a.* FROM artifacts a
    LEFT JOIN tasks t ON a.task_id = t.id
    WHERE a.session_id = ? OR t.session_id = ?
    ORDER BY a.created_at DESC LIMIT 1
    """, (session_id, session_id))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def list_session_artifacts(session_id: str) -> List[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    SELECT a.* FROM artifacts a
    LEFT JOIN tasks t ON a.task_id = t.id
    WHERE a.session_id = ? OR t.session_id = ?
    ORDER BY a.created_at DESC
    """, (session_id, session_id))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_artifact(artifact_id: str) -> Optional[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
    SELECT a.*, u.display_name as user_display_name
    FROM artifacts a
    LEFT JOIN users u ON a.user_id = u.id
    WHERE a.id = ?
    """, (artifact_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# Chat History
# ---------------------------------------------------------------------------
def save_chat_message(session_id: str, sender: str, content: str, task_id: str = "", latency_ms: int = 0, user_id: str = "admin"):
    conn = get_conn()
    cur = conn.cursor()
    now = time.time()
    cur.execute("""
    INSERT INTO chat_history (session_id, user_id, sender, content, task_id, latency_ms, created_at)
    VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (session_id, user_id, sender, content, task_id, latency_ms, now))
    # Update session updated_at
    cur.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
    conn.commit()
    conn.close()


def get_chat_history(session_id: str, limit: int = 20) -> List[Dict[str, Any]]:
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM chat_history WHERE session_id = ? ORDER BY id DESC LIMIT ?", (session_id, limit))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    rows.reverse()
    return rows
