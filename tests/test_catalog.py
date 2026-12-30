import uuid
from datetime import timedelta

import pytest
from sqlalchemy import update

from app import providers
from app.db import SessionLocal
from app.modules.catalog.jobs import delete_unused_files
from app.modules.catalog.models import File
from tests.conftest import sell, upload


async def test_from_draft_to_shop(anna, buyer):
    body = {"title": " Book ", "description": "Good\nbook", "price_cents": 1000}
    product = (await anna.post("/my/products", json=body)).json()
    assert (product["title"], product["published"], product["file_name"]) == ("Book", False, None)
    path = f"/my/products/{product['id']}"
    early = await anna.patch(path, json={"published": True})
    assert (early.status_code, early.json()["code"]) == (409, "no_file")
    assert (await buyer.get(f"/products/{product['id']}")).status_code == 404

    await upload(anna, product["id"], b"12345", "Bücher.pdf")
    assert (await anna.patch(path, json={"published": True})).status_code == 200
    shown = (await buyer.get(f"/products/{product['id']}")).json()
    assert shown == {
        "id": product["id"],
        "title": "Book",
        "description": "Good\nbook",
        "price_cents": 1000,
        "currency": "usd",
        "seller_name": "Anna",
        "file_name": "Bücher.pdf",
        "file_size": 5,
    }
    changed = await anna.patch(path, json={"title": "New", "description": None})
    assert (changed.json()["title"], changed.json()["description"]) == ("New", "Good\nbook")


async def test_an_upload_has_to_arrive(anna):
    product = await sell(anna)
    path = f"/my/products/{product['id']}/files"
    started = (await anna.post(path, json={"name": "a.pdf", "size": 5})).json()
    early = await anna.post(f"{path}/{started['file_id']}/finish")
    assert (early.status_code, early.json()["code"]) == (409, "not_uploaded")
    assert (await anna.post(f"{path}/{uuid.uuid4()}/finish")).status_code == 404
    (mine,) = (await anna.get("/my/products")).json()["items"]
    assert mine["file_name"] == "book.pdf"


async def test_unused_files_are_deleted(anna):
    product = await sell(anna)
    path = f"/my/products/{product['id']}/files"
    await anna.post(path, json={"name": "never-sent.pdf", "size": 5})
    await upload(anna, product["id"], b"newer")
    storage = providers.file_storage()
    await delete_unused_files()
    async with SessionLocal.begin() as db:
        count = len((await db.execute(File.__table__.select())).all())
        assert count == 3  # they may still be on their way
        await db.execute(update(File).values(created_at=File.created_at - timedelta(days=2)))
    await delete_unused_files()
    async with SessionLocal() as db:
        (left,) = (await db.execute(File.__table__.select())).all()
    assert await storage.size(f"{product['id']}/{left.id}") == 5
    folder = storage.path(product["id"])
    assert [file.name for file in folder.iterdir()] == [str(left.id)]


async def test_sellers_cannot_touch_products_of_others(anna, new_seller, buyer):
    product = await sell(anna)
    path = f"/my/products/{product['id']}"
    other = await new_seller("Ben")
    assert (await other.get("/my/products")).json()["items"] == []
    for client, status in ((other, 404), (buyer, 401)):
        assert (await client.patch(path, json={"title": "x"})).status_code == status
        body = {"name": "a", "size": 1}
        assert (await client.post(f"{path}/files", json=body)).status_code == status
        assert (await client.post(f"{path}/files/{product['id']}/finish")).status_code == status


@pytest.mark.parametrize(
    "change",
    [
        {"title": ""},
        {"title": "a\nBcc: everyone@example.com"},
        {"title": "x" * 101},
        {"description": "a\x00b"},
        {"price_cents": 99},
        {"price_cents": 1_000_001},
        {"price_cents": 10.5},
    ],
)
async def test_invalid_products(anna, change):
    body = {"title": "Book", "price_cents": 1000} | change
    response = await anna.post("/my/products", json=body)
    assert (response.status_code, response.json()["code"]) == (422, "invalid")


async def test_pages(anna, buyer):
    ids = [(await sell(anna, title=f"Book {i}"))["id"] for i in range(5)]
    seen, cursor = [], None
    while True:
        query = {"limit": 2} | ({"cursor": cursor} if cursor else {})
        page = (await buyer.get("/products", params=query)).json()
        seen += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == ids[::-1]
