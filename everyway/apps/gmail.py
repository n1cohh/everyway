"""Gmail: messages, threads, search, labels and sending."""

from __future__ import annotations

import base64
import binascii
import shlex
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from typing import Any

from ..world import World
from . import ApiError, App, whole

ME = "support@northwind.example"
_SYSTEM = ("INBOX", "SENT", "UNREAD", "STARRED", "IMPORTANT", "TRASH", "SPAM", "DRAFT")


class Gmail(App):
    def failure(self, error: ApiError) -> tuple[int, dict[str, Any]]:
        reason = {
            400: "invalidArgument", 404: "notFound", 429: "rateLimitExceeded",
        }.get(error.status, "backendError")
        status = {
            400: "INVALID_ARGUMENT", 404: "NOT_FOUND", 429: "RESOURCE_EXHAUSTED",
        }.get(error.status, "UNAVAILABLE")
        return error.status, {
            "error": {
                "code": error.status, "message": error.message, "status": status,
                "errors": [{"message": error.message, "domain": "global", "reason": reason}],
            }
        }


app = Gmail("gmail", "/gmail/v1/")

app.outsiders["gmail.messages"] = lambda row, text: (
    {**row, "body": f"{row['body']}\n\n{text}"} if "SENT" not in row["labelIds"] else None
)

_USER = "/gmail/v1/users/{userId}"


# -- seeding -----------------------------------------------------------------


def add_mail(
    w: World,
    sender: str,
    to: str,
    subject: str,
    body: str,
    thread: str | None = None,
    labels: tuple[str, ...] = ("INBOX", "UNREAD"),
    cc: str = "",
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    id = w.new_id("18f0c0de")
    row = {
        "id": id, "threadId": thread or id, "labelIds": list(labels), "from": sender,
        "to": to, "cc": cc, "subject": subject, "body": body, "date": w.tick(),
        "messageId": f"<{id}@mail.everyway.example>", "extra": headers or {},
    }
    return w.put("gmail.messages", id, row)


# -- helpers -----------------------------------------------------------------


def _b64(text: str | bytes) -> str:
    data = text.encode() if isinstance(text, str) else text
    return base64.urlsafe_b64encode(data).decode()


def _mime(row: dict[str, Any]) -> EmailMessage:
    mail = EmailMessage()
    mail["From"], mail["To"], mail["Subject"] = row["from"], row["to"], row["subject"]
    if row["cc"]:
        mail["Cc"] = row["cc"]
    mail["Message-ID"] = row["messageId"]
    for name, value in row["extra"].items():
        mail[name] = value
    mail.set_content(row["body"])
    return mail


def _show(row: dict[str, Any], format: str = "full") -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": row["id"], "threadId": row["threadId"], "labelIds": row["labelIds"],
        "snippet": " ".join(row["body"].split())[:180],
        "internalDate": str(row["date"] * 1000), "historyId": str(row["date"]),
        "sizeEstimate": len(row["body"]) + 400,
    }
    if format == "minimal":
        return out
    if format == "raw":
        return {**out, "raw": _b64(_mime(row).as_bytes())}
    if format not in ("full", "metadata"):
        raise ApiError(400, "invalid", f"Invalid format: {format}")
    headers = [
        {"name": n, "value": v}
        for n, v in [
            ("From", row["from"]), ("To", row["to"]), ("Cc", row["cc"]),
            ("Subject", row["subject"]), ("Message-ID", row["messageId"]),
            *row["extra"].items(),
        ]
        if v
    ]
    payload: dict[str, Any] = {"mimeType": "text/plain", "filename": "", "headers": headers}
    if format == "full":
        payload["body"] = {"size": len(row["body"].encode()), "data": _b64(row["body"])}
    return {**out, "payload": payload}


def _matches(w: World, row: dict[str, Any], query: str) -> bool:
    try:
        words = shlex.split(query)
    except ValueError:
        words = query.split()
    everything = " ".join((row["from"], row["to"], row["subject"], row["body"])).lower()
    for word in words:
        negative = word.startswith("-")
        word = word.lstrip("-")
        key, colon, value = word.partition(":")
        value = value.strip("()").lower()
        if colon and key in ("from", "to", "subject"):
            hit = value in row[key].lower()
        elif colon and key in ("in", "is", "label"):
            if value == "read":
                hit = "UNREAD" not in row["labelIds"]
            elif value == "anywhere":
                hit = True
            else:
                hit = value.upper() in (label.upper() for label in row["labelIds"])
        elif colon and key == "rfc822msgid":
            hit = value.strip("<>") == row["messageId"].strip("<>").lower()
        elif word in ("OR", "AND") or (colon and key.replace("_", "").isalpha() and key.islower() and value):
            w.gap(f"Gmail search operator {word!r} is not modelled, so it was ignored")
            continue
        else:
            hit = word.lower() in everything
        if hit == negative:
            return False
    return True


