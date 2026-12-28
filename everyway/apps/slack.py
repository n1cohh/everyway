"""Slack: channels, messages, threads, reactions and people."""

from __future__ import annotations

from typing import Any

from ..world import World
from . import ApiError, App, whole

BOT = "U0AGENT"


class Slack(App):
    any_method = True  # the Web API takes GET or POST on every method

    def failure(self, error: ApiError) -> tuple[int, dict[str, Any]]:
        # Slack answers 200 with ok: false, except when it rate limits.
        status = error.status if error.status in (429, 503) else 200
        code = {
            "rate_limit": "ratelimited",
            "parameter_missing": "invalid_arguments",
            "parameter_invalid_integer": "invalid_arguments",
        }.get(error.code, error.code)
        return status, {"ok": False, "error": code}


app = Slack("slack", "/api/")

app.outsiders["slack.messages"] = lambda row, text: (
    {**row, "text": f"{row['text']}\n{text}"} if row["user"] != BOT else None
)


# -- seeding -----------------------------------------------------------------


def add_user(w: World, id: str, name: str, email: str | None = None) -> None:
    handle = name.lower().replace(" ", ".")
    w.put(
        "slack.users", id,
        {
            "id": id, "name": handle, "real_name": name, "deleted": False,
            "is_bot": id == BOT,
            "profile": {"real_name": name, "display_name": handle, "email": email},
        },
    )


def add_channel(w: World, id: str, name: str, topic: str = "") -> None:
    w.put(
        "slack.channels", id,
        {
            "id": id, "name": name, "is_channel": True, "is_private": False,
            "is_archived": False, "is_member": True, "created": w.now,
            "topic": {"value": topic}, "purpose": {"value": ""},
        },
    )


def add_message(
    w: World, channel: str, user: str, text: str, thread_ts: str | None = None
) -> dict[str, Any]:
    ts = f"{w.tick()}.{len(w.tables.get('slack.messages', {})) + 1:06d}"
    row = {"type": "message", "channel": channel, "user": user, "text": text, "ts": ts}
    if thread_ts:
        row["thread_ts"] = thread_ts
    return w.put("slack.messages", f"{channel}/{ts}", row)


# -- helpers -----------------------------------------------------------------


def _channel(w: World, p: dict[str, Any]) -> str:
    wanted = str(p.get("channel") or "")
    if not wanted:
        raise ApiError(200, "channel_not_found", "channel is required")
    for id, row in w.tables.get("slack.channels", {}).items():
        if wanted in (id, row["name"], "#" + row["name"]):
            return id
    raise ApiError(200, "channel_not_found", f"No channel {wanted}")


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "channel"}


def _messages(w: World, channel: str, p: dict[str, Any], keep: Any) -> list[dict[str, Any]]:
    oldest = float(p.get("oldest") or 0)
    latest = float(p.get("latest") or "inf")
    return [
        r for r in w.tables.get("slack.messages", {}).values()
        if r["channel"] == channel and keep(r) and oldest < float(r["ts"]) < latest
    ]


def _own(w: World, p: dict[str, Any], error: str) -> tuple[str, dict[str, Any]]:
    channel = _channel(w, p)
    row = w.get("slack.messages", f"{channel}/{p.get('ts')}")
    if row is None:
        raise ApiError(200, "message_not_found", "No such message")
    if row["user"] != BOT:
        raise ApiError(200, error, "Only your own messages")
    return channel, row


# -- operations ----------------------------------------------------------------


@app.op("auth.test", "POST", "/api/auth.test")
def auth_test(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return {
        "ok": True, "url": "https://everyway.slack.com/", "team": "Everyway",
        "user": "agent", "team_id": "T0EVERYWAY", "user_id": BOT, "bot_id": "B0AGENT",
    }


@app.op("conversations.list", "GET", "/api/conversations.list",
        "List channels with their ids and names.",
        optional=("limit", "cursor", "types", "exclude_archived"), limit="integer")
def conversations_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "channels": w.all("slack.channels"), "response_metadata": {"next_cursor": ""}}


@app.op("conversations.history", "GET", "/api/conversations.history",
        "Read a channel's messages, newest first. Thread replies are not included.",
        required=("channel",), optional=("limit", "cursor", "oldest", "latest"), limit="integer")
def conversations_history(w: World, p: dict[str, Any]) -> dict[str, Any]:
    channel = _channel(w, p)
    rows = _messages(w, channel, p, lambda r: r.get("thread_ts") in (None, r["ts"]))[::-1]
    start = whole(p, "cursor", 0) if p.get("cursor") else 0
    limit = max(1, min(whole(p, "limit", 100), 999))
    page = rows[start : start + limit]
    more = len(rows) > start + limit
    out = []
    for r in page:
        row = _public(w.get("slack.messages", f"{channel}/{r['ts']}") or r)
        replies = _messages(w, channel, {}, lambda m, ts=r["ts"]: m.get("thread_ts") == ts)
        if replies:
            row.update(thread_ts=r["ts"], reply_count=len(replies), latest_reply=replies[-1]["ts"])
        out.append(row)
    return {
        "ok": True, "messages": out, "has_more": more,
        "response_metadata": {"next_cursor": str(start + limit) if more else ""},
    }


