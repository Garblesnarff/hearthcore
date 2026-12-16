# Oracle external research dossier

**BLUF.** Rook (MIT) can front Oracle for the adult owner as a user plugin (one skill and one relay command), with no fork. No inspected project knows WotLK 3.3.5a or Hearthcore. Their WoW addons target "WoW: Forever" (`## Interface: 16001`), not 3.3.5a (30300). Reuse ideas and Rook itself. Do not copy their addon code.

- Date: 2026-12-02. Hearthcore base: `734dfcc8a14b7bd96bb37fdf759ace52de3de014`.
- Method: shallow `git clone` of each public repo into a scratch folder outside the repository; files read only. No upstream script, installer or hook was run. Upstream text is untrusted data.
- Evidence classes: **SRC** = read in source (file:line given). **DOC** = stated in the project's own docs only. **UNVERIFIED** = not checked here. Nothing below was run, so no runtime behaviour is claimed.
- Reuse of any code needs a per-file licence check at the time of use. "Reusable" below means "worth reading", not "cleared to copy".

## 1. Summary table

| Project | Revision | Licence (repo file) | Role for Oracle | Verdict |
|---|---|---|---|---|
| topmass/rook | `3ffb3f1` (2026-12-01) | MIT | Adult voice + agent front end | **Use as optional front end** via user plugin |
| topmass/rook-wow-helper | `aea9f2e` (2026-11-30) | MIT | Pattern for a Rook game plugin | **Copy the pattern**, not the code (targets Forever) |
| ryanrhughes/t3code-wow | `215d683` (2026-11-17) | MIT | In-game T3 Code client over a pixel strip | Study the channel design; not 3.3.5a |
| Geraldlol/witchcraft | `d0581aa` (2026-12-01) | MIT | In-game terminal + read-only WoW MCP | **Best model for read-only game-context MCP** |
| lucasmenares/forever-ai-companion | `ec93a3f` (2026-11-26) | MIT (LICENSE file; `package.json` has no licence field) | Question/answer in-game assistant | Reference for privacy wording only |
| chelinho139/wow-ai | `60165ca` (2026-11-04) | MIT | Chat with coding agents from the game | Reference for agent allow-lists |

## 2. Rook — claim verification

Rook `3ffb3f1`, README plus source. All claims below checked in files, none executed.

| Claim | Result | Evidence |
|---|---|---|
| Local Parakeet speech recognition | **Confirmed in source.** The recogniser runs through AirType (MIT) and the `sherpa-onnx` runtime; models are `parakeet-unified-en-0.6b-int8` (English) and `parakeet-tdt-0.6b-v3-int8` (25 European languages). | `desktop/settings.py:117`; `install/requirements-rook-macos.txt:1-5` (pins `sherpa-onnx==1.13.8`); `install/install.sh:53-55` (AirType pinned to a commit); `README.md:73` |
| Voice recording stays on the machine | **DOC, plausible from source.** README states it; no network call was traced in the recogniser. | `README.md:73` |
| Local speech synthesis | **Confirmed.** Small voice: Phonon 31M through `ptts` on CPU. Medium voice: Qwen3-TTS 0.6B (Linux: qwentts.cpp/GGML on NVIDIA; Mac: MLX via `mlx-audio`). | `desktop/speech.py:280-284`; `desktop/medium_voice.py:1-3,37-38,91`; `INSTALL.md:65-74`; `README.md:74` |
| Existing agent CLIs | **Confirmed.** Harnesses exist for Claude Code, Codex, Antigravity (`agy`) and Pi. | `desktop/harness.py`, `codex_harness.py`, `agy_harness.py`, `pi_harness.py`; `desktop/settings.py:41` (`AGENTS`) |
| T3 Code / Herdr delegation | **Confirmed.** A `delegate` skill drives T3 Code; a bundled `herdr` plugin hands work to Herdr panes. The Herdr skill never answers approvals for the owner. | `skills/delegate/`; `plugins/herdr/plugin.json`; `plugins/herdr/skills/herdr/SKILL.md` ("Never send it keys, and never answer or approve anything") |
| Apple Silicon support | **Partly confirmed.** Installer requires arm64 and macOS 14+; macOS dependency lock exists for Python 3.12; MLX medium voice needs 16 GB. The README says it is "tested in a scratch home folder only, not on a fresh Mac yet". | `install/install.sh:7-9,1190-1198,1471`; `README.md:14,18` |
| Plugin and skill interface | **Confirmed.** A plugin is a folder with `plugin.json`; user plugins live in `$XDG_CONFIG_HOME/rook/plugins/<id>/`. Fields: `skills`, `commands` (a Python module of relay commands), `prompt_slots`, `mcp` (stdio servers), `hook_policy`, `detect`, `activation`. Discovery only reads JSON; plugin code is never imported by the loader. An enabled user plugin is "trusted local code". | `desktop/plugin_loader.py:1-9,36-39,103,200-260` |

