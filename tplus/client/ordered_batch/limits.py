MAX_ACTIONS = 50
"""The most actions one ordered batch takes."""

ACTION_TIMEOUT_SECS = 30.0
"""How long one step may take by default, including a created order's wait to fill."""

BATCH_TIMEOUT_SECS = 300.0
"""How long a whole ordered batch may take by default."""

POLL_INTERVAL_SECS = 0.5
"""How often a created order's fill is checked by default."""

MIN_POLL_INTERVAL_SECS = 0.01
"""The shortest poll interval a batch takes."""