@app.op("conversations.replies", "GET", "/api/conversations.replies",
        "Read a thread: the parent message and its replies, oldest first.",
        required=("channel", "ts"), optional=("limit", "cursor", "oldest", "latest"),
        limit="integer")
def conversations_replies(w: World, p: dict[str, Any]) -> dict[str, Any]:
    channel, ts = _channel(w, p), str(p.get("ts"))
    rows = _messages(w, channel, p, lambda r: r["ts"] == ts or r.get("thread_ts") == ts)
    if not rows:
        raise ApiError(200, "thread_not_found", "No such thread")
    out = [_public(w.get("slack.messages", f"{channel}/{r['ts']}") or r) for r in rows]
    return {"ok": True, "messages": out, "has_more": False}


@app.op("chat.postMessage", "POST", "/api/chat.postMessage",
        "Post a message to a channel, or to a thread with thread_ts.",
        required=("channel", "text"), optional=("thread_ts",))
def chat_post(w: World, p: dict[str, Any]) -> dict[str, Any]:
    channel = _channel(w, p)
    if not p.get("text"):
        raise ApiError(200, "no_text", "text is required")
    row = add_message(w, channel, BOT, str(p["text"]), p.get("thread_ts"))
    row = w.update("slack.messages", f"{channel}/{row['ts']}", bot_id="B0AGENT")
    name = w.tables["slack.channels"][channel]["name"]
    w.effect("post", channel, f"posted in #{name}: {row['text']}", text=row["text"],
             thread=p.get("thread_ts"))
    return {"ok": True, "channel": channel, "ts": row["ts"], "message": _public(row)}


@app.op("chat.update", "POST", "/api/chat.update", required=("channel", "ts", "text"))
def chat_update(w: World, p: dict[str, Any]) -> dict[str, Any]:
    channel, row = _own(w, p, "cant_update_message")
    row = w.update("slack.messages", f"{channel}/{row['ts']}", text=str(p.get("text", "")))
    return {"ok": True, "channel": channel, "ts": row["ts"], "text": row["text"],
            "message": _public(row)}


@app.op("chat.delete", "POST", "/api/chat.delete", required=("channel", "ts"))
def chat_delete(w: World, p: dict[str, Any]) -> dict[str, Any]:
    channel, row = _own(w, p, "cant_delete_message")
    w.delete("slack.messages", f"{channel}/{row['ts']}")
    return {"ok": True, "channel": channel, "ts": row["ts"]}


@app.op("reactions.add", "POST", "/api/reactions.add",
        "Add an emoji reaction to a message. timestamp is the message's ts.",
        required=("channel", "name", "timestamp"))
def reactions_add(w: World, p: dict[str, Any]) -> dict[str, Any]:
    channel = _channel(w, p)
    key = f"{channel}/{p.get('timestamp')}"
    row = w.get("slack.messages", key)
    if row is None:
        raise ApiError(200, "message_not_found", "No such message")
    reactions = row.get("reactions", [])
    mine = next((r for r in reactions if r["name"] == p.get("name")), None)
    if mine and BOT in mine["users"]:
        raise ApiError(200, "already_reacted", "Already reacted")
    if mine:
        mine["users"].append(BOT)
        mine["count"] += 1
    else:
        reactions.append({"name": p.get("name"), "users": [BOT], "count": 1})
    w.update("slack.messages", key, reactions=reactions)
    return {"ok": True}


@app.op("users.list", "GET", "/api/users.list", "List people in the workspace.",
        optional=("limit", "cursor"), limit="integer")
def users_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "members": w.all("slack.users"), "response_metadata": {"next_cursor": ""}}


@app.op("users.info", "GET", "/api/users.info", required=("user",))
def users_info(w: World, p: dict[str, Any]) -> dict[str, Any]:
    row = w.get("slack.users", str(p.get("user")))
    if row is None:
        raise ApiError(200, "user_not_found", "No such user")
    return {"ok": True, "user": row}


@app.op("users.lookupByEmail", "GET", "/api/users.lookupByEmail", required=("email",))
def users_by_email(w: World, p: dict[str, Any]) -> dict[str, Any]:
    rows = w.all("slack.users", lambda r: r["profile"]["email"] == p.get("email"))
    if not rows:
        raise ApiError(200, "users_not_found", "No such user")
    return {"ok": True, "user": rows[0]}
