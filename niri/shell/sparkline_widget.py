"""Lightweight 60-point Cairo sparkline widget (thin alias to TelemetryWaveform)."""
from __future__ import annotations

from drafting_widgets import TelemetryWaveform


class Sparkline(TelemetryWaveform):
    """Backward-compatible alias backed by ``drafting_widgets.TelemetryWaveform``."""

    def __init__(self, color_rgb=(0.224, 0.773, 0.733), max_points: int = 60, height: int = 34):
        super().__init__(color_rgb=color_rgb, max_points=max_points, height=height)
