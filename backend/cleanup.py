import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Dict

from . import config, db

logger = logging.getLogger("quickdrop.cleanup")


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Failed to remove %s: %s", path, exc)


def dir_size_bytes(directory: Path) -> int:
    total = 0
    if not directory.exists():
        return 0
    for entry in os.scandir(directory):
        try:
            if entry.is_file(follow_symlinks=False):
                total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            pass
    return total


def storage_stats() -> Dict[str, int]:
    files_used = dir_size_bytes(config.FILES_DIR)
    tmp_used = dir_size_bytes(config.TMP_DIR)
    disk = shutil.disk_usage(str(config.DATA_DIR))
    return {
        "files_bytes": files_used,
        "tmp_bytes": tmp_used,
        "used_bytes": files_used + tmp_used,
        "max_bytes": config.MAX_STORAGE_BYTES,
        "disk_free_bytes": disk.free,
    }


def run_cleanup_once() -> Dict[str, int]:
    now = time.time()
    upload_cutoff = now - config.UPLOAD_TTL_HOURS * 3600
    removed_items = 0
    removed_uploads = 0
    removed_orphans = 0

    with db.get_conn() as conn:
        # 1. Expired items
        expired_rows = conn.execute(
            "SELECT id, file_key FROM items WHERE expires_at <= ?",
            (now,),
        ).fetchall()
        for r in expired_rows:
            if r["file_key"]:
                _safe_unlink(config.FILES_DIR / r["file_key"])
            removed_items += 1
        if expired_rows:
            conn.execute("DELETE FROM items WHERE expires_at <= ?", (now,))

        # 2. Expired download tickets & pair codes
        conn.execute("DELETE FROM download_tickets WHERE expires_at <= ?", (now,))
        conn.execute("DELETE FROM pair_codes WHERE expires_at <= ? OR used = 1", (now,))

        # 3. Stale incomplete uploads
        stale_uploads = conn.execute(
            "SELECT id FROM uploads WHERE updated_at <= ?",
            (upload_cutoff,),
        ).fetchall()
        for r in stale_uploads:
            _safe_unlink(config.TMP_DIR / f"{r['id']}.part")
            removed_uploads += 1
        if stale_uploads:
            conn.execute("DELETE FROM uploads WHERE updated_at <= ?", (upload_cutoff,))

        # 4. Collect live file_keys & upload ids to sweep orphan files
        live_keys = {
            r["file_key"]
            for r in conn.execute("SELECT file_key FROM items WHERE file_key IS NOT NULL").fetchall()
            if r["file_key"]
        }
        live_uploads = {
            f"{r['id']}.part"
            for r in conn.execute("SELECT id FROM uploads").fetchall()
        }

    if config.FILES_DIR.exists():
        for p in config.FILES_DIR.iterdir():
            if p.is_file() and p.name not in live_keys:
                _safe_unlink(p)
                removed_orphans += 1

    if config.TMP_DIR.exists():
        for p in config.TMP_DIR.iterdir():
            if p.is_file() and p.name not in live_uploads:
                try:
                    if now - p.stat().st_mtime > 300:
                        _safe_unlink(p)
                        removed_orphans += 1
                except OSError:
                    pass

    return {
        "removed_items": removed_items,
        "removed_uploads": removed_uploads,
        "removed_orphans": removed_orphans,
    }


async def cleanup_loop() -> None:
    while True:
        try:
            res = await asyncio.to_thread(run_cleanup_once)
            if any(res.values()):
                logger.info("Cleanup finished: %s", res)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Cleanup error: %s", exc)
        await asyncio.sleep(config.CLEANUP_INTERVAL_SEC)
