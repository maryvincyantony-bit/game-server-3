"""Download, cache, inspect and serve folder-based HTML game worlds.

World packages are ZIP archives uploaded to Google Drive. A package may contain
index.html at its root or one enclosing game folder, plus assets/ and levels/.
"""
import mimetypes
import os
import shutil
import zipfile
from pathlib import Path, PurePosixPath

import httpx
from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

router = APIRouter(tags=["world-loading"])
TOKEN = os.getenv("INTERNAL_API_TOKEN", "")
CONTROLLER_URL = os.getenv(
    "CONTROLLER_URL", "https://game-server-controller.onrender.com"
).rstrip("/")
CACHE_ROOT = Path(os.getenv("WORLD_CACHE_DIR", "/tmp/game-worlds"))
MAX_ARCHIVE_BYTES = int(os.getenv("MAX_WORLD_ARCHIVE_BYTES", str(512 * 1024 * 1024)))
MAX_EXPANDED_BYTES = int(os.getenv("MAX_WORLD_EXPANDED_BYTES", str(2 * 1024 * 1024 * 1024)))
loaded_worlds: dict[int, dict] = {}


class WorldLoadRequest(BaseModel):
    world_id: int = Field(ge=1)
    drive_file_id: str = Field(min_length=5, max_length=200)


def _authorize(value: str | None):
    if not TOKEN:
        raise HTTPException(503, "INTERNAL_API_TOKEN is not configured")
    if value != f"Bearer {TOKEN}":
        raise HTTPException(401, "Unauthorized")


def _safe_extract(archive_path: Path, destination: Path) -> int:
    total = 0
    with zipfile.ZipFile(archive_path) as archive:
        entries = archive.infolist()
        for entry in entries:
            member = PurePosixPath(entry.filename)
            if member.is_absolute() or ".." in member.parts or not member.parts:
                raise ValueError("Archive contains an unsafe path")
            if entry.file_size < 0:
                raise ValueError("Archive contains an invalid file size")
            total += entry.file_size
            if total > MAX_EXPANDED_BYTES:
                raise ValueError("Expanded world exceeds configured size limit")
        archive.extractall(destination)
        return len([entry for entry in entries if not entry.is_dir()])


def _loaded_world(world_id: int) -> tuple[Path, dict]:
    item = loaded_worlds.get(world_id)
    if not item:
        raise HTTPException(404, "World is not loaded on this worker")
    extracted = Path(item["path"]).resolve()
    if not extracted.is_dir():
        raise HTTPException(404, "Cached world files are missing")

    # Accept either a ZIP with index.html at its root or one enclosing game folder.
    if (extracted / "index.html").is_file():
        root = extracted
    else:
        candidates = [
            child for child in extracted.iterdir()
            if child.is_dir() and (child / "index.html").is_file()
        ]
        if len(candidates) != 1:
            raise HTTPException(
                422,
                "World package must contain index.html at its root or in one game folder",
            )
        root = candidates[0]
    return root, item


def _level_entries(root: Path, world_id: int) -> list[dict]:
    levels_dir = root / "levels"
    if not levels_dir.is_dir():
        return []

    entries: list[dict] = []
    for child in sorted(levels_dir.iterdir(), key=lambda p: p.name.casefold()):
        if child.is_dir():
            candidates = [
                child / "index.html",
                child / "level.html",
                child / "main.html",
            ]
            entry = next((p for p in candidates if p.is_file()), None)
            if entry is None:
                html_files = sorted(child.glob("*.html"), key=lambda p: p.name.casefold())
                entry = html_files[0] if html_files else None
            if entry is not None:
                relative = entry.relative_to(root).as_posix()
                entries.append({
                    "level_id": child.name,
                    "name": child.name,
                    "entrypoint": relative,
                    "url": f"/worlds/{world_id}/content/{relative}",
                })
        elif child.is_file() and child.suffix.lower() in {".html", ".htm"}:
            relative = child.relative_to(root).as_posix()
            entries.append({
                "level_id": child.stem,
                "name": child.stem,
                "entrypoint": relative,
                "url": f"/worlds/{world_id}/content/{relative}",
            })
    return entries


