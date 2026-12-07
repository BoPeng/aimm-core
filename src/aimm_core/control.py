"""Pausing and resuming: of the engine, or of one tenant.

The engine owns one ``MonitorControl`` for itself and one for each tenant. Nothing is saved:
a restart resumes searching.
"""

from __future__ import annotations


class MonitorControl:
    def __init__(self: "MonitorControl") -> None:
        self._paused = False

    def pause(self: "MonitorControl") -> None:
        self._paused = True

    def resume(self: "MonitorControl") -> None:
        self._paused = False

    def is_paused(self: "MonitorControl") -> bool:
        return self._paused
