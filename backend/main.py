import asyncio
import hmac
import io
import json
import logging
import math
import mimetypes
import os
import re
import secrets
import time
import urllib.parse
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import segno
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import cleanup, config, db
from .ws import ws_manager

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("quickdrop")

# Simple in-memory IP rate limiter for /api/pair
_pair_failures: Dict[str, List[float]] = {}


def _client_ip(request: Request) -> str:
    cf_ip = request.headers.get("cf-connecting-ip")
    if cf_ip:
        return cf_ip.strip()
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _check_rate_limit(ip: str) -> None:
    now = time.time()
    window = config.RATE_LIMIT_WINDOW_SEC
    recent = [t for t in _pair_failures.get(ip, []) if now - t < window]
    _pair_failures[ip] = recent
    if len(recent) >= config.RATE_LIMIT_MAX_FAILS:
        retry = int(window - (now - recent[0])) + 1
        raise HTTPException(
            status_code=429,
            detail=f"配对失败次数过多，请 {retry} 秒后再试",
            headers={"Retry-After": str(retry)},
        )


def _record_pair_fail(ip: str) -> None:
    _pair_failures.setdefault(ip, []).append(time.time())


def _clear_pair_fail(ip: str) -> None:
    _pair_failures.pop(ip, None)


def _sanitize_filename(name: str) -> str:
    raw = (name or "").replace("\\", "/").split("/")[-1]
    raw = re.sub(r"[\x00-\x1f\x7f]", "", raw).strip()
    if not raw or raw in (".", ".."):
        return "unnamed.bin"
    return raw[:180]


def _extract_bearer(authorization: Optional[str]) -> str:
    if not authorization:
        return ""
    parts = authorization.strip().split(" ", 1)
    if len(parts) == 2 and parts[0].lower() == "bearer":
        return parts[1].strip()
    return ""


async def require_device(authorization: Optional[str] = Header(default=None)) -> Dict[str, Any]:
    token = _extract_bearer(authorization)
    device = db.get_device_by_token(token)
    if not device:
        raise HTTPException(status_code=401, detail="未登录或设备凭证已失效")
    return device


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not config.MASTER_PASS:
        logger.warning("QD_MASTER_PASS is empty! Set QD_MASTER_PASS in environment for pairing.")
    db.init_db()
    cleanup.run_cleanup_once()
    task = asyncio.create_task(cleanup.cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="QuickDrop", version="1.0.0", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response: Response = await call_next(request)
    response.headers.setdefault("X-Robots-Tag", "noindex, nofollow, noarchive")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


# ---- Pydantic Schemas ----

class PairRequest(BaseModel):
    credential: str = Field(..., min_length=4, max_length=128)
    device_name: str = Field(default="我的设备", max_length=48)
    role: str = Field(default="other", max_length=16)


class AutoJoinRequest(BaseModel):
    device_name: str = Field(default="我的设备", max_length=48)
    role: str = Field(default="other", max_length=16)


class RenameDeviceRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=48)


class TextItemRequest(BaseModel):
    content: str = Field(..., min_length=1)


class UploadInitRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=256)
    size: int = Field(..., gt=0)
    mime_type: str = Field(default="application/octet-stream", max_length=128)
    chunk_size: Optional[int] = Field(default=None)


class PairCodeRequest(BaseModel):
    base_url: Optional[str] = Field(default=None, max_length=256)


# ---- Public / Health / Static / PWA ----

@app.get("/api/health")
async def health():
    stats = cleanup.storage_stats()
    return {
        "ok": True,
        "version": "1.3.1",
        "no_auth": config.NO_AUTH,
        "ttl_hours": config.ITEM_TTL_HOURS,
        "used_bytes": stats["used_bytes"],
        "max_bytes": stats["max_bytes"],
    }


@app.get("/api/app/latest")
async def app_latest():
    meta_path = config.APP_DIR / "version.json"
    apk_path = config.APP_DIR / "quickdrop.apk"
    if not meta_path.exists() or not apk_path.exists():
        return {"available": False, "version_code": 0, "version_name": "0.0.0"}
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {"available": False, "version_code": 0, "version_name": "0.0.0"}
    return {
        "available": True,
        "version_code": int(meta.get("version_code", 1)),
        "version_name": str(meta.get("version_name", "1.0.0")),
        "notes": str(meta.get("notes", "")),
        "sha256": str(meta.get("sha256", "")),
        "apk_size": apk_path.stat().st_size,
        "download_path": "api/app/download",
    }


