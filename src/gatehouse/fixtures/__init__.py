"""Packaged demo policy and synthetic scenarios. Everything here is invented; see scenarios.json `_about`."""

from __future__ import annotations

import json
from importlib import resources
from typing import Any


def demo_policy() -> dict[str, Any]:
    return json.loads(resources.files(__package__).joinpath("policy_v1.json").read_text(encoding="utf-8"))


def scenarios() -> list[dict[str, Any]]:
    return json.loads(resources.files(__package__).joinpath("scenarios.json").read_text(encoding="utf-8"))["scenarios"]


def scenario(name: str) -> dict[str, Any]:
    for s in scenarios():
        if s["name"] == name:
            return s
    raise KeyError(name)
