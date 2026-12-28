"""The shared state behind every fake app.

All apps in a run keep their data in one World, so a refund made in Stripe is
visible to whoever checks Stripe next, and the whole thing can be copied,
compared and replayed. Time and ids come from counters: the same calls always
produce the same world.
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

START = 1_767_625_200  # 2026-01-05 15:00:00 UTC
AGENT = "agent"

Ref = tuple[str, str]  # (table, row id)


@dataclass
class Effect:
    """Something that left the building: money moved, a message was delivered."""

    kind: str
    target: str
    summary: str
    actor: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Step:
    """One API call, whoever made it, and what it touched."""

    n: int
    app: str
    op: str
    params: dict[str, Any]
    actor: str = AGENT
    run: int = 1  # which launch of the agent made the call
    status: int = 200
    reads: list[Ref] = field(default_factory=list)
    writes: list[Ref] = field(default_factory=list)
    effects: list[Effect] = field(default_factory=list)
    replayed: bool = False
    keyed: bool = False  # sent with an idempotency key
    note: str = ""

    @property
    def name(self) -> str:
        return f"{self.app}.{self.op}"


class World:
    def __init__(self) -> None:
        self.tables: dict[str, dict[str, dict[str, Any]]] = {}
        self.now = START
        self.steps: list[Step] = []
        self.gaps: list[str] = []
        self._ids: dict[str, int] = {}
        self._step: Step | None = None
        self._actor = "seed"

    # -- rows ------------------------------------------------------------

    def get(self, table: str, id: str) -> dict[str, Any] | None:
        row = self.tables.get(table, {}).get(id)
        if row is None:
            return None
        self._touch("reads", table, id)
        return copy.deepcopy(row)

    def all(
        self, table: str, where: Callable[[dict[str, Any]], bool] = lambda row: True
    ) -> list[dict[str, Any]]:
        """Matching rows in insertion order. Only the matches count as read."""
        found = []
        for id, row in self.tables.get(table, {}).items():
            if where(row):
                self._touch("reads", table, id)
                found.append(copy.deepcopy(row))
        return found

    def put(self, table: str, id: str, row: dict[str, Any]) -> dict[str, Any]:
        self.tables.setdefault(table, {})[id] = copy.deepcopy(row)
        self._touch("writes", table, id)
        return copy.deepcopy(row)

    def update(self, table: str, id: str, **changes: Any) -> dict[str, Any]:
        return self.put(table, id, {**self.tables[table][id], **changes})

    def delete(self, table: str, id: str) -> None:
        del self.tables[table][id]
        self._touch("writes", table, id)

    def _touch(self, kind: str, table: str, id: str) -> None:
        if self._step is not None:
            refs = getattr(self._step, kind)
            if (table, id) not in refs:
                refs.append((table, id))

    # -- ids, time, effects ------------------------------------------------

    def new_id(self, prefix: str) -> str:
        self._ids[prefix] = self._ids.get(prefix, 0) + 1
        return f"{prefix}{self._ids[prefix]:06d}"

    def tick(self, seconds: int = 1) -> int:
        self.now += seconds
        return self.now

    @property
    def actor(self) -> str:
        return self._step.actor if self._step else self._actor

    def effect(self, kind: str, target: str, summary: str, **data: Any) -> None:
        if self._step is not None:
            self._step.effects.append(Effect(kind, target, summary, self.actor, data))

    def effects(self, kind: str | None = None, target: str | None = None) -> list[Effect]:
        return [
            e
            for s in self.steps
            for e in s.effects
            if (kind is None or e.kind == kind) and (target is None or e.target == target)
        ]

    # -- steps -------------------------------------------------------------

    def begin(
        self, app: str, op: str, params: dict[str, Any], actor: str = AGENT, run: int = 1
    ) -> Step:
        self.tick()
        step = Step(len(self.steps) + 1, app, op, copy.deepcopy(params), actor, run)
        self.steps.append(step)
        self._step = step
        return step

    def end(self) -> None:
        self._step = None

    def gap(self, text: str) -> None:
        """Remember that the agent asked for something this world does not model."""
        if text not in self.gaps:
            self.gaps.append(text)
