"""A payment company on a bad day, for chaos.py.

It works like Stripe, but one request in five fails, half of those only after the work was done.
Its webhooks arrive once, several times, late or never.
"""

import asyncio
import contextlib
import random

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response

from tests.fakes import FakeStripe

stripe = FakeStripe()
app = FastAPI()
tasks = set()
# Through Caddy, like the real ones. It has a certificate for `localhost` that it made itself.
shop = httpx.AsyncClient(base_url="https://caddy", headers={"Host": "localhost"}, verify=False)


async def send(webhook):
    headers, body = webhook
    for _ in range(random.choice([0, 1, 1, 2, 5])):
        await asyncio.sleep(random.uniform(0, 1))
        # While the shop is being restarted, the message is lost.
        with contextlib.suppress(httpx.TransportError):
            await shop.post(
                "/api/v1/webhooks/stripe",
                content=body,
                headers=headers,
                extensions={"sni_hostname": "localhost"},
            )


def later(webhook):
    task = asyncio.create_task(send(webhook))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


@app.post("/pay/{ref}", status_code=204)
async def pay(ref: str):
    if stripe.sessions[ref]["status"] == "open":
        later(await stripe.pay(ref))


@app.get("/money")
async def money():
    """How much this company holds for the shop."""
    paid = {
        s["payment_intent"]: s for s in stripe.sessions.values() if s["payment_status"] == "paid"
    }
    back = [refund["payment_intent"] for refund in stripe.refunds.values()]
    return {
        "payments": len(paid),
        "refunds": len(back),
        "refunded_twice": len(back) - len(set(back)),
        "checkouts": len({s["client_reference_id"] for s in stripe.sessions.values()}),
        "duplicate_checkouts": len(stripe.sessions)
        - len({s["client_reference_id"] for s in stripe.sessions.values()}),
        "total": sum(s["amount_total"] for s in paid.values())
        - sum(refund["amount"] for refund in stripe.refunds.values()),
    }


@app.api_route("/v1/{path:path}", methods=["GET", "POST"])
async def api(request: Request):
    luck = random.random()
    if luck < 0.1:
        return Response(status_code=500)
    query = httpx.Request(
        request.method, str(request.url), headers=request.headers.raw, content=await request.body()
    )
    answer = stripe.answer(query)
    if request.method == "POST" and request.url.path == "/v1/refunds" and answer.is_success:
        later(await stripe.finish_refund(answer.json()["payment_intent"]))
    if luck < 0.2:
        return Response(status_code=500)
    return Response(answer.content, answer.status_code, media_type="application/json")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8080, log_level="warning")
