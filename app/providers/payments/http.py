from typing import Any

import httpx

from app.providers.payments.base import ProviderRefused, ProviderUnavailable


async def call(client: httpx.AsyncClient, method: str, path: str, **options: Any) -> dict[str, Any]:
    """Send a request, and sort its failures into worth repeating or not."""
    try:
        response = await client.request(method, path, **options)
    except httpx.TransportError as error:
        raise ProviderUnavailable(type(error).__name__) from error
    if response.status_code >= 500 or response.status_code in (401, 403, 409, 429):
        # With wrong keys (401), a person has to correct the settings. Until then, keep trying.
        raise ProviderUnavailable(f"status {response.status_code}")
    try:
        data: dict[str, Any] = response.json()
    except ValueError:
        raise ProviderUnavailable("no JSON") from None
    if response.is_error:
        error_data = data.get("error") or {}
        raise ProviderRefused(
            str(error_data.get("message") or error_data.get("description") or response.status_code)
        )
    return data
