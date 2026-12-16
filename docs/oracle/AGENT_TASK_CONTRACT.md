# Agent-task contract and approval workflow

Code: `hearthcore/oracle/agent_task.py`. Schema version 1. Dry-run only: nothing is sent anywhere.

## Fields
repository (`owner/name`), revision (hex), task_id, objective (10-1000 chars), evidence[] (tool, observed_at, freshness,
authority, stable_ids, excerpt, synthetic, untrusted=true), acceptance_criteria[], permission_scope
(allowed_actions ⊆ read_repo, edit_files_in_branch, run_tests, open_draft_pr; network none; denied_paths),
resource_constraints (max_runtime_minutes ≤ 240, max_files_changed, max_new_dependencies = 0, paid_api_allowed = false),
review_requirements (human_approval_before_submit = true, independent_review_required, required_checks, merge_authority = human_only),
status, prepared_by, created_at.

Validation rejects: forbidden capabilities (merge, deploy, production_access, arbitrary_sql, unrestricted_shell,
approve_own_work, change_credentials, disable_tests) anywhere in the permission scope, network access, paid APIs,
new dependencies, trusted evidence, and a merge authority other than `human_only`.

## Workflow (seven steps)
1. Owner notices a problem and tells Oracle (`task prepare --problem ... --character ...`).
2. Oracle reads authoritative events (`recent_activity`, `character_location`, `work_orders`, `server_performance`).
3. Oracle builds a scoped brief (status `draft`, then `awaiting_approval`).
4. **Owner approves.** The approval record is bound to the SHA-256 of the brief. Any edit invalidates it. It expires after 24 h.
   Approver must be human, scope `adult_operator`, and not named oracle/agent/claude/codex/system/bot or the preparer.
   CLI needs `--i-am-the-owner`. This is a procedural confirmation, not authentication.
5. Oracle submits to a sink (`DryRunAgentSink` here). Real sinks (T3 Code, Herdr, Claude Code, Codex, GitHub issue) are future work.
6. Agent progress is observable: `in_progress`, `ready_for_review`, `failed`, with an append-only history.
7. Owner reviews: `accepted`, `changes_requested`, `rejected`. Only a human `adult_operator` can. `changes_requested` returns to
   `awaiting_approval` and needs a new approval.

Who may cause which status: oracle → awaiting_approval, submitted, failed. human → approved, accepted, rejected,
changes_requested, cancelled. agent → in_progress, ready_for_review, failed.

Demo: `python -m hearthcore.oracle demo-task --snapshot examples/oracle/synthetic_realm.json --now 2026-12-01T21:00:00Z`

## GitHub issue renderer
`task render-issue --brief brief.json` returns title and Markdown body (dry-run). Evidence is in fenced blocks marked
untrusted; backticks are neutralised so game text cannot break out of the fence.

## Hand-off targets (investigation, source-verified in the Rook checkout only; see research dossier)
- T3 Code and Herdr: Rook documents delegation of briefs to your own threads (README, `plugins/herdr`). A future sink can write
  an approved brief file for Rook or a thread to pick up. Not built; interface untested.
- Claude Code / Codex: consume the brief as a prompt plus the `permission_scope`; enforce limits in the agent's own settings.
- GitHub: render an issue body, then a human files it. No token is used here.
- Foundry Control: private project. No interface was available, no private data was used. The contract is JSON so it can map later.
