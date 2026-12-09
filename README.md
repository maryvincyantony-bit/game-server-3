# Game Server 3

Standalone multiplayer game-server worker for an original game platform. Not affiliated with Roblox and does not implement Roblox protocols.

## Render deployment
- Build: `pip install -r requirements.txt`
- Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Set `SERVICE_NAME=Game-Server-3` and the same strong `INTERNAL_API_TOKEN` on all workers and the controller.

## API
- `GET /health` and `GET /status`
- `POST /sessions` and `DELETE /sessions/{session_id}` (Bearer token required)

The session registry is in memory and resets on restart. This is a backend starter, not a finished real-time game engine.

## Google Drive
Set `GOOGLE_SERVICE_ACCOUNT_JSON` and `GOOGLE_DRIVE_FOLDER_ID` in Render. Share the Drive folder with the service-account email. Use Drive for maps, textures, static assets and backups—not live player traffic or session state.
