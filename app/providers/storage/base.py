"""Where files are kept. They never pass through the API: browsers get a signed address."""

import re
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import quote

UPLOAD_SECONDS = 3600
DOWNLOAD_SECONDS = 300


@dataclass(frozen=True)
class Upload:
    url: str
    headers: dict[str, str]
    method: str = "PUT"


class Storage(Protocol):
    @property
    def upload_origin(self) -> str:
        """Where browsers send files to. Empty if that is our own address."""

    async def upload(self, key: str, size: int) -> Upload:
        """An address that accepts one file of exactly this size."""

    async def size(self, key: str) -> int | None:
        """The size of a file, or None if it has not arrived."""

    async def download(self, key: str, filename: str) -> str:
        """An address that works for a few minutes, and saves the file under this name."""

    async def delete(self, key: str) -> None: ...


def attachment(filename: str) -> str:
    """Tell browsers to save the file and not to show it, so that it cannot act as a web page."""
    plain = re.sub(r"[^A-Za-z0-9. _-]", "_", filename)
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(filename, safe='')}"