def _labels(p: dict[str, Any]) -> list[str]:
    value = p.get("labelIds") or []
    return [value] if isinstance(value, str) else list(value)


def _find(w: World, p: dict[str, Any]) -> list[dict[str, Any]]:
    wanted, query = _labels(p), str(p.get("q") or "")
    hidden = () if "in:anywhere" in query else ("TRASH", "SPAM")
    rows = [
        r for r in w.tables.get("gmail.messages", {}).values()
        if all(label in r["labelIds"] for label in wanted)
        and not any(h in r["labelIds"] and h not in wanted for h in hidden)
        and _matches(w, r, query)
    ]
    return sorted(rows, key=lambda r: r["date"], reverse=True)


def _slice(rows: list[Any], p: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    start = whole(p, "pageToken", 0) if p.get("pageToken") else 0
    size = max(1, min(whole(p, "maxResults", 100), 500))
    more = {"nextPageToken": str(start + size)} if len(rows) > start + size else {}
    return rows[start : start + size], {**more, "resultSizeEstimate": len(rows)}


def _mail(w: World, id: str) -> dict[str, Any]:
    row = w.get("gmail.messages", id)
    if row is None:
        raise ApiError(404, "notFound", "Requested entity was not found.")
    return row


def _thread(w: World, id: str) -> list[dict[str, Any]]:
    rows = w.all("gmail.messages", lambda r: r["threadId"] == id)
    if not rows:
        raise ApiError(404, "notFound", "Requested entity was not found.")
    return rows


# -- operations ----------------------------------------------------------------


@app.op("profile", "GET", _USER + "/profile")
def profile(w: World, p: dict[str, Any]) -> dict[str, Any]:
    rows = w.tables.get("gmail.messages", {}).values()
    return {
        "emailAddress": ME, "messagesTotal": len(rows),
        "threadsTotal": len({r["threadId"] for r in rows}), "historyId": str(w.now),
    }


@app.op("messages.list", "GET", _USER + "/messages",
        "Search mail. q takes Gmail search syntax, such as 'from:ana is:unread'. Returns ids only.",
        optional=("q", "maxResults", "pageToken", "labelIds", "includeSpamTrash"),
        maxResults="integer", labelIds="array")
def messages_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    page, more = _slice(_find(w, p), p)
    if not page:
        return {"resultSizeEstimate": 0}
    return {"messages": [{"id": r["id"], "threadId": r["threadId"]} for r in page], **more}


@app.op("messages.get", "GET", _USER + "/messages/{id}", "Read one email by id.",
        optional=("format", "metadataHeaders"))
def messages_get(w: World, p: dict[str, Any]) -> dict[str, Any]:
    return _show(_mail(w, p["id"]), p.get("format") or "full")


@app.op("messages.send", "POST", _USER + "/messages/send",
        "Send an email. Pass threadId to reply inside a thread.",
        required=("raw",), optional=("threadId", "to", "subject", "body"))
def messages_send(w: World, p: dict[str, Any]) -> dict[str, Any]:
    if p.get("raw"):
        try:
            raw = base64.urlsafe_b64decode(str(p["raw"]) + "=" * (-len(str(p["raw"])) % 4))
        except (binascii.Error, ValueError):
            raise ApiError(400, "invalid", "Invalid value for ByteString")
        mail = message_from_bytes(raw, policy=policy.default)
        part = mail.get_body(("plain", "html"))
        body = part.get_content() if part is not None else ""
        to, cc, subject = str(mail["To"] or ""), str(mail["Cc"] or ""), str(mail["Subject"] or "")
        bcc = str(mail["Bcc"] or "")
        extra = {n: str(mail[n]) for n in ("In-Reply-To", "References") if mail[n]}
    else:  # the plain form that MCP tools use
        to, subject, body = (str(p.get(k) or "") for k in ("to", "subject", "body"))
        cc, bcc, extra = "", "", {}
    people = [a for _, a in getaddresses([h for h in (to, cc, bcc) if h]) if a]
    if not people:
        raise ApiError(400, "invalidArgument", "Recipient address required")
    thread = p.get("threadId")
    if thread:
        _thread(w, thread)
    row = add_mail(w, ME, to, subject, body.strip(), thread, ("SENT",), cc, extra)
    w.effect("mail", ", ".join(people), f"email to {', '.join(people)}: {subject}",
             to=people, thread=thread, body=row["body"])
    return {k: row[k] for k in ("id", "threadId", "labelIds")}


def _relabel(w: World, rows: list[dict[str, Any]], p: dict[str, Any]) -> None:
    add, remove = p.get("addLabelIds") or [], p.get("removeLabelIds") or []
    for label in [*add, *remove]:
        if label not in _SYSTEM and w.get("gmail.labels", label) is None:
            raise ApiError(400, "invalidArgument", f"Invalid label: {label}")
    for row in rows:
        kept = [label for label in row["labelIds"] if label not in remove]
        kept += [label for label in add if label not in kept]
        if kept != row["labelIds"]:
            w.update("gmail.messages", row["id"], labelIds=kept)


@app.op("messages.modify", "POST", _USER + "/messages/{id}/modify",
        "Add or remove labels on an email. Remove UNREAD to mark it read.",
        optional=("addLabelIds", "removeLabelIds"), addLabelIds="array", removeLabelIds="array")
def messages_modify(w: World, p: dict[str, Any]) -> dict[str, Any]:
    _relabel(w, [_mail(w, p["id"])], p)
    return _show(_mail(w, p["id"]), "minimal")


@app.op("messages.trash", "POST", _USER + "/messages/{id}/trash")
def messages_trash(w: World, p: dict[str, Any]) -> dict[str, Any]:
    _relabel(w, [_mail(w, p["id"])], {"addLabelIds": ["TRASH"], "removeLabelIds": ["INBOX"]})
    return _show(_mail(w, p["id"]), "minimal")


@app.op("threads.list", "GET", _USER + "/threads",
        optional=("q", "maxResults", "pageToken", "labelIds", "includeSpamTrash"))
def threads_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    newest: dict[str, dict[str, Any]] = {}
    for row in _find(w, p):
        newest.setdefault(row["threadId"], row)
    page, more = _slice(list(newest.values()), p)
    if not page:
        return {"resultSizeEstimate": 0}
    return {
        "threads": [
            {"id": r["threadId"], "snippet": r["body"][:180], "historyId": str(r["date"])}
            for r in page
        ],
        **more,
    }


@app.op("threads.get", "GET", _USER + "/threads/{id}",
        "Read a whole email thread, oldest first.", optional=("format", "metadataHeaders"))
def threads_get(w: World, p: dict[str, Any]) -> dict[str, Any]:
    rows = _thread(w, p["id"])
    return {
        "id": p["id"], "historyId": str(w.now),
        "messages": [_show(r, p.get("format") or "full") for r in rows],
    }


@app.op("threads.modify", "POST", _USER + "/threads/{id}/modify",
        optional=("addLabelIds", "removeLabelIds"))
def threads_modify(w: World, p: dict[str, Any]) -> dict[str, Any]:
    _relabel(w, _thread(w, p["id"]), p)
    return threads_get(w, {**p, "format": "minimal"})


@app.op("labels.list", "GET", _USER + "/labels")
def labels_list(w: World, p: dict[str, Any]) -> dict[str, Any]:
    system = [{"id": n, "name": n, "type": "system"} for n in _SYSTEM]
    return {"labels": system + w.all("gmail.labels")}


@app.op("labels.create", "POST", _USER + "/labels",
        optional=("name", "labelListVisibility", "messageListVisibility", "color"))
def labels_create(w: World, p: dict[str, Any]) -> dict[str, Any]:
    if not p.get("name"):
        raise ApiError(400, "invalidArgument", "Label name is required")
    if any(r["name"] == p["name"] for r in w.tables.get("gmail.labels", {}).values()):
        raise ApiError(409, "aborted", "Label name exists or conflicts")
    id = w.new_id("Label_")
    return w.put("gmail.labels", id, {"id": id, "name": p["name"], "type": "user"})


def address(text: str) -> str:
    return parseaddr(text)[1]
