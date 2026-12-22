import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("QD_DATA_DIR", str(BASE_DIR / "data")))
FILES_DIR = DATA_DIR / "files"
TMP_DIR = DATA_DIR / "tmp"
APP_DIR = DATA_DIR / "app"
DB_PATH = DATA_DIR / "drop.db"
STATIC_DIR = BASE_DIR / "static"

# Security
NO_AUTH = os.environ.get("QD_NO_AUTH", "1").strip().lower() in ("1", "true", "yes")
MASTER_PASS = os.environ.get("QD_MASTER_PASS", "").strip()
PAIR_CODE_TTL_SEC = int(os.environ.get("QD_PAIR_CODE_TTL_SEC", "300"))       # 5 min
TICKET_TTL_SEC = int(os.environ.get("QD_TICKET_TTL_SEC", "300"))             # 5 min
RATE_LIMIT_MAX_FAILS = int(os.environ.get("QD_RATE_LIMIT_MAX_FAILS", "5"))
RATE_LIMIT_WINDOW_SEC = int(os.environ.get("QD_RATE_LIMIT_WINDOW_SEC", "600"))

# Quotas & Limits
MAX_FILE_BYTES = int(os.environ.get("QD_MAX_FILE_BYTES", str(200 * 1024 * 1024)))         # 200 MB
DEFAULT_CHUNK_BYTES = int(os.environ.get("QD_CHUNK_BYTES", str(4 * 1024 * 1024)))         # 4 MB
MIN_CHUNK_BYTES = 256 * 1024                                                               # 256 KB
MAX_CHUNK_BYTES = 8 * 1024 * 1024                                                          # 8 MB
MAX_TEXT_BYTES = int(os.environ.get("QD_MAX_TEXT_BYTES", str(256 * 1024)))                 # 256 KB
MAX_STORAGE_BYTES = int(os.environ.get("QD_MAX_STORAGE_BYTES", str(2 * 1024 * 1024 * 1024)))  # 2 GB
MIN_FREE_DISK_BYTES = int(os.environ.get("QD_MIN_FREE_DISK_BYTES", str(3 * 1024 * 1024 * 1024)))  # 3 GB

# Retention
ITEM_TTL_HOURS = int(os.environ.get("QD_ITEM_TTL_HOURS", "24"))
UPLOAD_TTL_HOURS = int(os.environ.get("QD_UPLOAD_TTL_HOURS", "2"))
CLEANUP_INTERVAL_SEC = int(os.environ.get("QD_CLEANUP_INTERVAL_SEC", "600"))  # 10 min

SAFE_IMAGE_MIMES = {
    "image/png",
    "image/jpeg",
    "image/jpg",
    "image/gif",
    "image/webp",
    "image/avif",
}

SAFE_VIDEO_MIMES = {
    "video/mp4",
    "video/webm",
    "video/quicktime",
    "video/x-matroska",
    "video/3gpp",
    "video/ogg",
    "video/x-m4v",
}

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".3gp", ".ogv", ".m4v"}


def classify_upload(filename: str, mime_type: str) -> tuple[str, str]:
    ext = Path(filename or "").suffix.lower()
    m = (mime_type or "").strip().lower()
    if m in SAFE_IMAGE_MIMES:
        return "image", m
    if m in SAFE_VIDEO_MIMES:
        return "video", m
    if ext in IMAGE_EXTS:
        ext_map = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".gif": "image/gif",
            ".webp": "image/webp",
            ".avif": "image/avif",
        }
        return "image", ext_map[ext]
    if ext in VIDEO_EXTS:
        ext_map = {
            ".mp4": "video/mp4",
            ".webm": "video/webm",
            ".mov": "video/quicktime",
            ".mkv": "video/x-matroska",
            ".3gp": "video/3gpp",
            ".ogv": "video/ogg",
            ".m4v": "video/x-m4v",
        }
        return "video", ext_map[ext]
    return "file", m or "application/octet-stream"


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    FILES_DIR.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    APP_DIR.mkdir(parents=True, exist_ok=True)
