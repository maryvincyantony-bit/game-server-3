import os
import secrets
import psutil
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

SERVICE = os.getenv("SERVICE_NAME", "Game Server")
TOKEN = os.getenv("INTERNAL_API_TOKEN", "")
app = FastAPI(title=SERVICE, version="0.1.0")
sessions: dict[str, dict] = {}

def check_token(authorization: str | None):
    if not TOKEN:
        raise HTTPException(503, "INTERNAL_API_TOKEN is not configured")
    if authorization != f"Bearer {TOKEN}":
        raise HTTPException(401, "Unauthorized")

class SessionCreate(BaseModel):
    game_id: str = Field(min_length=1, max_length=100)
    player_limit: int = Field(default=20, ge=1, le=100)

class PlayerRequest(BaseModel):
    player_id: str = Field(min_length=1, max_length=100)


class StateRequest(BaseModel):
    data: dict = Field(default_factory=dict)


@app.get("/")
def root():
    return {"name": SERVICE, "status": "online"}

@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE, "active_sessions": len(sessions)}

@app.get("/status")
def status():
    return {
        "service": SERVICE,
        "active_sessions": len(sessions),
        "active_players": sum(len(s["players"]) for s in sessions.values()),
        "capacity": 100,
        "cpu_percent": psutil.cpu_percent(interval=None),
        "memory_percent": psutil.virtual_memory().percent,
    }

@app.post("/sessions")
def create_session(body: SessionCreate, authorization: str | None = Header(default=None)):
    check_token(authorization)
    if len(sessions) >= 100:
        raise HTTPException(503, "Server capacity reached")
    session_id = secrets.token_urlsafe(16)
    sessions[session_id] = {"game_id": body.game_id, "player_limit": body.player_limit, "players": [], "state": {}}
    return {"session_id": session_id, "service": SERVICE}

@app.post("/sessions/{session_id}/join")
def join_session(session_id: str, body: PlayerRequest, authorization: str | None = Header(default=None)):
    check_token(authorization)
    session = sessions.get(session_id)
    if session is None:
        raise HTTPException(404, "Session not found")
    if body.player_id in session["players"]:
        return {"joined": True, "already_joined": True, "player_count": len(session["players"])}
    if len(session["players"]) >= session["player_limit"]:
        raise HTTPException(409, "Session is full")
    session["players"].append(body.player_id)
    return {"joined": True, "player_count": len(session["players"]), "player_limit": session["player_limit"]}

@app.post("/sessions/{session_id}/leave")
def leave_session(session_id: str, body: PlayerRequest, authorization: str | None = Header(default=None)):
    check_token(authorization)
    session = sessions.get(session_id)
    if session is None:
        raise HTTPException(404, "Session not found")
    if body.player_id not in session["players"]:
        raise HTTPException(404, "Player not in session")
    session["players"].remove(body.player_id)
    return {"left": True, "player_count": len(session["players"])}


@app.post("/sessions/{session_id}/state")
def save_session_state(session_id: str, body: StateRequest, authorization: str | None = Header(default=None)):
    check_token(authorization)
    session = sessions.get(session_id)
    if session is None:
        raise HTTPException(404, "Session not found")
    encoded = json.dumps(body.data, separators=(",", ":")).encode("utf-8")
    if len(encoded) > 65536:
        raise HTTPException(413, "State exceeds 65536 bytes")
    session["state"] = body.data
    return {"saved": True, "session_id": session_id, "max_bytes": 65536}

@app.get("/sessions/{session_id}/state")
def get_session_state(session_id: str, authorization: str | None = Header(default=None)):
    check_token(authorization)
    session = sessions.get(session_id)
    if session is None:
        raise HTTPException(404, "Session not found")
    return {"session_id": session_id, "data": session.get("state", {})}

@app.delete("/sessions/{session_id}")
def remove_session(session_id: str, authorization: str | None = Header(default=None)):
    check_token(authorization)
    if sessions.pop(session_id, None) is None:
        raise HTTPException(404, "Session not found")
    return {"deleted": True}


# Prototype real-time relay. Clients connect directly to the worker URL returned
# by the controller, using ws:// or wss:// as appropriate.
import json
from fastapi import WebSocket, WebSocketDisconnect

room_connections: dict[str, set[WebSocket]] = {}

async def broadcast_room(session_id: str, message: dict):
    peers = list(room_connections.get(session_id, set()))
    stale = []
    for peer in peers:
        try:
            await peer.send_json(message)
        except Exception:
            stale.append(peer)
    for peer in stale:
        room_connections.get(session_id, set()).discard(peer)

@app.websocket("/ws/{session_id}")
async def realtime_game_socket(websocket: WebSocket, session_id: str):
    player_id = (websocket.query_params.get("player_id") or "").strip()
    session = sessions.get(session_id)
    if not session or not player_id or len(player_id) > 100:
        await websocket.close(code=4404)
        return
    if player_id not in session["players"] and len(session["players"]) >= session["player_limit"]:
        await websocket.close(code=4409)
        return

    await websocket.accept()
    # Send the current authoritative session snapshot before room events so a
    # reconnecting client can rebuild its local game state immediately.
    await websocket.send_json({
        "type": "session_state",
        "session_id": session_id,
        "data": session.get("state", {}),
    })
    if player_id not in session["players"]:
        session["players"].append(player_id)
    room_connections.setdefault(session_id, set()).add(websocket)
    await broadcast_room(session_id, {"type": "player_joined", "player_id": player_id,
                                      "player_count": len(session["players"])})
    try:
        while True:
            raw = await websocket.receive_text()
            if len(raw.encode("utf-8")) > 16384:
                await websocket.send_json({"type": "error", "message": "Message too large"})
                continue
            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                await websocket.send_json({"type": "error", "message": "Invalid JSON"})
                continue
            if not isinstance(message, dict):
                await websocket.send_json({"type": "error", "message": "Message must be a JSON object"})
                continue

            kind = message.get("type")
            if kind == "ping":
                await websocket.send_json({"type": "pong"})
                continue
            if kind == "state" and isinstance(message.get("data"), dict):
                outgoing = {"type": "state", "player_id": player_id, "data": message["data"]}
            elif kind == "chat" and isinstance(message.get("text"), str) and len(message["text"]) <= 500:
                outgoing = {"type": "chat", "player_id": player_id, "text": message["text"]}
            else:
                await websocket.send_json({"type": "error", "message": "Use type=state with object data, type=chat with text, or type=ping"})
                continue
            await broadcast_room(session_id, outgoing)
    except WebSocketDisconnect:
        pass
    finally:
        room_connections.get(session_id, set()).discard(websocket)
        if player_id in session["players"]:
            session["players"].remove(player_id)
        if not room_connections.get(session_id):
            room_connections.pop(session_id, None)
        await broadcast_room(session_id, {"type": "player_left", "player_id": player_id,
                                           "player_count": len(session["players"])})


# Drive-backed world cache and loading endpoints.
from world_loader import router as world_router
app.include_router(world_router)
