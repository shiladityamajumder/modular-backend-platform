"""Sell files while everything breaks, and then count the money.

While 300 people buy at the same time, this kills the app, the worker and the database, and the
payment company fails, loses answers, and sends webhooks twice or never. In the end, our ledger
must agree with the payment company to the cent, and everybody who paid must have their file.
See test.env for how to start the stack. This needs nothing but Python and Docker.
"""

import http.client
import json
import os
import random
import re
import ssl
import subprocess
import threading
import time
import urllib.request
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

BUYERS = 300
MAIL = f"http://127.0.0.1:{os.environ.get('MAIL_PORT', '8025')}/api/v1"
STRIPE = f"http://127.0.0.1:{os.environ.get('STRIPE_PORT', '8080')}"
COMPOSE = ["docker", "compose", "--env-file", "docker/test/test.env"]
TLS = ssl._create_unverified_context()  # Caddy signs certificates for localhost itself
API = "/api/v1"
ACCOUNT = {"email": "anna@example.com", "name": "Anna", "password": "correct horse battery"}
cookie = {}
retries = Counter()


def call(method, path, body=None, headers=()):
    headers = {**cookie, **dict(headers)}
    if body is not None and not isinstance(body, bytes):
        headers["Content-Type"] = "application/json"
        body = json.dumps(body)
    connection = http.client.HTTPSConnection("localhost", context=TLS, timeout=15)
    try:
        connection.request(method, path, body, headers)
        response = connection.getresponse()
        content = response.read()
    finally:
        connection.close()
    is_json = "json" in response.headers.get("Content-Type", "")
    return response, json.loads(content) if is_json and content else content


def persist(method, path, body=None, headers=()):
    """Try again until it works, like a patient person. After a refusal, that is no use."""
    for _ in range(120):
        try:
            response, data = call(method, path, body, headers)
        except OSError, http.client.HTTPException:
            retries["no connection"] += 1
        else:
            if response.status < 500:
                assert response.status < 400, (method, path, response.status, data)
                return data
            retries[response.status] += 1
        time.sleep(random.uniform(0.2, 0.8))
    raise AssertionError(f"{method} {path} never worked")


def get(url):
    with urllib.request.urlopen(url, timeout=15) as response:
        return json.load(response)


def compose(*command):
    return subprocess.run([*COMPOSE, *command], capture_output=True, text=True, check=True).stdout


def sql(query):
    shell = ("exec", "-T", "db", "psql", "-U", "app", "-Atc", query)
    return compose(*shell).strip()


def prepare():
    for _ in range(60):
        try:
            response, data = call("POST", f"{API}/accounts", ACCOUNT)
            break
        except OSError:
            time.sleep(1)
    assert response.status == 201, data
    cookie["Cookie"] = response.headers["Set-Cookie"].partition(";")[0]
    book = {"title": "Book", "price_cents": 1999}
    product = persist("POST", f"{API}/my/products", book)["id"]
    files = f"{API}/my/products/{product}/files"
    content = os.urandom(3_000_000)  # more than other requests may have
    upload = persist("POST", files, {"name": "book.pdf", "size": len(content)})
    persist("PUT", upload["url"].removeprefix("https://localhost"), content)
    persist("POST", f"{files}/{upload['file_id']}/finish")
    persist("PATCH", f"{API}/my/products/{product}", {"published": True})
    return product, content


def shop(number, product):
    """Buy, and most of the time pay. A third of the buyers want their money back."""
    time.sleep(random.uniform(0, 20))
    email, key = {"email": f"buyer{number}@example.com"}, {"Idempotency-Key": uuid.uuid4().hex}
    purchase = persist("POST", f"{API}/products/{product}/purchases", email, key)
    if number % 10 == 0:
        return "left"
    ref = purchase["checkout_url"].rpartition("/")[2]
    urllib.request.urlopen(f"{STRIPE}/pay/{ref}", data=b"", timeout=15).close()
    if number % 3:
        return "kept"
    path = f"{API}/purchases/{purchase['id']}"
    while persist("GET", path)["status"] == "pending":
        time.sleep(1)
    persist("POST", f"{API}/my/sales/{purchase['id']}/refund")
    return "refunded"


