"""Pausing and resuming (control.py)."""

from ai_marketplace_monitor.control import MonitorControl


def test_pause_and_resume() -> None:
    control = MonitorControl()
    assert not control.is_paused()
    control.pause()
    assert control.is_paused()
    control.resume()
    assert not control.is_paused()
