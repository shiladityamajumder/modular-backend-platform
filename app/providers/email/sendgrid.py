import httpx

from app.providers.email.base import Message


class SendGrid:
    def __init__(
        self, sender: str, api_key: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._sender = sender
        self._client = httpx.AsyncClient(
            base_url="https://api.sendgrid.com/v3",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=20,
            transport=transport,
        )

    async def send(self, message: Message) -> None:
        off = {"enable": False}
        body = {
            "personalizations": [{"to": [{"email": message.to}]}],
            "from": {"email": self._sender},
            "subject": message.subject,
            "content": [
                {"type": "text/plain", "value": message.text},
                {"type": "text/html", "value": message.html},
            ],
            # Otherwise, download links would go through their servers.
            "tracking_settings": {"click_tracking": {**off, "enable_text": False}},
        }
        (await self._client.post("/mail/send", json=body)).raise_for_status()