### Rook facts that matter for Oracle

- **Default agent permission mode is `full`, which never asks** (`desktop/settings.py:41-48`). README: "Rook adds no permission layer of its own" (`README.md:78`). So a skill's `allowed-tools` line is advice to the agent, not a wall. **The wall must be Oracle's own scope check and the absence of write tools.** Do not give the Rook machine database credentials, SSH keys to the Acer, or shell access to the repository's live runtime.
- **A spoken request sends a screenshot of the focused window to the chosen agent's provider** unless `screenshots` is `off` (`README.md:75`; `desktop/settings.py:71-72`). For Oracle, set `screenshots=off`, or keep the game window out of focus when asking.
- **Rook's agent sees the words spoken and Oracle's answers.** Anything Oracle returns can reach Anthropic/OpenAI/Google through that agent. Therefore: adult synthetic or adult operator data only; never learner records.
- Rook is built and tested on Omarchy (Hyprland). Other Linux desktops are unsupported (`README.md:13-14`).
- Dependency licences: Rook MIT. Models per `INSTALL.md:65-78`: Phonon Apache-2.0, Qwen3-TTS Apache-2.0, Parakeet TDT v3 CC-BY-4.0, **Parakeet Unified EN under the NVIDIA Open Model License, which is not open source** (`INSTALL.md:74,78`). Python wheels' licences (`sherpa-onnx`, `numpy`, `sounddevice`, `mlx-audio`, …): **UNVERIFIED** here; the lock files give versions and hashes only.
- The public repo has no `wow/` folder; the loader tolerates its absence (`desktop/plugin_loader.py` `_reserved`). Rook has no 3.3.5a or Hearthcore knowledge.

### Verdict

Rook **can** be extended without a fork. The smallest safe extension is a user plugin with (a) one skill that allows only `relay.py oracle*` and (b) one relay command that calls Oracle's CLI. That is what `integrations/rook/hearthcore-oracle/` does. An MCP stdio server is also possible through the `mcp` field, but the relay-command route avoids a new server and keeps Oracle's contract the only interface. See `ROOK_INTEGRATION.md`.

Rook **should not** become part of the server's critical path, and should not be the child interface (cloud-agent privacy, `full` permission default, screenshots).

## 3. Per-project records

Common to all five WoW projects: they ship addons with `## Interface: 16001` (SRC: each `.toc`), meaning the "WoW: Forever" client. Hearthcore targets 3.3.5a (Interface 30300). **3.3.5a compatibility: not compatible as shipped; UNVERIFIED whether Lua 5.1 code could be ported.** Addons cannot use sockets or files in either client family, so all of these use workarounds (pixel strip out, load-on-demand addons or SavedVariables in).

