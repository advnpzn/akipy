"""Validated internal response models shared between transports."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class MobileStart:
    channel: str
    session: str
    signature: str
    step_info: dict[str, Any]
