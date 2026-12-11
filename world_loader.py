"""Download and cache static world ZIPs from the controller's Google Drive index."""
import os
import shutil
import zipfile
from pathlib import Path, PurePosixPath

import httpx
from fastapi import APIRouter, Header, HTTPException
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
            raise HTTPException(415, "World files must be valid ZIP archives")
        staging = CACHE_ROOT / f"{body.world_id}.extracting"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        try:
            file_count = _safe_extract(temp_archive, staging)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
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
        return {
            "loaded": True,
            "cached": False,
            "world_id": body.world_id,
            "archive_bytes": total,
            "files": file_count,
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


@router.get("/worlds/{world_id}/status")
def world_status(world_id: int, authorization: str | None = Header(default=None)):
    _authorize(authorization)
    item = loaded_worlds.get(world_id)
    return {"world_id": world_id, "loaded": bool(item), **(item or {})}
