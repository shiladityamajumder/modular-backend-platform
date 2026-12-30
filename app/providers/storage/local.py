"""A folder on this computer. `app/files.py` answers the addresses that this creates."""

import asyncio
import hashlib
import hmac
import time
from pathlib import Path
from urllib.parse import urlencode

from app.providers.storage.base import DOWNLOAD_SECONDS, UPLOAD_SECONDS, Upload


class Local:
    upload_origin = ""

    def __init__(self, folder: Path, secret: str, public_url: str) -> None:
        self._folder = folder.resolve()
        self._secret = secret.encode()
        self._public_url = public_url

    def path(self, key: str) -> Path:
        path = (self._folder / key).resolve()
        if not path.is_relative_to(self._folder):
            raise ValueError("outside the folder")
        return path

    def _signature(self, action: str, key: str, expires: str, detail: str) -> str:
        text = "\n".join(("file", action, key, expires, detail))
        return hmac.new(self._secret, text.encode(), hashlib.sha256).hexdigest()

    def _url(self, action: str, key: str, seconds: int, detail: str) -> str:
        expires = str(int(time.time()) + seconds)
        signature = self._signature(action, key, expires, detail)
        query = urlencode({"expires": expires, "detail": detail, "signature": signature})
        return f"{self._public_url}/files/{key}?{query}"

    def is_valid(self, action: str, key: str, expires: str, detail: str, signature: str) -> bool:
        expected = self._signature(action, key, expires, detail)
        return (
            signature.isascii()
            and hmac.compare_digest(expected, signature)
            and int(expires) > time.time()
        )

    async def upload(self, key: str, size: int) -> Upload:
        return Upload(self._url("upload", key, UPLOAD_SECONDS, str(size)), {})

    async def size(self, key: str) -> int | None:
        path = self.path(key)
        return path.stat().st_size if path.is_file() else None

    async def download(self, key: str, filename: str) -> str:
        return self._url("download", key, DOWNLOAD_SECONDS, filename)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self.path(key).unlink, missing_ok=True)
