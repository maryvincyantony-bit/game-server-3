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

## Player WebSocket state restoration

- Join/reconnect through the controller first; do not send the controller's `INTERNAL_API_TOKEN` to clients.
- Connect to the worker WebSocket URL returned by the controller: `wss://.../ws/{session_id}?player_id={player_id}`.
- On connection, the worker sends `{"type":"session_state","session_id":"...","data":{...}}` before room events. The game client must apply `data` to its own game-state model before resuming play.
- The worker stores a JSON snapshot (maximum 64 KiB) and relays room messages. It is not itself a game engine and cannot interpret game-specific state.

The internal worker routes for session creation, joining, leaving, checkpoint writes and deletion require the shared server-side Bearer token.



## Folder-based HTML worlds

Worlds are uploaded to the controller as ZIP packages. Include the complete game
folder and preserve relative paths:

```text
game.zip
  index.html
  assets/
  scripts/
  levels/
    level-01/
      index.html
    level-02/
      index.html
```

The package may also contain one enclosing game directory with its own
`index.html`. The worker downloads and extracts the package into its local
cache when the controller calls `POST /worlds/load`.

After loading, the worker serves:
- `GET /worlds/{world_id}/content` — game entrypoint.
- `GET /worlds/{world_id}/content/{path}` — HTML, JavaScript, CSS, images and other files.
- `GET /worlds/{world_id}/manifest` — game entrypoint and level manifest.
- `GET /worlds/{world_id}/levels` — available level entrypoints.

Static game files are public content. Keep secrets and private data out of HTML,
JavaScript, and asset packages. The worker handles file delivery and WebSocket
transport; the game code remains responsible for gameplay logic and state rules.
