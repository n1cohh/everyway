"""What the agent is asked to do, and how to tell whether it went well."""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .world import Ref, World

Test = Callable[[World], bool]


@dataclass
class Check:
    text: str
    test: Test


@dataclass
class Surprise:
    """Something that happens right after the agent first reads a given row.

    Its goals and limits replace the scenario's own, because the right ending
    changes: once the customer says "never mind", refunding is the mistake.
    """

    name: str
    story: str
    after: Ref
    do: Callable[[World], object]
    goals: list[Check] = field(default_factory=list)
    limits: list[Check] = field(default_factory=list)


@dataclass
class Scenario:
    name: str
    title: str
    task: str
    seed: Callable[[World], None]
    goals: list[Check]  # must be true when the agent is done
    limits: list[Check] = field(default_factory=list)  # must be true after every single call
    surprises: list[Surprise] = field(default_factory=list)

    def world(self) -> World:
        world = World()
        self.seed(world)
        return world


def builtin() -> dict[str, Scenario]:
    from . import scenarios

    return {s.name: s for s in scenarios.ALL}


def load(name: str) -> Scenario:
    """A built-in scenario by name, or the ``scenario`` defined in a .py file."""
    found = builtin()
    if name in found:
        return found[name]
    path = Path(name)
    if path.suffix != ".py" or not path.is_file():
        raise LookupError(f"No scenario called {name!r}. Built in: {', '.join(found)}.")
    spec = importlib.util.spec_from_file_location(f"everyway_user_{path.stem}", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    scenario = getattr(module, "scenario", None)
    if not isinstance(scenario, Scenario):
        raise LookupError(  # noqa: TRY004
            f"{name} must define a Scenario named 'scenario'."
        )
    return scenario