@router.post("/worlds/load")
async def load_world(body: WorldLoadRequest, authorization: str | None = Header(default=None)):
    _authorize(authorization)
    CACHE_ROOT.mkdir(parents=True, exist_ok=True)
    target = CACHE_ROOT / str(body.world_id)
    archive_path = CACHE_ROOT / f"{body.world_id}.zip"
    cached = loaded_worlds.get(body.world_id)
    if cached and cached.get("drive_file_id") == body.drive_file_id and target.is_dir():
        return {"loaded": True, "cached": True, "world_id": body.world_id,
                "files": cached["files"]}

    temp_archive = CACHE_ROOT / f"{body.world_id}.zip.part"
    headers = {"Authorization": f"Bearer {TOKEN}"}
    total = 0
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=20.0)) as client:
            async with client.stream(
                "GET",
                f"{CONTROLLER_URL}/storage/files/{body.drive_file_id}/download",
                headers=headers,
            ) as response:
                if response.status_code == 404:
                    raise HTTPException(404, "World archive is not in the controller's Drive index")
                response.raise_for_status()
                declared = int(response.headers.get("content-length", "0") or 0)
                if declared > MAX_ARCHIVE_BYTES:
                    raise HTTPException(413, "World archive exceeds configured download limit")
                with temp_archive.open("wb") as output:
                    async for chunk in response.aiter_bytes(1024 * 1024):
                        total += len(chunk)
                        if total > MAX_ARCHIVE_BYTES:
                            raise HTTPException(413, "World archive exceeds configured download limit")
                        output.write(chunk)

        if not zipfile.is_zipfile(temp_archive):
            raise HTTPException(415, "World packages must be valid ZIP archives containing the game folder")
        staging = CACHE_ROOT / f"{body.world_id}.extracting"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        try:
            file_count = _safe_extract(temp_archive, staging)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise

        # Validate the package before replacing a previously cached copy.
        if not (staging / "index.html").is_file():
            roots = [
                child for child in staging.iterdir()
                if child.is_dir() and (child / "index.html").is_file()
            ]
            if len(roots) != 1:
                shutil.rmtree(staging, ignore_errors=True)
                raise HTTPException(
                    422,
                    "ZIP must contain index.html at its root or inside exactly one game folder",
                )

        if target.exists():
            shutil.rmtree(target)
        staging.replace(target)
        temp_archive.replace(archive_path)
        loaded_worlds[body.world_id] = {
            "drive_file_id": body.drive_file_id,
            "files": file_count,
            "archive_bytes": total,
            "path": str(target),
        }
        root, _ = _loaded_world(body.world_id)
        levels = _level_entries(root, body.world_id)
        return {
            "loaded": True,
            "cached": False,
            "world_id": body.world_id,
            "archive_bytes": total,
            "files": file_count,
            "game_entrypoint": f"/worlds/{body.world_id}/content/index.html",
            "levels_count": len(levels),
            "levels": levels,
        }
    except HTTPException:
        temp_archive.unlink(missing_ok=True)
        raise
    except httpx.HTTPError as exc:
        temp_archive.unlink(missing_ok=True)
        raise HTTPException(502, f"Controller download failed: {type(exc).__name__}")
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        temp_archive.unlink(missing_ok=True)
        raise HTTPException(422, f"World archive could not be loaded: {type(exc).__name__}")


@router.get("/worlds/{world_id}/manifest")
def world_manifest(world_id: int):
    root, item = _loaded_world(world_id)
    levels = _level_entries(root, world_id)
    return {
        "world_id": world_id,
        "loaded": True,
        "game_entrypoint": f"/worlds/{world_id}/content/index.html",
        "levels": levels,
        "files": item["files"],
    }


@router.get("/worlds/{world_id}/levels")
def world_levels(world_id: int):
    root, _ = _loaded_world(world_id)
    levels = _level_entries(root, world_id)
    return {"world_id": world_id, "levels": levels, "count": len(levels)}


def _serve_world_file(world_id: int, file_path: str = "index.html"):
    root, _ = _loaded_world(world_id)
    requested = PurePosixPath(file_path or "index.html")
    if requested.is_absolute() or ".." in requested.parts:
        raise HTTPException(400, "Invalid world file path")
    candidate = (root / Path(*requested.parts)).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        raise HTTPException(400, "Invalid world file path")
    if candidate.is_dir():
        candidate = candidate / "index.html"
    if not candidate.is_file():
        raise HTTPException(404, "World file not found")
    media_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
    return FileResponse(
        candidate,
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.get("/worlds/{world_id}/content")
def world_entrypoint(world_id: int):
    return _serve_world_file(world_id, "index.html")


@router.get("/worlds/{world_id}/content/{file_path:path}")
def world_content(world_id: int, file_path: str):
    return _serve_world_file(world_id, file_path)


@router.get("/worlds/{world_id}/status")
def world_status(world_id: int, authorization: str | None = Header(default=None)):
    _authorize(authorization)
    item = loaded_worlds.get(world_id)
    return {"world_id": world_id, "loaded": bool(item), **(item or {})}
