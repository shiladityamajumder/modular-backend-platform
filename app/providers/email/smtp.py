from email.message import EmailMessage

import aiosmtplib

from app.providers.email.base import Message


class Smtp:
    def __init__(
        self,
        sender: str,
        host: str,
        port: int,
        username: str | None,
        password: str | None,
        starttls: bool,
    ) -> None:
        self._sender = sender
        self._server = {
            "hostname": host,
            "port": port,
            "username": username,
            "password": password,
            "start_tls": starttls,
        }

    async def send(self, message: Message) -> None:
        email = EmailMessage()
        email["From"] = self._sender
        email["To"] = message.to
        email["Subject"] = message.subject
        email.set_content(message.text)
        email.add_alternative(message.html, "html")
        await aiosmtplib.send(email, **self._server, timeout=20)  # type: ignore[arg-type]
