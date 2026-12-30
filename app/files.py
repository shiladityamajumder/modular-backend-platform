"""Receives and sends files, only if they are stored on this computer.

With S3, browsers talk to the storage directly, and this is not used.
"""

import asyncio
import uuid
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse

from app.errors import Problem
from app.providers.storage.base import attachment
from app.providers.storage.local import Local


def create_router(storage: Local) -> APIRouter:
    router = APIRouter(prefix="/files", include_in_schema=False)

    def check(action: str, key: str, expires: str, detail: str, signature: str) -> Path:
        if not storage.is_valid(action, key, expires, detail, signature):
            raise Problem(403, "invalid_link", "This link is not valid, or no longer.")
        return storage.path(key)

    @router.put("/{key:path}", status_code=204)
    async def upload(key: str, expires: str, detail: str, signature: str, request: Request) -> None:
        path = check("upload", key, expires, detail, signature)
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        size = int(detail)
        received = 0
        # Under another name until it is complete, so nobody can download half a file.
        partial = path.with_name(f"{path.name}.{uuid.uuid4().hex}")
        try:
            with await asyncio.to_thread(partial.open, "wb") as file:
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > size:
                        break
                    await asyncio.to_thread(file.write, chunk)
            if received != size:
                raise Problem(400, "wrong_size", f"Expected exactly {size} bytes.")
            await asyncio.to_thread(partial.replace, path)
        finally:
            await asyncio.to_thread(partial.unlink, missing_ok=True)

    @router.get("/{key:path}")
    async def download(key: str, expires: str, detail: str, signature: str) -> FileResponse:
        path = check("download", key, expires, detail, signature)
        if not await asyncio.to_thread(path.is_file):
            raise Problem(404, "not_found", "File not found.")
        headers = {"Content-Disposition": attachment(detail), "Cache-Control": "private, no-store"}
        return FileResponse(path, media_type="application/octet-stream", headers=headers)

    return router