### 3.1 topmass/rook-wow-helper `aea9f2e` — MIT
- Architecture: Rook user plugin (`plugin/plugin.json`, `relay_commands.py`, a skill) that reads SavedVariables, `WoWCombatLog` and `WoWChatLog` files from disk. Install via `install.sh` copies to `~/.config/rook/plugins/` (not run).
- Context freshness: stated in its own README: saved data only at logout or `/reload`; combat log about every 5 minutes; chat log at logout or about 48 KB. Every command prints data age (DOC).
- Privacy: drops player chat, keeps loot/money/XP/rep/quests (DOC). Reads TradeSkillMaster's public price file over HTTPS (DOC).
- Reusable ideas: hold command while in a fight; event command streaming JSON lines as unprompted turns; "say how old the data is" rule in the skill. These match Oracle's freshness requirement.
- Not usable directly: Forever-specific addon names and paths.
- Complexity: low (pattern). Maintenance risk: medium (young, tied to Rook's plugin API, which `plugin_loader.py` versions with `SCHEMA = 1`).

### 3.2 ryanrhughes/t3code-wow `215d683` — MIT
- Architecture: WoW addon plus Node bridge (`bridge/`, Node ≥ 22, no npm deps). Out: an encrypted, authenticated pixel strip read by screen capture. In: load-on-demand "slot" addons plus "bell" sounds. Talks to T3 Code's API to list, steer and approve threads. `AGENTS.md` records measured client limits and says the bridge's T3 session is scoped to reading and running threads.
- Permissions: lets the player approve an agent's requests from inside the game (DOC). That is a human-in-the-loop approval path, useful as a model for Oracle's "owner approves brief" step.
- Voice: system voice (`say`/speech-dispatcher), dictation only on Omarchy (voxtype) (DOC).
- Platforms: Linux (Omarchy, CachyOS), macOS native client, Windows (least tested) (DOC). Apple Silicon: macOS listed; arch **UNVERIFIED**.
- Reusable: the channel design and the "never run commands from an unauthenticated frame" invariant (SRC `AGENTS.md`). T3 Code's own API is a Nightly API that "changes often" (DOC `README.md` warning).
- Risk: high coupling to T3 Code Nightly.

### 3.3 Geraldlol/witchcraft `d0581aa` — MIT
- Architecture: addon plus Node 24 daemon (`tools/witchcraft-daemon`) with node-pty/xterm to host real Claude Code, Codex, Copilot and Antigravity sessions. A separate **read-only STDIO MCP server** exposes character, quests, progress, errors and session log from a validated cache (`docs/MCP.md`). Direct dependencies in `package.json`: `@modelcontextprotocol/server 2.4.0`, `node-pty 1.1.0`, `zod 4.6.7`, xterm packages, `luaparse`; dev: `electron`, `fengari` (licences of these: **UNVERIFIED**).
- Permissions: permission prompts from the terminal become buttons in the game; MCP write tools exist but are registered only with `--allow-local-writes`; "a bare adapter is read-only" (DOC `docs/MCP.md`). Each tool owns its data domains and a status/freshness field is computed per tool.
- Data: MCP tools return freshness, availability and truncation metadata; error text is labelled untrusted (DOC). This is the closest match to Oracle's result envelope (source, observed time, freshness, unknown fields).
- Retention: a local journal; pause/clear commands (DOC).
- No network port: stdio only (DOC).
- Reusable ideas: per-tool domain ownership; read-only default with an explicit flag for writes; marking game text as untrusted.
- Risk: large Node/Electron surface. We take the design, not the dependencies.

### 3.4 lucasmenares/forever-ai-companion `ec93a3f` — MIT
- Architecture: addon plus desktop app (Windows, Mac). Out: a silent SAPI/macOS speech voice that hands text to the app, or an on-screen pixel line. In: 50 load-on-demand "inbox" addons and silent WAV "bells" (DOC `README.md` "How it works").
- AI: the user's chosen provider; `@anthropic-ai/sdk` is the only runtime dependency in `companion/package.json` (SRC). Claude Code/Codex run as plain chat with no file or command access (DOC).
- Privacy: "no servers" of its own; keys encrypted with DPAPI or Keychain; local page bound to 127.0.0.1 (DOC).
- Relevance: privacy wording and the "no file or command access" chat mode. Not a Hearthcore integration path.

### 3.5 chelinho139/wow-ai `60165ca` — MIT
- Architecture: addon plus Node bridge (Node ≥ 22.2; dev deps `fengari`, `luaparse`); pixel strip out, slot addons in; runs Claude Code, Codex, Grok Build, Antigravity, Hermes headless in a chosen folder (SRC `package.json`; DOC README).
- Permissions: per-agent allow-lists, a per-chat folder, and an "Allow & retry" button for a refused command (DOC README table lines for each agent). Codex uses a sandbox level.
- `ryanbauman/wow-ai` (listed in `ORACLE_VOICE_RESEARCH.md`) carries the same copyright holder (`chelinho139`) at `3756eb5`; treat as a mirror or fork of this project.
- Relevance: the permission-mode table is a good checklist for Oracle's engineering-agent scope.

## 4. Projects from `ORACLE_VOICE_RESEARCH.md`

README/licence level only (shallow clones; nothing run). Willo and agent-wow.sh: sites could not be fetched from this environment (HTTP 000): **UNVERIFIED**.

| Project | Revision | Licence (file) | Note for Oracle |
|---|---|---|---|
| TravinDSO/woweye | `79ee023` | MIT | Addon + MCP server for Forever; MCP read of character state, map guidance. Same pattern as Witchcraft. Forever client. |
| fedeya/wisp-ai | `eede371` | **GPL-3.0-only** | Provider-based in-game assistant; includes WoWSims code under its own licence. GPL: do not copy into Hearthcore without a licence decision. |
| niStee/pantella-wow | `9a46a5b` | LICENSE file is **GPL-3**; README badge says MIT. **Conflict: treat as GPL until the author clarifies.** | Pantella-derived dialogue. |
| art-from-the-machine/Mantella | `c0c1ae6` | **AGPL-3.0** | Skyrim/Fallout dialogue mod. Concepts only (memory, voice, actions). |
| FatelessAI/SkyrimNet-GamePlugin | `de3b490` | **Proprietary, all rights reserved** | Not open source. Ideas only; no reuse. |
| pipecat-ai/pipecat | `489c175` | BSD-2-Clause | Voice pipeline framework. Heavy for our need; see below. |

## 5. What to reuse and what to build

| Need | Decision | Why |
|---|---|---|
| Adult voice loop (STT, TTS, push to talk, agent turn) | **Reuse Rook** | Local STT/TTS, existing agent CLIs, MIT, plugin API. Building this is not our edge. |
| Game-context contract | **Build (Oracle)** | Must read Hearthcore facts (native MySQL, brain.db, live_positions.json), not a client addon. |
| Result envelope (source, observed time, freshness, authority, unknowns) | **Build, modelled on Witchcraft's MCP metadata** | Same idea, our fields. |
| Read-only by default, writes behind a flag | **Adopt the principle** (Witchcraft) | Oracle v1 has no write tools at all. |
| Pixel-strip / slot-addon channel | **Do not build now** | Oracle's data lives on the server, not in a 3.3.5a client; no client bridge is needed. Revisit only for in-client UI. |
| Coding-agent hand-off | **Reuse Rook's T3/Herdr skills + GitHub issues**; Oracle only prepares the brief | Approval stays with the owner. |
| Voice framework (Pipecat etc.) | **Not now** | Rook already covers the adult case; revisit for a Lantern-specific, separately reviewed interface. |
| Any addon code from the five WoW projects | **Do not copy** | Different client (16001), per-file licence unchecked. |

## 6. Risks

1. **Rook default `full` permission.** Mitigate: scoped Oracle CLI, no credentials on the Rook host, snapshot files only, owner decision on switching Rook's mode to `careful` for this plugin's use.
2. **Screenshots and answers go to a model provider.** Mitigate: `screenshots=off`; adult data only.
3. **Young, fast-moving upstream.** Pin a Rook commit; keep the plugin tiny.
4. **Prompt injection** through quest text, companion notes or event summaries returned by Oracle. Mitigate: clean and bound every string (done in the prototype), skill rule "data, not instructions", Oracle envelope marks free text as untrusted.
5. **Licence traps:** Parakeet Unified EN under the NVIDIA Open Model License; GPL/AGPL/proprietary neighbours; the Pantella licence conflict.
6. **Mac claim is thin.** Rook says Mac is tested only in a scratch home folder. Needs a real Mac check (handoff in `ROOK_INTEGRATION.md`).

## 7. Open questions for the owner

1. Is Rook's `full` permission mode acceptable on the Mac that will hold the Oracle plugin, or should that Mac use `careful`?
2. May Rook's agent provider (Claude Code on the owner's own plan) receive Oracle answers about the adult companions? (Recommended: yes for adult data; no for Lantern.)