@app.get("/api/app/download")
async def app_download():
    apk_path = config.APP_DIR / "quickdrop.apk"
    if not apk_path.exists():
        raise HTTPException(status_code=404, detail="尚未上传安卓安装包")
    return FileResponse(
        apk_path,
        media_type="application/vnd.android.package-archive",
        filename="QuickDrop-android.apk",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/")
async def index():
    return FileResponse(
        config.STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/manifest.json")
async def manifest():
    return FileResponse(
        config.STATIC_DIR / "manifest.json",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/sw.js")
async def service_worker():
    return FileResponse(
        config.STATIC_DIR / "sw.js",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "./"},
    )


app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


# ---- Auth & Pairing ----

@app.post("/api/auto-join")
async def auto_join(body: AutoJoinRequest):
    if not config.NO_AUTH:
        raise HTTPException(status_code=403, detail="服务器已开启口令验证")
    dev = db.create_device(body.device_name, body.role)
    return {
        "no_auth": True,
        "device": {
            "id": dev["id"],
            "name": dev["name"],
            "role": dev["role"],
        },
        "token": dev["token"],
        "limits": {
            "max_file_bytes": config.MAX_FILE_BYTES,
            "chunk_bytes": config.DEFAULT_CHUNK_BYTES,
            "max_storage_bytes": config.MAX_STORAGE_BYTES,
            "ttl_hours": config.ITEM_TTL_HOURS,
        },
    }


@app.post("/api/pair")
async def pair_device(body: PairRequest, request: Request):
    ip = _client_ip(request)
    _check_rate_limit(ip)

    cred = body.credential.strip()
    ok = False
    if config.MASTER_PASS and hmac.compare_digest(cred, config.MASTER_PASS):
        ok = True
    elif cred.isdigit() and len(cred) == 6 and db.consume_pair_code(cred):
        ok = True

    if not ok:
        _record_pair_fail(ip)
        raise HTTPException(status_code=403, detail="配对口令或一次性配对码无效")

    _clear_pair_fail(ip)
    dev = db.create_device(body.device_name, body.role)
    return {
        "device": {
            "id": dev["id"],
            "name": dev["name"],
            "role": dev["role"],
        },
        "token": dev["token"],
        "limits": {
            "max_file_bytes": config.MAX_FILE_BYTES,
            "chunk_bytes": config.DEFAULT_CHUNK_BYTES,
            "max_storage_bytes": config.MAX_STORAGE_BYTES,
            "ttl_hours": config.ITEM_TTL_HOURS,
        },
    }


@app.get("/api/me")
async def get_me(device: Dict[str, Any] = Depends(require_device)):
    return {
        "no_auth": config.NO_AUTH,
        "device": device,
        "online": ws_manager.online_devices(),
        "storage": cleanup.storage_stats(),
        "limits": {
            "max_file_bytes": config.MAX_FILE_BYTES,
            "chunk_bytes": config.DEFAULT_CHUNK_BYTES,
            "max_storage_bytes": config.MAX_STORAGE_BYTES,
            "ttl_hours": config.ITEM_TTL_HOURS,
        },
    }


@app.patch("/api/me")
async def rename_me(body: RenameDeviceRequest, device: Dict[str, Any] = Depends(require_device)):
    updated = db.update_device_name(device["id"], body.name)
    if not updated:
        raise HTTPException(status_code=400, detail="设备名称无效")
    return {"device": updated}


@app.post("/api/pair-codes")
async def create_pair_code(
    body: Optional[PairCodeRequest] = None,
    device: Dict[str, Any] = Depends(require_device),
):
    base_url = (body.base_url if body and body.base_url else "").strip()
    if config.NO_AUTH and base_url:
        qr = segno.make(base_url, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="svg", xmldecl=False, scale=5, border=2, dark="#111827", light="#ffffff")
        return {
            "no_auth": True,
            "code": None,
            "expires_at": None,
            "pair_url": base_url,
            "qr_svg": buf.getvalue().decode("utf-8"),
        }
    info = db.create_pair_code(device["id"])
    qr_target = f"{base_url}?pair={info['code']}" if base_url else info["code"]
    qr = segno.make(qr_target, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="svg", xmldecl=False, scale=5, border=2, dark="#111827", light="#ffffff")
    info["no_auth"] = False
    info["qr_svg"] = buf.getvalue().decode("utf-8")
    info["pair_url"] = qr_target
    return info


@app.get("/api/devices")
async def get_devices(device: Dict[str, Any] = Depends(require_device)):
    online_ids = {d["id"] for d in ws_manager.online_devices()}
    devs = db.list_devices()
    for d in devs:
        d["online"] = d["id"] in online_ids
        d["is_current"] = d["id"] == device["id"]
    return {"devices": devs}


@app.delete("/api/devices/{device_id}")
async def revoke_device(device_id: str, device: Dict[str, Any] = Depends(require_device)):
    ok = db.revoke_device(device_id)
    if not ok:
        raise HTTPException(status_code=404, detail="设备不存在或已吊销")
    await ws_manager.kick_device(device_id)
    return {"ok": True}


@app.post("/api/devices/revoke-others")
async def revoke_other_devices(device: Dict[str, Any] = Depends(require_device)):
    other_ids = [d["id"] for d in db.list_devices() if d["id"] != device["id"]]
    count = db.revoke_all_devices(except_device_id=device["id"])
    for did in other_ids:
        await ws_manager.kick_device(did)
    return {"ok": True, "revoked_count": count}


# ---- Items ----

@app.get("/api/items")
async def get_items(
    after_id: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=200),
    category: str = Query(default="all"),
    device: Dict[str, Any] = Depends(require_device),
):
    items = db.list_items(after_id=after_id, limit=limit)
    if category == "text":
        items = [it for it in items if it["kind"] == "text"]
    elif category == "media":
        items = [it for it in items if it["kind"] in ("image", "video")]
    elif category == "file":
        items = [it for it in items if it["kind"] == "file"]
    for it in items:
        if it["kind"] in ("image", "video"):
            it["preview_ticket"] = db.create_ticket(it["id"])["ticket"]
    return {
        "items": items,
        "online": ws_manager.online_devices(),
        "storage": cleanup.storage_stats(),
    }


@app.post("/api/items/text")
async def post_text(body: TextItemRequest, device: Dict[str, Any] = Depends(require_device)):
    if len(body.content.encode("utf-8")) > config.MAX_TEXT_BYTES:
        raise HTTPException(status_code=413, detail=f"文本超出上限（最大 {config.MAX_TEXT_BYTES // 1024} KB）")
    item = db.create_text_item(body.content, device)
    await ws_manager.broadcast({"type": "item_created", "item": item})
    return {"item": item}


@app.post("/api/items/{item_id}/ack")
async def ack_item(item_id: int, device: Dict[str, Any] = Depends(require_device)):
    updated = db.mark_item_delivered(item_id, device["id"])
    if updated:
        await ws_manager.broadcast({"type": "item_updated", "item": updated})
    return {"ok": True, "item": updated}


@app.delete("/api/items/{item_id}")
async def delete_item(item_id: int, device: Dict[str, Any] = Depends(require_device)):
    file_key = db.delete_item(item_id)
    if file_key is None:
        raise HTTPException(status_code=404, detail="条目不存在")
    if file_key:
        (config.FILES_DIR / file_key).unlink(missing_ok=True)
    await ws_manager.broadcast({"type": "item_deleted", "id": item_id, "storage": cleanup.storage_stats()})
    return {"ok": True, "storage": cleanup.storage_stats()}


@app.delete("/api/items")
async def clear_items(device: Dict[str, Any] = Depends(require_device)):
    keys = db.delete_all_items()
    for k in keys:
        (config.FILES_DIR / k).unlink(missing_ok=True)
    await ws_manager.broadcast({"type": "items_cleared", "storage": cleanup.storage_stats()})
    return {"ok": True, "removed_files": len(keys), "storage": cleanup.storage_stats()}


# ---- Chunked Streaming Upload ----

@app.post("/api/uploads/init")
async def upload_init(body: UploadInitRequest, device: Dict[str, Any] = Depends(require_device)):
    if body.size > config.MAX_FILE_BYTES:
        max_mb = config.MAX_FILE_BYTES // (1024 * 1024)
        raise HTTPException(status_code=413, detail=f"单文件不能超过 {max_mb} MB")

    stats = cleanup.storage_stats()
    if stats["used_bytes"] + body.size > config.MAX_STORAGE_BYTES:
        await asyncio.to_thread(cleanup.run_cleanup_once)
        stats = cleanup.storage_stats()
    if stats["used_bytes"] + body.size > config.MAX_STORAGE_BYTES:
        raise HTTPException(status_code=507, detail="服务器暂存配额已满（上限 2 GB），请先清理旧文件")
    if stats["disk_free_bytes"] - body.size < config.MIN_FREE_DISK_BYTES:
        raise HTTPException(status_code=507, detail="VPS 磁盘保护水位已触发，请先清理旧文件")

    chunk_size = body.chunk_size or config.DEFAULT_CHUNK_BYTES
    chunk_size = max(config.MIN_CHUNK_BYTES, min(chunk_size, config.MAX_CHUNK_BYTES))
    total_chunks = math.ceil(body.size / chunk_size)
    filename = _sanitize_filename(body.filename)
    mime_type = (body.mime_type or "").strip().lower()
    if not mime_type or mime_type == "application/octet-stream":
        guessed, _ = mimetypes.guess_type(filename)
        mime_type = guessed or "application/octet-stream"

    upload_id = uuid.uuid4().hex
    part_path = config.TMP_DIR / f"{upload_id}.part"
    part_path.touch()

    rec = db.create_upload(
        upload_id=upload_id,
        device_id=device["id"],
        filename=filename,
        mime_type=mime_type,
        size=body.size,
        chunk_size=chunk_size,
        total_chunks=total_chunks,
    )
    return {
        "upload_id": rec["id"],
        "chunk_size": chunk_size,
        "total_chunks": total_chunks,
        "received_chunks": [],
    }


@app.put("/api/uploads/{upload_id}/chunk/{chunk_index}")
async def upload_chunk(
    upload_id: str,
    chunk_index: int,
    request: Request,
    device: Dict[str, Any] = Depends(require_device),
):
    up = db.get_upload(upload_id)
    if not up or up["device_id"] != device["id"]:
        raise HTTPException(status_code=404, detail="上传会话不存在或已过期")
    if chunk_index < 0 or chunk_index >= up["total_chunks"]:
        raise HTTPException(status_code=400, detail="分片序号越界")

    offset = chunk_index * up["chunk_size"]
    expected = min(up["chunk_size"], up["size"] - offset)
    part_path = config.TMP_DIR / f"{upload_id}.part"
    if not part_path.exists():
        raise HTTPException(status_code=404, detail="临时分片文件已失效，请重新上传")

    written = 0
    with open(part_path, "r+b") as f:
        f.seek(offset)
        async for piece in request.stream():
            if not piece:
                continue
            written += len(piece)
            if written > expected:
                raise HTTPException(status_code=400, detail="分片字节数超出预期")
            f.write(piece)

    if written != expected:
        raise HTTPException(status_code=400, detail=f"分片不完整（收到 {written} / 预期 {expected} 字节）")

    received = db.record_upload_chunk(upload_id, chunk_index)
    return {
        "chunk_index": chunk_index,
        "received_count": len(received),
        "total_chunks": up["total_chunks"],
    }


@app.post("/api/uploads/{upload_id}/complete")
async def upload_complete(upload_id: str, device: Dict[str, Any] = Depends(require_device)):
    up = db.get_upload(upload_id)
    if not up or up["device_id"] != device["id"]:
        raise HTTPException(status_code=404, detail="上传会话不存在")
    if len(up["received_chunks"]) != up["total_chunks"]:
        missing = sorted(set(range(up["total_chunks"])) - set(up["received_chunks"]))
        raise HTTPException(status_code=400, detail=f"尚有分片未完成: {missing[:10]}")

    part_path = config.TMP_DIR / f"{upload_id}.part"
    if not part_path.exists() or part_path.stat().st_size != up["size"]:
        raise HTTPException(status_code=400, detail="合并校验失败：文件大小不匹配")

    file_key = f"{uuid.uuid4().hex}.bin"
    final_path = config.FILES_DIR / file_key
    os.replace(part_path, final_path)
    db.delete_upload(upload_id)

    kind, norm_mime = config.classify_upload(up["filename"], up["mime_type"])
    item = db.create_file_item(
        kind=kind,
        filename=up["filename"],
        mime_type=norm_mime,
        size=up["size"],
        file_key=file_key,
        device=device,
    )
    stats = cleanup.storage_stats()
    await ws_manager.broadcast({"type": "item_created", "item": item, "storage": stats})
    return {"item": item, "storage": stats}


@app.delete("/api/uploads/{upload_id}")
async def upload_cancel(upload_id: str, device: Dict[str, Any] = Depends(require_device)):
    up = db.get_upload(upload_id)
    if up and up["device_id"] == device["id"]:
        db.delete_upload(upload_id)
        (config.TMP_DIR / f"{upload_id}.part").unlink(missing_ok=True)
    return {"ok": True}


# ---- Streaming Range Download & Safe Image Preview ----

@app.post("/api/items/{item_id}/ticket")
async def create_download_ticket(item_id: int, device: Dict[str, Any] = Depends(require_device)):
    row = db.get_item_raw(item_id)
    if not row or not row["file_key"]:
        raise HTTPException(status_code=404, detail="文件不存在或已过期")
    return db.create_ticket(item_id)


def _iter_file_range(path: Path, start: int, length: int, chunk_size: int = 64 * 1024):
    with open(path, "rb") as f:
        f.seek(start)
        remaining = length
        while remaining > 0:
            data = f.read(min(chunk_size, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def _serve_file(item: Dict[str, Any], request: Request, inline_preview: bool) -> Response:
    path = config.FILES_DIR / item["file_key"]
    if not path.exists():
        raise HTTPException(status_code=404, detail="磁盘文件已不存在")

    file_size = path.stat().st_size
    filename = item["filename"] or "download.bin"
    encoded_name = urllib.parse.quote(filename, safe="")
    fallback_name = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "download.bin"

    if inline_preview and item["mime_type"] in (config.SAFE_IMAGE_MIMES | config.SAFE_VIDEO_MIMES):
        media_type = item["mime_type"]
        disposition = f"inline; filename=\"{fallback_name}\"; filename*=UTF-8''{encoded_name}"
    else:
        media_type = "application/octet-stream"
        disposition = f"attachment; filename=\"{fallback_name}\"; filename*=UTF-8''{encoded_name}"

    base_headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": disposition,
        "Cache-Control": "private, max-age=300",
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }

    range_header = request.headers.get("range")
    if range_header and range_header.startswith("bytes="):
        spec = range_header[6:].split(",")[0].strip()
        start_s, _, end_s = spec.partition("-")
        try:
            if start_s == "":
                suffix = int(end_s)
                start = max(0, file_size - suffix)
                end = file_size - 1
            else:
                start = int(start_s)
                end = int(end_s) if end_s else file_size - 1
        except ValueError:
            raise HTTPException(status_code=416, detail="无效 Range")
        if start < 0 or start >= file_size or end < start:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{file_size}"})
        end = min(end, file_size - 1)
        length = end - start + 1
        headers = {
            **base_headers,
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Content-Length": str(length),
        }
        return StreamingResponse(
            _iter_file_range(path, start, length),
            status_code=206,
            media_type=media_type,
            headers=headers,
        )

    headers = {**base_headers, "Content-Length": str(file_size)}
    return StreamingResponse(
        _iter_file_range(path, 0, file_size),
        status_code=200,
        media_type=media_type,
        headers=headers,
    )


@app.get("/api/files/{item_id}/download")
async def download_file(item_id: int, request: Request, ticket: str = Query(default="")):
    if not db.verify_ticket(ticket, item_id):
        raise HTTPException(status_code=403, detail="下载票据无效或已过期，请刷新后重试")
    row = db.get_item_raw(item_id)
    if not row or not row["file_key"]:
        raise HTTPException(status_code=404, detail="文件不存在或已过期")
    return _serve_file(row, request, inline_preview=False)


@app.get("/api/files/{item_id}/preview")
async def preview_file(item_id: int, request: Request, ticket: str = Query(default="")):
    if not db.verify_ticket(ticket, item_id):
        raise HTTPException(status_code=403, detail="预览票据无效或已过期")
    row = db.get_item_raw(item_id)
    if not row or not row["file_key"]:
        raise HTTPException(status_code=404, detail="文件不存在或已过期")
    if row["mime_type"] not in (config.SAFE_IMAGE_MIMES | config.SAFE_VIDEO_MIMES):
        raise HTTPException(status_code=415, detail="不支持内联预览该文件类型")
    return _serve_file(row, request, inline_preview=True)


# ---- WebSocket Realtime Channel ----

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    client = None
    try:
        # First frame must be auth within 10s (keeps token out of URL logs)
        raw = await asyncio.wait_for(ws.receive_text(), timeout=10.0)
        msg = json.loads(raw)
        if msg.get("type") != "auth":
            await ws.close(code=4001, reason="auth required")
            return
        device = db.get_device_by_token(str(msg.get("token") or ""))
        if not device:
            await ws.close(code=4001, reason="invalid token")
            return

        client = await ws_manager.connect(ws, device)
        await ws.send_text(
            json.dumps(
                {
                    "type": "auth_ok",
                    "device": device,
                    "online": ws_manager.online_devices(),
                },
                ensure_ascii=False,
            )
        )

        while True:
            raw_text = await ws.receive_text()
            try:
                data = json.loads(raw_text)
            except json.JSONDecodeError:
                continue
            mtype = data.get("type")
            if mtype == "ping":
                await ws.send_text(json.dumps({"type": "pong", "ts": time.time()}))
            elif mtype == "ack":
                item_id = data.get("item_id")
                if isinstance(item_id, int):
                    updated = db.mark_item_delivered(item_id, device["id"])
                    if updated:
                        await ws_manager.broadcast({"type": "item_updated", "item": updated})
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    except Exception as exc:
        logger.debug("WS closed with error: %s", exc)
    finally:
        if client is not None:
            await ws_manager.disconnect(client)
