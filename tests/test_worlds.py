"""The fake services behave like the real ones where it matters."""

import base64
import json
import urllib.error
import urllib.request

import pytest

from everyway.runner import default_apps
from everyway.scenario import load
from everyway.server import Server, form
from everyway.universe import Universe


@pytest.fixture
def universe():
    return Universe(load("late-delivery"), default_apps())


@pytest.fixture
def ask(universe):
    with Server(universe) as server:

        def ask(method, path, body=None, headers=None, raw=None):
            data = raw if raw is not None else json.dumps(body).encode() if body else None
            kind = "application/x-www-form-urlencoded" if raw is not None else "application/json"
            all_headers = {"Authorization": "Bearer x", "Content-Type": kind, **(headers or {})}
            all_headers = {k: v for k, v in all_headers.items() if v}
            request = urllib.request.Request(server.url + path, data, all_headers, method=method)
            try:
                with urllib.request.urlopen(request) as answer:
                    return answer.status, json.loads(answer.read() or b"null")
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read())

        yield ask


def test_form_bodies():
    text = "amount=5&metadata[order]=9&metadata[a][b]=1&expand[]=x&expand[]=y"
    assert form(text) == {
        "amount": "5", "metadata": {"order": "9", "a][b": "1"}, "expand": ["x", "y"],
    }


def test_refund_rules(ask, universe):
    status, refund = ask("POST", "/v1/refunds", raw=b"charge=ch_ana&amount=1500&metadata[why]=late")
    assert (status, refund["amount"], refund["metadata"]) == (200, 1500, {"why": "late"})
    assert ask("GET", "/v1/charges/ch_ana")[1]["amount_refunded"] == 1500
    status, answer = ask("POST", "/v1/refunds", raw=b"charge=ch_ana&amount=999999")
    assert (status, answer["error"]["code"]) == (400, "amount_too_large")
    ask("POST", "/v1/refunds", raw=b"charge=ch_ana")
    status, answer = ask("POST", "/v1/refunds", raw=b"charge=ch_ana")
    assert (status, answer["error"]["code"]) == (400, "charge_already_refunded")
    assert ask("GET", "/v1/refunds?charge=ch_ana&limit=1")[1]["has_more"] is True
    assert sum(e.data["amount"] for e in universe.world.effects("refund")) == 8900


def test_idempotency_keys(ask, universe):
    key = {"Idempotency-Key": "k1"}
    first = ask("POST", "/v1/refunds", raw=b"charge=ch_ana&amount=100", headers=key)
    again = ask("POST", "/v1/refunds", raw=b"charge=ch_ana&amount=100", headers=key)
    assert first == again
    assert len(universe.world.effects("refund")) == 1
    status, answer = ask("POST", "/v1/refunds", raw=b"charge=ch_ana&amount=200", headers=key)
    assert (status, answer["error"]["type"]) == (400, "idempotency_error")


def test_stripe_pages(ask):
    first = ask("GET", "/v1/charges?limit=1")[1]
    second = ask("GET", f"/v1/charges?limit=1&starting_after={first['data'][0]['id']}")[1]
    assert first["has_more"] and not second["has_more"]
    assert first["data"][0]["id"] != second["data"][0]["id"]


def test_slack_threads_and_errors(ask):
    _, parent = ask("POST", "/api/chat.postMessage", {"channel": "#refunds", "text": "one"})
    ask("POST", "/api/chat.postMessage",
        {"channel": "refunds", "text": "two", "thread_ts": parent["ts"]})
    history = ask("GET", "/api/conversations.history?channel=C02REFUNDS")[1]["messages"]
    assert [(m["text"], m["reply_count"]) for m in history] == [("one", 1)]
    replies = ask("GET", f"/api/conversations.replies?channel=C02REFUNDS&ts={parent['ts']}")[1]
    assert [m["text"] for m in replies["messages"]] == ["one", "two"]
    assert ask("POST", "/api/chat.postMessage", {"channel": "nope", "text": "x"}) == (
        200, {"ok": False, "error": "channel_not_found"})
    assert ask("GET", "/api/users.list", headers={"Authorization": ""})[1]["error"] == "not_authed"


def test_gmail_search_and_send(ask, universe):
    base = "/gmail/v1/users/me"
    hits = ask("GET", base + "/messages?q=from:ana%20is:unread")[1]["messages"]
    assert len(hits) == 1
    mail = ask("GET", f"{base}/messages/{hits[0]['id']}")[1]
    assert "nine days" in base64.urlsafe_b64decode(mail["payload"]["body"]["data"]).decode()
    ask("POST", f"{base}/messages/{hits[0]['id']}/modify", {"removeLabelIds": ["UNREAD"]})
    assert ask("GET", base + "/messages?q=from:ana%20is:unread")[1] == {"resultSizeEstimate": 0}
    raw = base64.urlsafe_b64encode(
        "To: Ana <ana@example.com>\nSubject: Re\n\nHola, señora".encode()).decode()
    ask("POST", base + "/messages/send", {"raw": raw, "threadId": mail["threadId"]})
    assert len(ask("GET", f"{base}/threads/{mail['threadId']}")[1]["messages"]) == 2
    assert universe.world.effects("mail")[0].target == "ana@example.com"
    assert ask("POST", base + "/messages/send", {"raw": "SGk="})[0] == 400


def test_what_is_missing_is_said_out_loud(ask, universe):
    status, answer = ask("GET", "/v1/invoices")
    assert status == 501 and "does not model" in answer["error"]["message"]
    ask("GET", "/v1/charges?created=5")
    ask("GET", "/gmail/v1/users/me/messages?q=older_than:2d")
    assert len(universe.world.gaps) == 3


def test_web_pages_cannot_drive_it(ask, universe):
    assert ask("GET", "/v1/charges", headers={"Origin": "https://evil.example"})[0] == 403
    assert ask("GET", "/v1/charges", headers={"Host": "evil.example"})[0] == 403
    assert not universe.world.steps


def test_mcp(ask, universe):
    def rpc(method, params=None, id=1):
        return ask("POST", "/mcp", {"jsonrpc": "2.0", "id": id, "method": method,
                                    "params": params or {}})[1]

    assert rpc("initialize")["result"]["serverInfo"]["name"] == "everyway"
    tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
    assert "idempotency_key" in tools["stripe_refunds_create"]["inputSchema"]["properties"]
    assert "raw" not in tools["gmail_messages_send"]["inputSchema"]["properties"]

    def use(name, **arguments):
        return rpc("tools/call", {"name": name, "arguments": arguments})["result"]

    assert not use("stripe_refunds_create", charge="ch_ana", amount=100, idempotency_key="a")["isError"]
    use("stripe_refunds_create", charge="ch_ana", amount=100, idempotency_key="a")
    assert len(universe.world.effects("refund")) == 1
    assert use("stripe_refunds_create", charge="nope")["isError"]
    assert not use("gmail_messages_send", to="a@example.com", subject="s", body="b")["isError"]
    assert rpc("nope")["error"]["code"] == -32601
