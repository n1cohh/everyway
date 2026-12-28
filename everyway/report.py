"""Writes the report: one HTML file that needs nothing else."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def write(data: dict[str, Any], path: Path) -> Path:
    page = Path(__file__).with_name("report.html").read_text("utf-8")
    # "<" is escaped so nothing an agent wrote can close the script element.
    packed = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(page.replace("/*DATA*/null", packed), "utf-8")
    return path
