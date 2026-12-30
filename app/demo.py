"""The payment page of the pretend payment company. It does not exist in production."""

from html import escape
from typing import Any, Literal

from fastapi import APIRouter
from fastapi.responses import HTMLResponse, RedirectResponse

from app.errors import not_found
from app.modules.purchases.service import receive_webhook
from app.providers.payments.demo import Demo

PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Demo payment</title>
<link rel="icon" href="/icon.svg">
<link rel="stylesheet" href="/style.css">
<main class="pay">
  <p class="note">This is a pretend payment page. No money moves.</p>
  <h1>{title}</h1>
  <p class="price">{amount}</p>
  {buttons}
</main>
"""
BUTTONS = """<form method="post" action="/demo/{ref}/pay"><button>Pay</button></form>
  <form method="post" action="/demo/{ref}/cancel"><button class="quiet">Cancel</button></form>"""


def create_router(provider: Demo) -> APIRouter:
    router = APIRouter(prefix="/demo", include_in_schema=False)

    async def find(ref: str) -> dict[str, Any]:
        payment = await provider.find(ref)
        if payment is None:
            raise not_found("Payment")
        return payment

    @router.get("/{ref}")
    async def show(ref: str) -> HTMLResponse:
        payment = await find(ref)
        is_open = payment["status"] == "open"
        page = PAGE.format(
            title=escape(payment["title"]),
            amount=f"{payment['amount'] / 100:.2f} {payment['currency'].upper()}",
            buttons=BUTTONS.format(ref=ref) if is_open else f"<p>Status: {payment['status']}</p>",
        )
        return HTMLResponse(page)

    @router.post("/{ref}/{action}")
    async def finish(ref: str, action: Literal["pay", "cancel"]) -> RedirectResponse:
        payment = await find(ref)
        if payment["status"] == "open":
            status = "paid" if action == "pay" else "expired"
            # What a real company would send over the network.
            await receive_webhook(provider.name, *await provider.change(ref, status))
        return RedirectResponse(payment["return_url"], 303)

    return router
