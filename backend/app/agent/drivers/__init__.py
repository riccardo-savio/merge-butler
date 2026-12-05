"""Agent drivers: one implementation of `AgentDriver` per supported headless CLI."""

from __future__ import annotations

from app.agent.drivers.base import AgentDriver
from app.agent.drivers.claude import ClaudeDriver
from app.agent.drivers.pi import PiDriver
from app.config import Settings
from app.errors import AppError


def get_driver(settings: Settings, name: str | None = None) -> AgentDriver:
    name = name or settings.agent_driver
    if name == "claude":
        return ClaudeDriver(settings)
    if name == "pi":
        return PiDriver(settings)
    raise AppError(f"driver agente sconosciuto: {name}", code="agent_unavailable")


__all__ = ["AgentDriver", "ClaudeDriver", "PiDriver", "get_driver"]
