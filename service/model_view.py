"""Private, read-only view of the current registered reconstruction."""

import json
import math
from pathlib import Path
import re

from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response

FRAME = "campus_xyz_y_up_m"
DIGEST = re.compile(r"[0-9a-f]{64}")


def current(store):
    from reconstruction.hourly import load_current
    return load_current(store)


def valid_voxel(row):
    return (
        isinstance(row, list) and len(row) == 6
        and all(type(value) in (float, int) and math.isfinite(value) for value in row[:3])
        and all(type(value) is int and 0 <= value <= 255 for value in row[3:])
    )


def register(app, store, level_of):
    @app.get("/api/model")
    def model(request: Request, level: str | None = None):
        if level is not None:
            level = level_of(level)
        release = current(store)
        metadata = {
            "schema": 1, "frame": FRAME, "status": "baseline", "version": None,
            "updated_at": None, "source_count": 0, "voxel_m": 0.0,
        }
        if level is not None:
            metadata.update(level=level, voxels=[])
        if release is None:
            return metadata
        manifest, directory = release
        version = manifest["version"]
        etag = f'"{version}-{level or "all"}"'
        headers = {"ETag": etag}
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        metadata.update(
            status="ready" if manifest["voxel_count"] else "baseline",
            version=version, updated_at=manifest["created_at"],
            source_count=manifest["source_count"], voxel_m=manifest["voxel_m"],
        )
        if level is not None and manifest["voxel_count"]:
            try:
                layer = json.loads((directory / "layer.json").read_bytes())
                if layer["schema"] != 1 or layer["frame"] != FRAME:
                    raise ValueError
                metadata["voxels"] = layer["levels"].get(level, [])
                if not isinstance(metadata["voxels"], list) or not all(map(valid_voxel, metadata["voxels"])):
                    raise ValueError
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                raise HTTPException(503, "Фотомодель временно недоступна.") from None
        return JSONResponse(metadata, headers=headers)

    @app.get("/api/model/scene.glb")
    def scene(request: Request, version: str):
        if not DIGEST.fullmatch(version):
            raise HTTPException(404, "Версия модели недоступна.")
        release = current(store)
        if release is None or release[0]["version"] != version:
            raise HTTPException(404, "Версия модели недоступна.")
        artifact = Path(release[1]) / "campus.glb"
        if not artifact.is_file():
            raise HTTPException(503, "Фотомодель временно недоступна.")
        headers = {"ETag": f'"{version}"'}
        if request.headers.get("if-none-match") == headers["ETag"]:
            return Response(status_code=304, headers=headers)
        return FileResponse(artifact, media_type="model/gltf-binary", headers=headers)
