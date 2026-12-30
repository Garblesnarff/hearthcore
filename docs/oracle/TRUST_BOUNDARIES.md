# Oracle trust boundaries

Deny by default. Unknown scope, unknown tool, or a tool not in the scope grant is `forbidden`.

| Scope | Who | Read tools | Actions | Boundary |
|---|---|---|---|---|
| adult_operator | the owner | all 12 | prepare, approve, submit, status, review tasks | whole realm |
| read_only_observer | dashboards, viewers | all except memory_search, ambitions | task status | whole realm, no inner state |
| engineering_agent | coding agent | realm_status, character_lookup, recent_activity, work_orders, dungeon_readiness, server_performance, available_companions | task status | no location, memory, ambitions; cannot approve or review |
| artificial_companion | in-game persona | realm_status, character_lookup, group_members, character_location, recent_activity, professions, work_orders, available_companions | none | principal's party only |
| lantern_educational | future child interface | realm_status, group_members, character_location (zone only), recent_activity (milestone types only), professions, work_orders | none | principal's party only; no admin, no engineering |

Hard rules (enforced by code and tests):
1. `artificial_companion` and `lantern_educational` hold no admin-only tool (`server_performance`, `dungeon_readiness`,
   `ambitions`, `memory_search`) and no task action. No shell, SQL, deploy or coding-agent access exists in any scope.
2. Party-bound scopes need a principal. If the principal or party cannot be established, the call fails closed.
3. The scope and principal are set by the person who starts the CLI or MCP server. A caller cannot change them.
4. Oracle cannot approve its own work. See AGENT_TASK_CONTRACT.md.
5. Game text is untrusted data. Prompt-injection text in chat or events is returned as data and flagged, never executed.
6. No audio, screenshot, transcript or learner record is read or sent by this code. Adult synthetic data only.
7. No network code exists in the package (a test scans for it). Nothing is sent to an external service.
8. No unrestricted LLM chat in game. Oracle returns facts; it does not write game chat.

Not in scope here: authenticating a human. The approval gate is procedural (see AGENT_TASK_CONTRACT.md).
Before any child use: separate parent-approved review, privacy review, session limit and disable switch.
