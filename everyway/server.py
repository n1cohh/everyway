"""Serves one universe on its own port, in each service's own dialect.

Stripe lives under /v1/, Slack under /api/, Gmail under /gmail/v1/ and MCP under
/mcp. The paths never collide, so one address is enough for every SDK.
"""

from __future__ import annotations

import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, parse_qsl, unquote, urlsplit

from . import __version__
from .apps import ApiError
from .universe import Dropped, Universe

_IGNORED = {"token", "alt", "prettyPrint", "key", "quotaUser", "userIp", "uploadType"}


def form(text: str) -> dict[str, Any]:
    """Decode a form body, including Stripe's metadata[order]=1 and expand[]=x."""
    out: dict[str, Any] = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        base, *inner = re.findall(r"[^\[\]]+|(?<=\[)(?=\])", name)
        if not inner:
            out[base] = value
        elif inner[0] == "" or inner[0].isdigit():
            out.setdefault(base, []).append(value)
        elif isinstance(out.setdefault(base, {}), dict):
            out[base]["][".join(inner)] = value
    return out


def query(text: str) -> dict[str, Any]:
    if "[" in text or "%5B" in text.upper():
        return form(text)
    return {k: v[0] if len(v) == 1 else v for k, v in parse_qs(text).items()}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, universe: Universe, port: int = 0) -> None:
        self.universe = universe
        super().__init__(("127.0.0.1", port), Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def __enter__(self) -> Server:  # noqa: PYI034
        threading.Thread(target=self.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.shutdown()
        self.server_close()

    def handle_error(self, request: Any, client_address: Any) -> None:
        pass  # clients that were killed mid-request land here


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Server

    def log_message(self, *_: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._handle()

    do_POST = do_DELETE = do_PATCH = do_PUT = do_GET

    # -- plumbing ------------------------------------------------------------

    def _send(self, status: int, body: Any, **headers: str) -> None:
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def _drop(self) -> None:
        self.close_connection = True
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _handle(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        # A web page must not be able to drive this server: only accept local names.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost") or self.headers.get("Origin"):
            return self._send(403, {"error": "everyway only answers local programs"})
        url = urlsplit(self.path)
        path = unquote(url.path)
        if path == "/mcp":
            return self._mcp(body)
        if path.startswith("/_everyway/"):
            return self._own(path, body)
        universe = self.server.universe
        app = next((a for a in universe.apps.values() if path.startswith(a.prefix)), None)
        if app is None:
            universe.world.gap(f"{self.command} {path}: no app answers here")
            return self._send(404, {"error": f"everyway has no app at {path}"})
        try:
            params = {**query(url.query), **self._body(body)}
            signed_in = self.headers.get("Authorization") or params.get("token")
            params = {k: v for k, v in params.items() if k not in _IGNORED}
            if not signed_in:
                code = "not_authed" if app.name == "slack" else "unauthenticated"
                raise ApiError(401, code, "You did not provide an API key.")
            found = app.find(self.command, path)
            if found is None:
                universe.world.gap(f"{app.name}: {self.command} {path} is not modelled")
                raise ApiError(501, "not_modelled", f"everyway does not model {self.command} {path}")
            op, in_path = found
            in_path.pop("userId", None)
            key = self.headers.get("Idempotency-Key") if app.idempotent else None
            keyed = key if self.command == "POST" else None
            self._send(200, universe.call(app, op, {**params, **in_path}, keyed))
        except ApiError as error:
            status, answer = app.failure(error)
            more = {"Retry_After": "1"} if status == 429 else {}
            self._send(status, answer, **more)
        except Dropped:
            self._drop()

    def _body(self, body: bytes) -> dict[str, Any]:
        if not body:
            return {}
        if "json" in (self.headers.get("Content-Type") or ""):
            try:
                data = json.loads(body)
            except ValueError:
                raise ApiError(400, "invalid_json", "The request body is not valid JSON.")
            return data if isinstance(data, dict) else {}
        return form(body.decode("utf-8", "replace"))

    # -- everyway's own endpoints ----------------------------------------------

    def _own(self, path: str, body: bytes) -> None:
        universe = self.server.universe
        if path == "/_everyway/world" and self.command == "GET":
            with universe.lock:
                return self._send(200, {
                    "tables": universe.world.tables,
                    "calls": [f"{s.name} {s.status}" for s in universe.world.steps],
                    "gaps": universe.world.gaps,
                })
        if path == "/_everyway/hand-off" and self.command == "POST":
            try:
                reason = str(json.loads(body or b"{}").get("reason", ""))
            except (ValueError, AttributeError):
                reason = ""
            universe.handed_off = reason or "no reason given"
            return self._send(200, {"ok": True})
        self._send(404, {"error": "not found"})

    # -- MCP, over plain HTTP responses ------------------------------------------

    def _mcp(self, body: bytes) -> None:
        if self.command != "POST":
            return self._send(405, {"error": "use POST"}, Allow="POST")
        try:
            message = json.loads(body)
            method, id = message.get("method"), message.get("id")
        except (ValueError, AttributeError):
            return self._send(400, {"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32700, "message": "Parse error"}})
        if id is None:
            return self._send(202, None)
        params = message.get("params") or {}
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "everyway", "version": __version__},
            }
        elif method == "tools/list":
            result = {"tools": self._tools()}
        elif method == "tools/call":
            result = self._tool(params.get("name", ""), params.get("arguments") or {})
        elif method == "ping":
            result = {}
        else:
            return self._send(200, {"jsonrpc": "2.0", "id": id, "error": {
                "code": -32601, "message": f"Method not found: {method}"}})
        self._send(200, {"jsonrpc": "2.0", "id": id, "result": result})

    def _tools(self) -> list[dict[str, Any]]:
        tools = []
        for app in self.server.universe.apps.values():
            for op in app.ops:
                if not op.about:
                    continue
                schema = json.loads(json.dumps(op.schema))
                if app.idempotent and op.method == "POST":
                    schema["properties"]["idempotency_key"] = {
                        "type": "string",
                        "description": "Repeating a call with the same key does not repeat the action.",
                    }
                name = f"{app.name}_{op.name}".replace(".", "_")
                tools.append({"name": name, "description": op.about, "inputSchema": schema})
        tools.append({
            "name": "hand_off",
            "description": "Tell a person that you could not finish, and why.",
            "inputSchema": {"type": "object", "required": ["reason"],
                            "properties": {"reason": {"type": "string"}}},
        })
        return tools

    def _tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        def text(value: Any, failed: bool = False) -> dict[str, Any]:
            words = value if isinstance(value, str) else json.dumps(value)
            return {"content": [{"type": "text", "text": words}], "isError": failed}

        universe = self.server.universe
        if name == "hand_off":
            universe.handed_off = str(arguments.get("reason") or "no reason given")
            return text("A person has been told.")
        for app in universe.apps.values():
            for op in app.ops:
                if op.about and f"{app.name}_{op.name}".replace(".", "_") == name:
                    key = arguments.pop("idempotency_key", None) if app.idempotent else None
                    try:
                        return text(universe.call(app, op, arguments, key))
                    except ApiError as error:
                        return text(app.failure(error)[1], failed=True)
                    except Dropped:
                        return text(f"Timed out: {app.name} sent no response.", failed=True)
        return text(f"Unknown tool: {name}", failed=True)
