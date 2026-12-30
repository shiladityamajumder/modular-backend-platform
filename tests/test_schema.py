"""Send generated input, valid and not, to every endpoint of a running server.

No request may cause a server error, and every response must match the published schema.
"""

import os
import socket
import subprocess
import sys
import time
import uuid
from collections import defaultdict
from http.cookiejar import DefaultCookiePolicy

import httpx
import pytest
import requests
import schemathesis
from hypothesis import HealthCheck, settings
from schemathesis.checks import not_a_server_error
from schemathesis.specs.openapi.checks import (
    content_type_conformance,
    response_schema_conformance,
    status_code_conformance,
)

from app.modules.purchases.service import download_link
from tests.conftest import buy, sell

# The last test looks at what the first one did, so both need the same process.
pytestmark = pytest.mark.xdist_group("schema")


@pytest.fixture(scope="session")
def server(database):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    command = [sys.executable, "-m", "uvicorn", "--factory", "app.main:create_app"]
    process = subprocess.Popen([*command, "--port", str(port), "--log-level", "warning"])
    url = f"http://127.0.0.1:{port}"
    for _ in range(300):
        try:
            httpx.get(f"{url}/health/live")
            break
        except httpx.TransportError:
            time.sleep(0.1)
    yield url
    process.terminate()
    process.wait()


@pytest.fixture
def openapi(server):
    return schemathesis.openapi.from_url(f"{server}/openapi.json")


@pytest.fixture
async def ids(anna, buyer):
    """Ids of things that exist."""
    product = await sell(anna)
    path = f"/my/products/{product['id']}/files"
    file = (await anna.post(path, json={"name": "a.pdf", "size": 5})).json()
    purchase = (await buy(buyer, product)).json()
    return {
        "product_id": product["id"],
        "for_sale": (await sell(anna))["id"],
        "file_id": file["file_id"],
        "purchase_id": purchase["id"],
        "provider": "demo",
        "signature": download_link(uuid.UUID(purchase["id"])).rpartition("/")[2],
    }


@pytest.fixture
def connection():
    """One for all requests. Otherwise Windows can run out of ports."""
    with requests.Session() as session:
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))  # remember none
        yield session


@pytest.fixture(scope="session")
def seen():
    """Every status code that an endpoint returned."""
    return defaultdict(set)


schema = schemathesis.pytest.from_fixture("openapi")


@schema.parametrize()
@settings(
    max_examples=int(os.environ.get("FUZZ_EXAMPLES", "20")),
    deadline=None,
    derandomize=True,
    suppress_health_check=list(HealthCheck),
)
def test_api_matches_its_schema(case, anna, ids, seen, connection):
    for name, value in ids.items():
        if name in case.path_parameters:
            case.path_parameters[name] = value
    if case.operation.path.startswith("/api/v1/products/"):
        # Another one, because the requests for sellers can take theirs off the market.
        case.path_parameters["product_id"] = ids["for_sale"]
    # Logging out would end the session for all other endpoints.
    is_log_out = case.operation.path.endswith("/sessions/current")
    token = "other" if is_log_out else anna.cookies["session"]
    response = case.call(session=connection, headers={"Cookie": f"session={token}"})
    if case.method == case.operation.method.upper():  # methods that do not exist are tried as well
        seen[case.method, case.operation.path].add(response.status_code)
    case.validate_response(
        response,
        checks=(
            not_a_server_error,
            status_code_conformance,
            content_type_conformance,
            response_schema_conformance,
        ),
    )


def test_the_requests_got_past_the_front_door(seen):
    """Otherwise the test above could pass while every answer is "log in first"."""
    assert len(seen) == 19
    for endpoint, statuses in seen.items():
        assert statuses & {200, 201, 202, 204, 302, 400, 409, 410}, endpoint
