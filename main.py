import os
import secrets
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

@app.get("/")
def root():
    return {"name": SERVICE, "status": "online"}

@app.get("/health")
def health():
    return {"status": "ok", "service": SERVICE, "active_sessions": len(sessions)}

@app.get("/status")
def status():
    return {"service": SERVICE, "active_sessions": len(sessions), "capacity": 100}

@app.post("/sessions")
def create_session(body: SessionCreate, authorization: str | None = Header(default=None)):
    check_token(authorization)
    if len(sessions) >= 100:
        raise HTTPException(503, "Server capacity reached")
    session_id = secrets.token_urlsafe(16)
    sessions[session_id] = {"game_id": body.game_id, "player_limit": body.player_limit, "players": 0}
    return {"session_id": session_id, "service": SERVICE}

@app.delete("/sessions/{session_id}")
def remove_session(session_id: str, authorization: str | None = Header(default=None)):
    check_token(authorization)
    if sessions.pop(session_id, None) is None:
        raise HTTPException(404, "Session not found")
    return {"deleted": True}