def break_things(done):
    """Kill without a warning. Docker starts the containers again."""
    victims = ["app", "worker", "db"]
    count = 0
    while not done.wait(3):
        victim = victims[count % len(victims)]
        if victim == "db":
            compose("restart", "--timeout", "0", "db")
        else:
            subprocess.run([*COMPOSE, "exec", "-T", victim, "sh", "-c", "kill -9 -1"], check=False)
        count += 1
        print(f"killed the {victim}")
    return count


def settle():
    """Wait until no purchase that was paid is still on its way."""
    for _ in range(90):
        money = get(f"{STRIPE}/money")
        states = dict(
            line.split("|")
            for line in sql("SELECT status, count(*) FROM purchases GROUP BY 1").split()
        )
        finished = int(states.get("paid", 0)) + int(states.get("refunded", 0))
        # A killed worker holds its job for three minutes. Waiting is not what we test here.
        sql("UPDATE jobs SET run_at = now() WHERE run_at > now() + interval '1 second'")
        if (
            finished == money["payments"]
            and "refunding" not in states
            and sql("SELECT count(*) FROM jobs") == "0"
        ):
            return money, states
        time.sleep(1)
    raise AssertionError(f"not settled: {money} {states}")


def main():
    product, content = prepare()
    print("the shop is open")
    started = time.monotonic()
    done = threading.Event()
    with ThreadPoolExecutor(BUYERS + 1) as pool:
        killer = pool.submit(break_things, done)
        try:
            buyers = [pool.submit(shop, number, product) for number in range(BUYERS)]
            results = Counter(buyer.result() for buyer in buyers)
        finally:
            done.set()
    print(f"{time.monotonic() - started:.0f} s until everybody was finished")
    money, states = settle()

    ledger = int(
        sql("SELECT sum(amount_cents) FROM ledger_entries WHERE account = 'provider:stripe'")
    )
    everything = int(sql("SELECT sum(amount_cents) FROM ledger_entries"))
    mails = Counter()
    for start in range(0, 2 * BUYERS, 200):
        page = get(f"{MAIL}/messages?start={start}&limit=200")
        for mail in page["messages"]:
            mails[mail["To"][0]["Address"], mail["Subject"]] += 1
    paid = [number for number in range(BUYERS) if number % 10]
    downloads = {address for address, subject in mails if subject == "Your download: Book"}
    kept = {f"buyer{number}@example.com" for number in paid if number % 3}
    notices = {address for address, subject in mails if subject == "Refund: Book"}
    refunded = {f"buyer{number}@example.com" for number in paid if number % 3 == 0}

    asked = compose("logs", "--no-log-prefix", "worker").count('"source": "check"')
    print(f"\n{BUYERS} buyers: {results['left']} left, {results['kept']} bought, ", end="")
    print(f"{results['refunded']} got their money back.")
    print(f"Meanwhile: {killer.result()} kills, {retries.total()} repeated requests.")
    print(f"  the payment company holds   {money['total'] / 100:.2f}")
    print(f"  our ledger says             {ledger / 100:.2f}")
    print(f"  second payments or refunds  {money['duplicate_checkouts'] + money['refunded_twice']}")
    print(f"  buyers without their file   {len(kept - downloads)}")
    print(f"  changes without a webhook   {asked}, found by asking")
    print(f"  emails that came twice      {sum(count - 1 for count in mails.values())}")
    assert ledger == money["total"], "the ledger is wrong"
    assert everything == 0
    assert money["duplicate_checkouts"] == money["refunded_twice"] == 0
    assert money["refunds"] == int(states["refunded"]) == results["refunded"]
    # Those who were refunded very quickly get no link, because it would not work.
    assert kept <= downloads, kept - downloads
    assert notices == refunded, notices ^ refunded
    assert retries[500] == 0, "a restart is not a server error"

    mail = get(f"{MAIL}/search?query=to:buyer1@example.com")["messages"][0]
    text = get(f"{MAIL}/message/{mail['ID']}")["Text"]
    link = re.search(r"https://localhost(\S+)", text)[1]
    response, _ = call("GET", link)
    assert response.status == 302
    _, received = call("GET", response.headers["Location"].removeprefix("https://localhost"))
    assert received == content, "the file is different"
    for path in ("/metrics", "/health/ready", "/docs", "/demo/x"):
        assert call("GET", path)[0].status == 404, path
    print("Correct: every cent and every file is where it belongs.")


if __name__ == "__main__":
    main()
