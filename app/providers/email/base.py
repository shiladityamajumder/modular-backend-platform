from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Message:
    to: str
    subject: str
    text: str
    html: str


class EmailProvider(Protocol):
    async def send(self, message: Message) -> None:
        """Send it, or raise any exception to try again later."""
