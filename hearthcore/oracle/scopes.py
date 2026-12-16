"""Capability scopes. Deny by default. One matrix, no per-call overrides."""
from __future__ import annotations

ADULT_OPERATOR = "adult_operator"
READ_ONLY_OBSERVER = "read_only_observer"
ENGINEERING_AGENT = "engineering_agent"
ARTIFICIAL_COMPANION = "artificial_companion"
LANTERN_EDUCATIONAL = "lantern_educational"
SCOPES = (ADULT_OPERATOR, READ_ONLY_OBSERVER, ENGINEERING_AGENT, ARTIFICIAL_COMPANION, LANTERN_EDUCATIONAL)

ALL_TOOLS = (
    "realm_status", "character_lookup", "group_members", "character_location", "recent_activity",
    "ambitions", "memory_search", "professions", "work_orders", "dungeon_readiness",
    "server_performance", "available_companions",
)

# Tools only an adult/engineering context may ever see. Child-facing and in-game scopes never get these.
ADMIN_ONLY_TOOLS = ("server_performance", "dungeon_readiness", "ambitions", "memory_search")

TOOL_GRANTS: dict[str, frozenset[str]] = {
    ADULT_OPERATOR: frozenset(ALL_TOOLS),
    READ_ONLY_OBSERVER: frozenset(ALL_TOOLS) - {"memory_search", "ambitions"},
    ENGINEERING_AGENT: frozenset({"realm_status", "character_lookup", "recent_activity", "work_orders",
                                  "dungeon_readiness", "server_performance", "available_companions"}),
    ARTIFICIAL_COMPANION: frozenset({"realm_status", "character_lookup", "group_members", "character_location",
                                     "recent_activity", "professions", "work_orders", "available_companions"}),
    LANTERN_EDUCATIONAL: frozenset({"realm_status", "group_members", "character_location", "recent_activity",
                                    "professions", "work_orders"}),
}

# Non-read capabilities (agent-task workflow). Approval is human-only and adult-only.
ACTION_GRANTS: dict[str, frozenset[str]] = {
    ADULT_OPERATOR: frozenset({"task:prepare", "task:approve", "task:submit", "task:status", "task:review"}),
    READ_ONLY_OBSERVER: frozenset({"task:status"}),
    ENGINEERING_AGENT: frozenset({"task:status"}),
    ARTIFICIAL_COMPANION: frozenset(),
    LANTERN_EDUCATIONAL: frozenset(),
}

# Scopes whose results are limited to the principal's own party.
PARTY_BOUND = frozenset({ARTIFICIAL_COMPANION, LANTERN_EDUCATIONAL})
# Event types a child-facing scope may read (milestone-style only).
LANTERN_EVENT_TYPES = frozenset({"quest", "level", "dungeon", "craft", "discovery", "help"})

# Hard invariants checked by tests: these scopes never hold engineering or admin capability.
NEVER_ADMIN = (ARTIFICIAL_COMPANION, LANTERN_EDUCATIONAL)


def tools_for(scope: str) -> frozenset[str]:
    return TOOL_GRANTS.get(scope, frozenset())


def can(scope: str, capability: str) -> bool:
    return capability in ACTION_GRANTS.get(scope, frozenset())
