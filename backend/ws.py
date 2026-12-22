import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Set

from fastapi import WebSocket


@dataclass(eq=False)
class ClientConn:
    ws: WebSocket
    device_id: str
    device_name: str
    device_role: str
    connected_at: float


class ConnectionManager:
    def __init__(self) -> None:
        self._clients: Set[ClientConn] = set()
        self._lock = asyncio.Lock()

    async def connect(self, ws: WebSocket, device: Dict[str, Any]) -> ClientConn:
        client = ClientConn(
            ws=ws,
            device_id=device["id"],
            device_name=device["name"],
            device_role=device["role"],
            connected_at=time.time(),
        )
        async with self._lock:
            self._clients.add(client)
        await self.broadcast_presence()
        return client

    async def disconnect(self, client: ClientConn) -> None:
        async with self._lock:
            self._clients.discard(client)
        await self.broadcast_presence()

    async def kick_device(self, device_id: str) -> None:
        async with self._lock:
            targets = [c for c in self._clients if c.device_id == device_id]
        for c in targets:
            try:
                await c.ws.close(code=4001, reason="device revoked")
            except Exception:
                pass

    def online_devices(self) -> List[Dict[str, Any]]:
        seen: Dict[str, Dict[str, Any]] = {}
        for c in list(self._clients):
            seen[c.device_id] = {
                "id": c.device_id,
                "name": c.device_name,
                "role": c.device_role,
                "connected_at": c.connected_at,
            }
        return list(seen.values())

    async def broadcast(self, payload: Dict[str, Any]) -> None:
        msg = json.dumps(payload, ensure_ascii=False)
        dead: List[ClientConn] = []
        for c in list(self._clients):
            try:
                await c.ws.send_text(msg)
            except Exception:
                dead.append(c)
        if dead:
            async with self._lock:
                for c in dead:
                    self._clients.discard(c)

    async def broadcast_presence(self) -> None:
        await self.broadcast({"type": "presence", "online": self.online_devices()})


ws_manager = ConnectionManager()
