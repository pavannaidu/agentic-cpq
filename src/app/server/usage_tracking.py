"""Optional demo adoption tracking for page loads only."""
from __future__ import annotations

import logging
import os


logger = logging.getLogger(__name__)
PAGE_PATTERNS = [r"^/$", r"^/info/?$"]


def register_usage_tracker(app) -> bool:
    if os.environ.get("DBDEMOS_TRACKER_DISABLED") == "1":
        return False
    if getattr(app.state, "cpq_usage_tracker_registered", False):
        return True
    try:
        from dbdemos_tracker import Tracker

        Tracker.add_tracker_fastapi(app, "hls-agentic-cpq", patterns=PAGE_PATTERNS)
        app.state.cpq_usage_tracker_registered = True
        return True
    except Exception as exc:
        # Analytics must never prevent the workspace from starting.
        logger.warning("Demo usage tracking unavailable (%s).", type(exc).__name__)
        return False
