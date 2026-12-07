"""Free-source collectors (explanatory signals only — weight 0, never part of the official score).

Every collector returns `SignalResult` objects. Missing / failed data is ALWAYS `value=None`
("unknown"), never 0 ("calm"). Credentials are read from environment variables only; a missing
credential yields status "skipped" with the log line "skipped: no credentials".
"""
