"""Collective experiential learning (research prototype, offline only).

Nothing in this package runs inside the worldserver or calls a model. It turns
recorded evidence (native log lines, live-position samples, Crucible telemetry
rows) into bounded, expiring knowledge records, and it exports a small,
versioned priors file that a pure C++ header can read. See
docs/experience/RESEARCH_PLAN.md.
"""

SCHEMA_VERSION = 2  # 2: directed blocked edges, corridor waypoints (kind 4)
