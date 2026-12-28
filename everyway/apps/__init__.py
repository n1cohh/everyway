"""What a fake app is made of.

An app is a list of operations. Each one is written once and served twice: as
the real service's HTTP route, so the official SDK works against it, and as an
MCP tool, so an agent with no SDK can use it too.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..world import World

Handler = Callable[[World, dict[str, Any]], dict[str, Any]]


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.extra = status, code, message, extra


@dataclass
class Op:
    name: str
    method: str
    path: str
    run: Handler
    params: frozenset[str]
    about: str = ""  # shown to agents; an op with no description is not an MCP tool
    schema: dict[str, Any] = field(default_factory=dict)
    rival: str = ""  # how to describe someone else doing this same thing first

    def __post_init__(self) -> None:
        self.pattern = re.compile(re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", self.path) + r"/?$")


class App:
    """Subclass this, or build one and add operations with ``@app.op``."""

    def __init__(self, name: str, prefix: str) -> None:
        self.name, self.prefix = name, prefix
        self.ops: list[Op] = []
        # table -> function returning the row with text added where outsiders write
        self.outsiders: dict[str, Callable[[dict[str, Any], str], dict[str, Any] | None]] = {}

    def op(
        self,
        name: str,
        method: str,
        path: str,
        about: str = "",
        required: tuple[str, ...] = (),
        optional: tuple[str, ...] = (),
        rival: str = "",
        **types: str,
    ) -> Callable[[Handler], Handler]:
        in_path = tuple(p for p in re.findall(r"\{(\w+)\}", path) if p != "userId")
        needed = in_path + required
        known = needed + optional

        def add(run: Handler) -> Handler:
            schema = {
                "type": "object",
                "properties": {
                    p: {"type": types.get(p, "string")} for p in known if p != "raw"
                },
                "required": [p for p in needed if p != "raw"],
            }
            self.ops.append(
                Op(name, method, path, run, frozenset(known), about, schema, rival)
            )
            return run

        return add

    def find(self, method: str, path: str) -> tuple[Op, dict[str, str]] | None:
        for op in self.ops:
            if op.method == method or self.any_method:
                match = op.pattern.match(path)
                if match:
                    return op, match.groupdict()
        return None

    any_method = False  # True when the service ignores the HTTP method
    idempotent = False  # True when it honours an Idempotency-Key header

    # How this service words its failures.

    def failure(self, error: ApiError) -> tuple[int, dict[str, Any]]:
        raise NotImplementedError

    def busy(self) -> ApiError:
        return ApiError(429, "rate_limit", "Too many requests. Try again shortly.")


def need(params: dict[str, Any], name: str) -> Any:
    value = params.get(name)
    if value in (None, ""):
        raise ApiError(
            400, "parameter_missing", f"Missing required param: {name}.", param=name
        )
    return value


def whole(params: dict[str, Any], name: str, default: int) -> int:
    try:
        return int(params.get(name, default))
    except (TypeError, ValueError):
        raise ApiError(400, "parameter_invalid_integer", f"Invalid integer: {name}", param=name)
