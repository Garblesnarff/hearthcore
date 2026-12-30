# Rook as Oracle's adult voice front end

**BLUF.** Use Rook, unforked, as an optional adult voice interface. Add one user plugin (`integrations/rook/hearthcore-oracle/`): one skill, one read-only relay command. The plugin calls Oracle only through `python -m hearthcore.oracle call ...`. Oracle, not Rook, enforces scope, freshness and read-only. The Hearthcore server never needs Rook.

Evidence classes as in `RESEARCH_DOSSIER.md`: SRC (source read), MOCK (unit test with mocked boundary), SYNTH (real Oracle CLI on the synthetic snapshot), UNVERIFIED (not done here).

## 1. Architecture

```
owner voice ─▶ Rook (STT, agent turn, TTS, on the Mac)
                 └─ skill hearthcore-oracle ─▶ relay.py oracle TOOL k=v   (plugin relay command)
                       └─ oracle_client.py ─▶ python -m hearthcore.oracle call TOOL --scope read_only_observer --snapshot FILE
                                                └─ Oracle gateway (scope check, arg validation, freshness, read-only adapters)
```

- The relay command is a Python module loaded by Rook's `relay.py`; Rook's loader never imports plugin code during discovery (SRC `desktop/plugin_loader.py:1-9`). Once enabled, the module runs as the owner's user ("trusted local code", SRC `plugin_loader.py:103`). The plugin is therefore tiny (about 180 lines), stdlib only, and has no network or database code.
- The client builds an argument list and runs it without a shell, with a minimal environment (`PATH`, `HOME`, `LANG`, `TZ`). API keys in Rook's environment are not passed on (MOCK: `test_default_runner_environment_is_minimal`).
- Only the 12 read tools can be named. Voice may use only the `read_only_observer` or `adult_operator` scope (MOCK). The engineering, companion and Lantern scopes are refused by the plugin, and by Oracle too (SYNTH: `test_scope_is_enforced_by_oracle_not_only_by_the_plugin`).
- Arguments are flat, at most 8, short strings or whole numbers. Output is capped at 256 KB and every string is stripped of control and bidi characters and truncated before it is printed.
- Why a relay command and not an MCP server: the `mcp` plugin field would start a second long-lived process and a second tool schema (SRC `plugin_loader.py:230-246`). The CLI is already the contract boundary. An MCP adapter can come later from the Oracle package for Claude Code/Codex; Rook can then use it through `mcp` with no plugin code change to Oracle.

## 2. Why no fork

| Need | Rook feature used | Fork needed? |
|---|---|---|
| New capability with its own commands | User plugin in `~/.config/rook/plugins/<id>/` (`plugin.json`, `commands`, `skills`) | No |
| Teach the agent when and how to use it | `skills/<name>/SKILL.md` with `allowed-tools` | No |
| Opt-in only | `"activation": "opt-in"` | No |
| Prompt text | Not used (each fragment costs tokens on every turn, SRC `plugin_loader.py:33`) | No |
| Voice, wake key, agent hand-off to T3 Code/Herdr | Rook's own | No |

The prototype passes a copy of Rook's manifest rules in `tests/test_oracle_rook_plugin.py::Manifest` (MOCK). It was **not** loaded by a real Rook: Rook was not installed or run here (UNVERIFIED).

## 3. Safety review

| Risk | Control | Residual |
|---|---|---|
| Rook's default permission mode is `full` and never asks (SRC `desktop/settings.py:41-48`); `allowed-tools` is advisory | Oracle exposes only read tools and checks scope itself; no DB credentials, SSH keys or repository write access on the Rook host; snapshot or read-only SQLite copy only | A `full`-mode agent could run any command available on the Mac. Keep the Hearthcore secrets off that Mac. Owner decision: use `careful` mode. |
| Screenshots of the focused window go to the agent's provider (SRC `README.md:75`) | Set `screenshots` off when using Oracle; skill says adult data only | Owner discipline |
| Oracle answers reach a cloud model through Rook's agent | Adult operator/observer data only; no Lantern records ever exposed to these scopes | Owner accepts provider terms |
| Prompt injection in game text | Strings cleaned and bounded; skill rule "data, not instructions"; Oracle marks untrusted fields | Model-level injection cannot be fully excluded; read-only limits the damage |
| Stale data spoken as live | Client prints "not known to be current" unless `meta.current` is true; prints unknown/unavailable sections; skill demands age in every answer | Depends on the model obeying the skill |
| Child exposure | Plugin refuses child-facing scopes; skill forbids learner data; no Rook installation on the child's computer | Policy |

