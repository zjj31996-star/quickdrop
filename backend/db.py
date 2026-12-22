import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from . import config


def sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def init_db() -> None:
    config.ensure_dirs()
    with get_conn() as conn:
        conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=NORMAL;
            PRAGMA foreign_keys=ON;

            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                created_at REAL NOT NULL,
                last_seen_at REAL NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS pair_codes (
                code TEXT PRIMARY KEY,
                created_by TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                used INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,              -- text | image | file
                content TEXT,                    -- text body for kind=text
                filename TEXT,                   -- original display filename
                mime_type TEXT,
                size INTEGER NOT NULL DEFAULT 0,
                file_key TEXT,                   -- uuid.bin on disk
                sender_device_id TEXT NOT NULL,
                sender_name TEXT NOT NULL,
                sender_role TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'stored',  -- stored | delivered
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                delivered_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_items_expires ON items(expires_at);

            CREATE TABLE IF NOT EXISTS uploads (
                id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size INTEGER NOT NULL,
                chunk_size INTEGER NOT NULL,
                total_chunks INTEGER NOT NULL,
                received_chunks TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS download_tickets (
                ticket TEXT PRIMARY KEY,
                item_id INTEGER NOT NULL,
                expires_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tickets_expires ON download_tickets(expires_at);
            """
        )
        # Re-classify any previously uploaded video/image items stored as generic 'file'
        rows = conn.execute("SELECT id, filename, mime_type FROM items WHERE kind = 'file'").fetchall()
        for r in rows:
            new_kind, new_mime = config.classify_upload(r["filename"] or "", r["mime_type"] or "")
            if new_kind != "file":
                conn.execute("UPDATE items SET kind = ?, mime_type = ? WHERE id = ?", (new_kind, new_mime, r["id"]))


@contextmanager
def get_conn():
    conn = sqlite3.connect(str(config.DB_PATH), timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---- Devices ----

def create_device(name: str, role: str) -> Dict[str, Any]:
    dev_id = secrets.token_hex(8)
    raw_token = secrets.token_urlsafe(32)
    token_hash = sha256_hex(raw_token)
    now = time.time()
    role = role if role in ("pc", "android", "ios", "other") else "other"
    name = (name or "未命名设备").strip()[:48] or "未命名设备"
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO devices (id, name, role, token_hash, created_at, last_seen_at, revoked)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (dev_id, name, role, token_hash, now, now),
        )
    return {
        "id": dev_id,
        "name": name,
        "role": role,
        "token": raw_token,
        "created_at": now,
    }


def get_device_by_token(raw_token: str) -> Optional[Dict[str, Any]]:
    if not raw_token:
        return None
    h = sha256_hex(raw_token)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT id, name, role, created_at, last_seen_at FROM devices WHERE token_hash = ? AND revoked = 0",
            (h,),
        ).fetchone()
        if not row:
            return None
        now = time.time()
        if now - row["last_seen_at"] > 30:
            conn.execute("UPDATE devices SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
        return dict(row)


def list_devices() -> List[Dict[str, Any]]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, name, role, created_at, last_seen_at FROM devices WHERE revoked = 0 ORDER BY last_seen_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def update_device_name(device_id: str, name: str) -> Optional[Dict[str, Any]]:
    clean = (name or "").strip()[:48]
    if not clean:
        return None
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE devices SET name = ? WHERE id = ? AND revoked = 0",
            (clean, device_id),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT id, name, role, created_at, last_seen_at FROM devices WHERE id = ?",
            (device_id,),
        ).fetchone()
        return dict(row) if row else None


def revoke_device(device_id: str) -> bool:
    with get_conn() as conn:
        cur = conn.execute("UPDATE devices SET revoked = 1 WHERE id = ? AND revoked = 0", (device_id,))
        return cur.rowcount > 0


def revoke_all_devices(except_device_id: Optional[str] = None) -> int:
    with get_conn() as conn:
        if except_device_id:
            cur = conn.execute(
                "UPDATE devices SET revoked = 1 WHERE revoked = 0 AND id != ?",
                (except_device_id,),
            )
        else:
            cur = conn.execute("UPDATE devices SET revoked = 1 WHERE revoked = 0")
        return cur.rowcount


# ---- One-time Pair Codes ----

def create_pair_code(created_by: str) -> Dict[str, Any]:
    now = time.time()
    expires_at = now + config.PAIR_CODE_TTL_SEC
    with get_conn() as conn:
        conn.execute("DELETE FROM pair_codes WHERE expires_at < ? OR used = 1", (now,))
        for _ in range(10):
            code = f"{secrets.randbelow(1000000):06d}"
            try:
                conn.execute(
                    "INSERT INTO pair_codes (code, created_by, created_at, expires_at, used) VALUES (?, ?, ?, ?, 0)",
                    (code, created_by, now, expires_at),
                )
                return {"code": code, "expires_at": expires_at, "ttl": config.PAIR_CODE_TTL_SEC}
            except sqlite3.IntegrityError:
                continue
    raise RuntimeError("Failed to generate unique pair code")


def consume_pair_code(code: str) -> bool:
    now = time.time()
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE pair_codes SET used = 1 WHERE code = ? AND used = 0 AND expires_at >= ?",
            (code, now),
        )
        return cur.rowcount > 0


# ---- Items ----

def create_text_item(content: str, device: Dict[str, Any]) -> Dict[str, Any]:
    now = time.time()
    expires_at = now + config.ITEM_TTL_HOURS * 3600
    size = len(content.encode("utf-8"))
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO items (kind, content, filename, mime_type, size, file_key,
                               sender_device_id, sender_name, sender_role, status, created_at, expires_at)
            VALUES ('text', ?, NULL, 'text/plain', ?, NULL, ?, ?, ?, 'stored', ?, ?)
            """,
            (content, size, device["id"], device["name"], device["role"], now, expires_at),
        )
        row = conn.execute("SELECT * FROM items WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _format_item(dict(row))


def create_file_item(
    *,
    kind: str,
    filename: str,
    mime_type: str,
    size: int,
    file_key: str,
    device: Dict[str, Any],
) -> Dict[str, Any]:
    now = time.time()
    expires_at = now + config.ITEM_TTL_HOURS * 3600
    with get_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO items (kind, content, filename, mime_type, size, file_key,
                               sender_device_id, sender_name, sender_role, status, created_at, expires_at)
            VALUES (?, NULL, ?, ?, ?, ?, ?, ?, ?, 'stored', ?, ?)
            """,
            (kind, filename, mime_type, size, file_key, device["id"], device["name"], device["role"], now, expires_at),
        )
        row = conn.execute("SELECT * FROM items WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _format_item(dict(row))


def get_item(item_id: int) -> Optional[Dict[str, Any]]:
    now = time.time()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM items WHERE id = ? AND expires_at > ?",
            (item_id, now),
        ).fetchone()
        return _format_item(dict(row)) if row else None


def get_item_raw(item_id: int) -> Optional[Dict[str, Any]]:
    now = time.time()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM items WHERE id = ? AND expires_at > ?",
            (item_id, now),
        ).fetchone()
        return dict(row) if row else None


def list_items(after_id: int = 0, limit: int = 100) -> List[Dict[str, Any]]:
    now = time.time()
    limit = max(1, min(limit, 200))
    with get_conn() as conn:
        if after_id > 0:
            rows = conn.execute(
                "SELECT * FROM items WHERE id > ? AND expires_at > ? ORDER BY id ASC LIMIT ?",
                (after_id, now, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM items WHERE expires_at > ? ORDER BY id DESC LIMIT ?",
                (now, limit),
            ).fetchall()
            rows = list(reversed(rows))
        return [_format_item(dict(r)) for r in rows]


def mark_item_delivered(item_id: int, receiver_device_id: str) -> Optional[Dict[str, Any]]:
    now = time.time()
    with get_conn() as conn:
        cur = conn.execute(
            """
            UPDATE items
            SET status = 'delivered', delivered_at = ?
            WHERE id = ? AND sender_device_id != ? AND status != 'delivered' AND expires_at > ?
            """,
            (now, item_id, receiver_device_id, now),
        )
        if cur.rowcount == 0:
            return None
        row = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        return _format_item(dict(row)) if row else None


def delete_item(item_id: int) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute("SELECT file_key FROM items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            return None
        file_key = row["file_key"]
        conn.execute("DELETE FROM items WHERE id = ?", (item_id,))
        conn.execute("DELETE FROM download_tickets WHERE item_id = ?", (item_id,))
        return file_key or ""


def delete_all_items() -> List[str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT file_key FROM items WHERE file_key IS NOT NULL").fetchall()
        keys = [r["file_key"] for r in rows if r["file_key"]]
        conn.execute("DELETE FROM items")
        conn.execute("DELETE FROM download_tickets")
        return keys


def _format_item(row: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "content": row["content"],
        "filename": row["filename"],
        "mime_type": row["mime_type"],
        "size": row["size"],
        "sender_device_id": row["sender_device_id"],
        "sender_name": row["sender_name"],
        "sender_role": row["sender_role"],
        "status": row["status"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "delivered_at": row["delivered_at"],
    }


# ---- Uploads ----

def create_upload(
    *,
    upload_id: str,
    device_id: str,
    filename: str,
    mime_type: str,
    size: int,
    chunk_size: int,
    total_chunks: int,
) -> Dict[str, Any]:
    now = time.time()
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO uploads (id, device_id, filename, mime_type, size, chunk_size, total_chunks, received_chunks, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, '[]', ?, ?)
            """,
            (upload_id, device_id, filename, mime_type, size, chunk_size, total_chunks, now, now),
        )
    return {
        "id": upload_id,
        "device_id": device_id,
        "filename": filename,
        "mime_type": mime_type,
        "size": size,
        "chunk_size": chunk_size,
        "total_chunks": total_chunks,
        "received_chunks": [],
    }


def get_upload(upload_id: str) -> Optional[Dict[str, Any]]:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM uploads WHERE id = ?", (upload_id,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["received_chunks"] = json.loads(d["received_chunks"])
        return d


def record_upload_chunk(upload_id: str, chunk_index: int) -> List[int]:
    now = time.time()
    with get_conn() as conn:
        row = conn.execute("SELECT received_chunks FROM uploads WHERE id = ?", (upload_id,)).fetchone()
        if not row:
            raise KeyError("upload not found")
        chunks = set(json.loads(row["received_chunks"]))
        chunks.add(chunk_index)
        ordered = sorted(chunks)
        conn.execute(
            "UPDATE uploads SET received_chunks = ?, updated_at = ? WHERE id = ?",
            (json.dumps(ordered), now, upload_id),
        )
        return ordered


def delete_upload(upload_id: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))


# ---- Download Tickets ----

def create_ticket(item_id: int) -> Dict[str, Any]:
    now = time.time()
    expires_at = now + config.TICKET_TTL_SEC
    ticket = secrets.token_urlsafe(24)
    with get_conn() as conn:
        conn.execute("DELETE FROM download_tickets WHERE expires_at < ?", (now,))
        conn.execute(
            "INSERT INTO download_tickets (ticket, item_id, expires_at) VALUES (?, ?, ?)",
            (ticket, item_id, expires_at),
        )
    return {"ticket": ticket, "expires_at": expires_at}


def verify_ticket(ticket: str, item_id: int) -> bool:
    if not ticket:
        return False
    now = time.time()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM download_tickets WHERE ticket = ? AND item_id = ? AND expires_at >= ?",
            (ticket, item_id, now),
        ).fetchone()
        return row is not None
