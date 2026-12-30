import json
import logging
from typing import Dict, List, Set, Any
from fastapi import WebSocket

logger = logging.getLogger("websockets")

class WebSocketConnectionManager:
    def __init__(self):
        # Store active connections: channel_name -> Set[WebSocket]
        self.active_connections: Dict[str, Set[WebSocket]] = {
            "all": set(),
            "orders": set(),
            "kitchen": set(),
            "tables": set(),
            "rooms": set(),
            "billing": set(),
        }
        # Connection metadata: WebSocket -> dict
        self.connection_meta: Dict[WebSocket, Dict[str, Any]] = {}

    async def connect(self, websocket: WebSocket, channels: List[str] = None, user_info: Dict[str, Any] = None):
        await websocket.accept()
        self.active_connections["all"].add(websocket)
        self.connection_meta[websocket] = user_info or {}
        
        target_channels = channels or ["orders", "kitchen", "tables", "rooms", "billing"]
        for ch in target_channels:
            if ch in self.active_connections:
                self.active_connections[ch].add(websocket)
        
        logger.info(f"WebSocket client connected. Total clients: {len(self.active_connections['all'])}")

    def disconnect(self, websocket: WebSocket):
        for ch, conns in self.active_connections.items():
            if websocket in conns:
                conns.remove(websocket)
        if websocket in self.connection_meta:
            del self.connection_meta[websocket]
        logger.info(f"WebSocket client disconnected. Total clients: {len(self.active_connections['all'])}")

    async def broadcast(self, event_name: str, data: Any, channel: str = "all", sender_socket: WebSocket = None):
        payload = {
            "event": event_name,
            "channel": channel,
            "data": data,
        }
        message = json.dumps(payload, default=str)
        target_sockets = self.active_connections.get(channel, self.active_connections["all"])
        
        disconnected_sockets = []
        for socket in target_sockets:
            if socket == sender_socket:
                continue
            try:
                await socket.send_text(message)
            except Exception as e:
                logger.warning(f"Error sending message to websocket: {e}")
                disconnected_sockets.append(socket)
        
        for dead_socket in disconnected_sockets:
            self.disconnect(dead_socket)

    async def broadcast_to_role(
        self,
        event_name: str,
        data: Any,
        target_roles: List[str],
        channel: str = "kitchen",
        sender_socket: WebSocket = None,
    ) -> int:
        """Broadcast a WebSocket event to all connected clients matching any role in target_roles."""
        allowed = {r.lower() for r in target_roles}
        payload = {
            "event": event_name,
            "channel": channel,
            "data": data,
        }
        message = json.dumps(payload, default=str)

        delivered = 0
        disconnected_sockets = []
        for socket in list(self.active_connections.get("all", set())):
            if socket == sender_socket:
                continue
            meta = self.connection_meta.get(socket) or {}
            role = str(meta.get("role") or "").lower()
            if role not in allowed:
                continue
            try:
                await socket.send_text(message)
                delivered += 1
            except Exception as e:
                logger.warning(f"Error sending role message to websocket: {e}")
                disconnected_sockets.append(socket)

        for dead_socket in disconnected_sockets:
            self.disconnect(dead_socket)
        return delivered

manager = WebSocketConnectionManager()