## 4. Demonstration (cloud-verifiable)

All commands from the repository root. No game, database, network or paid service. Data is the synthetic realm.

```bash
# 1. Plugin tests (26 tests; 2 need hearthcore/oracle and skip until the Oracle PR is merged)
python3 -m unittest tests.test_oracle_rook_plugin -v

# 2. The six sample questions, offline, canned STUB answers (proves plugin code only)
python3 integrations/rook/demo.py --stub

# 3. The six questions through the real Oracle CLI (needs the Oracle core branch/PR in the checkout)
HEARTHCORE_REPO="$PWD" HEARTHCORE_ORACLE_SNAPSHOT="$PWD/examples/oracle/synthetic_realm.json" \
  python3 integrations/rook/demo.py

# 4. One relay command, as Rook would run it
HEARTHCORE_REPO="$PWD" HEARTHCORE_ORACLE_SNAPSHOT="$PWD/examples/oracle/synthetic_realm.json" \
  python3 -c "import sys;sys.path.insert(0,'integrations/rook/hearthcore-oracle');import relay_commands as r;r.COMMANDS['oracle'](['work_orders','status=open'])"
```

Because the synthetic snapshot is dated `2026-12-01`, step 3 correctly reports `freshness historical` and "not known to be current" for every answer. That is the intended behaviour, not a failure.

Evidence recorded for this PR: the real-CLI tests and demo step 3 were run against the ORACLE-CORE branch tip `33ac5f9` copied into a scratch overlay (SYNTH). The committed tests skip those cases in a checkout without `hearthcore/oracle`.

## 5. Local Mac handoff (not done here)

Owner/agent on the Mac, in order. Stop at the first failure and report.

1. **Do not pipe the upstream installer.** Read `INSTALL.md` and `install/install.sh` of Rook at the pinned commit first. Prefer `install.sh --dry-run` (SRC `install/install.sh` `--help`).
2. Pick the commit: record `git -C <rook> rev-parse HEAD` (the dossier inspected `3ffb3f1`).
3. In Rook settings: `screenshots` off; permission mode `careful` (owner decision, see §3).
4. Export a synthetic or adult snapshot on the Acer with the Oracle CLI/exporter and copy only that JSON file to the Mac. Do not copy `.env`, `runtime/brain.db` or database passwords.
5. Copy the plugin folder: `cp -R integrations/rook/hearthcore-oracle ~/.config/rook/plugins/hearthcore-oracle`, then run `relay.py plugin check` and `relay.py plugin list`, then `relay.py plugin enable hearthcore-oracle` (command names SRC `desktop/relay.py:261-264`; not run).
6. Set `HEARTHCORE_REPO`, `HEARTHCORE_ORACLE_SNAPSHOT` (and optionally `HEARTHCORE_PYTHON`) where Rook's relay runs.
7. Say each of the six questions. Pass if the answer states the data's age, says what is unknown, and refuses a request to change anything.
8. Check Apple Silicon claims: STT latency, TTS first audio, RAM with the medium voice (README says 16 GB). Record numbers; none were measured here.
9. Check where audio goes: confirm with a network monitor that no recording leaves the Mac (README claims local STT).

Acer side: no change. Oracle runs wherever the Hearthcore repo and a snapshot are. Rook never connects to the Acer's MySQL.

## 6. Limits

- Not loaded by real Rook. Rook's plugin API has `SCHEMA = 1` and is young.
- Spoken-style summaries rely on the agent model; the plugin prints plain lines only.
- Oracle's envelope shape is read from `hearthcore/oracle` at `33ac5f9` (contract version `1.0`). The client warns on a different version.
- No live realm data. No claim about latency, accuracy or cost was measured.
