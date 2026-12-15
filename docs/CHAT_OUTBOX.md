# Companion chat outbox runbook

The feature is OFF by default on both the Python side and the game side.

**Owner decision 2026-12-14: no content filtering is wanted; the child rules stay in the code, switched off.**

This page describes only what the code does. Sources: `hearthcore/chatter.py`, `ops/sql/companion_chat_outbox.sql`, `ops/chat_filter_eval.py`, `ProcessChatOutbox` in `mod-playerbots-companions/src/Bot/CompanionBrain.cpp`, `mod-playerbots-companions/src/Bot/CompanionChatFilterLogic.h`, the call site in `hearthcore/bridge.py` and the pacing gate in `hearthcore/budget.py`.

## What the feature does

A companion bot says one short in-character line in guild chat when a milestone happens.

1. The Python brain cycle (`hearthcore/bridge.py`, run by `hearthcore-brain.timer`, every 15 minutes) calls `maybe_enqueue_companion_chat` from `hearthcore/chatter.py`. It runs only in the apply path, only when `HEARTHCORE_CHAT_ENABLED` is on.
2. It reads the newest milestone (`event_journal.is_milestone = 1`, at most 30 minutes old). It asks a Claude model for one line. It checks the line. It writes a row into the MySQL table `companion_chat_outbox` with status `queued`.
3. The worldserver module (`CompanionBrain::ProcessChatOutbox`) reads queued rows, checks them again with its own C++ filter, and makes the bot speak. It never trusts the Python side.
4. Every step is logged to the SQLite table `chat_audit` in `brain.db`.

Limits per run: at most 1 message is queued per brain cycle (guild only). The game side handles at most 3 rows per pass. A pass runs every 60 seconds (`PROPOSAL_REFRESH_MS = 60000`). A queued row expires after 20 minutes (`OUTBOX_TTL_SEC`).

## It is OFF by default

Both sides are off until the owner turns them on. Both must be on for a message to reach the game.

| Side | Switch | Default |
|---|---|---|
| Python | env `HEARTHCORE_CHAT_ENABLED` (`1`, `true`, `yes`, `on`) | off |
| Game | conf `AiPlayerbot.Companion.ChatOutbox.Enabled` | `0` (off) |

Without the table `companion_chat_outbox` both sides fail closed (the game side logs `companion_chat_outbox table absent, skipping`).

## All switches and their defaults

Python side (environment; `hearthcore.provider.load_env` loads `.env` in the repo root and `runtime/dashboard_overrides.env` for the brain command):

| Variable | Default | Effect |
|---|---|---|
| `HEARTHCORE_CHAT_ENABLED` | off | Master switch for the producer. |
| `HEARTHCORE_CHAT_CHILD_MODE_ALL` | `0` | `1`/`true`/`yes`/`on`: every message uses the child audience. |
| `HEARTHCORE_CHAT_CHILD_ACCOUNTS` | not set | Comma list of names. If the variable exists (even empty) it replaces the conf list. |
| `HEARTHCORE_PLAYERBOTS_CONF` | not set | Path of the playerbots conf. Used only to read `AiPlayerbot.Companion.ChatOutbox.ChildAccounts` when the variable above is absent. |
| `HEARTHCORE_SMART_PACING` | off | Must be on, or no chat is generated (see "Cost and the budget gate"). |
| `ANTHROPIC_API_KEY` | not set | Needed for the model call. |
| `HEARTHCORE_CREDIT_USD` | `98.0` | Budget input (monthly cap defaults to 88% of it, between 1 and 85). |
| `HEARTHCORE_MONTHLY_BUDGET_USD` | derived from the line above | Monthly USD cap. |
| `HEARTHCORE_DAILY_CALL_CAP` | `500` | Daily call cap shared with the rest of the brain. |
| `HEARTHCORE_DAILY_BUDGET_USD` | not set | Optional daily USD cap. |

Game side (`AiPlayerbot.Companion.ChatOutbox.*`, read on every pass):

| Key | Default | Effect |
|---|---|---|
| `Enabled` | `0` | Kill switch. `0` stops all delivery. |
| `ChildModeAll` | `0` | `1`: child audience for every message. |
| `ChildAccounts` | empty | Comma list of lower-cased names. A listed player online makes the guild audience child. |
| `AllowWhisper` | `0` | Whisper rows are rejected with `whisper_disabled` while `0`. |
| `AllowMail` | `0` | Mail rows are rejected with `mail_disabled` while `0`. |
| `AllowedRecipients` | empty | Comma list of names that may get whispers or mail. When empty, only the online owner may. |

## Channels

The table allows `guild`, `whisper` and `mail`. The Python producer only creates `guild` rows. Whisper and mail are off by default on the game side (`AllowWhisper`, `AllowMail` both `0`). If either is turned on, a recipient must pass `AllowedRecipients` (or be the online owner when the list is empty), and the message is filtered for that recipient's audience. A mail subject is filtered too.

## Audience: adult by default, optional child mode

- **Adult (default).** The audience is adult unless `ChildModeAll` is on or a child account is online. Adult messages get the always-on refusals (below). The child rules and the second model check do not run.
- **Child mode.** Child accounts, or child-mode-all, switch the audience to child. Python then also applies: the child word rules (second person, questions, plans, secrecy, harm, personal topics, insults and so on), refusal of addressing a player by name, refusal of unapproved capitalised name pairs, a requirement that the line names something from the event, and a **second model check**. That check calls `claude-haiku-5-5` and accepts only the exact word `ALLOW`. Any other answer, an error, or an exhausted budget refuses the line. The check runs only for a child audience.
- The C++ consumer chooses the child audience when `ChildModeAll` is on or a `ChildAccounts` player is online, and then applies its own child rules.

## Always refused (every audience, both sides)

The same checks exist in `chatter.check_chat_message` and `CompanionChatFilter::CheckMessage`:

- Fewer than 4 bytes (`too_short`) or more than **255 bytes** (`too_long`).
- Control characters and any byte outside printable ASCII (`non_printable`). Common typographic quotes and dashes are first changed to ASCII.
- The pipe character `|`, which starts WoW escape codes (`wow_escape_pipe`).
- Masked words (`masked_word`) and slash commands (`slash_command`).
- Links and domains (`url_or_domain`), email addresses (`email_address`), phone-like digit runs (`contact_digits`).
- Severe profanity and AI or out-of-character leaks (`profanity_or_ooc`). The phrase list (identical in Python and C++) includes "as an ai", "language model", "claude", "llm", "prompt", "ai", "bot", "chatbot", "system prompt".

A refused message is never rewritten.

## Turn it on (owner only)

Nothing below is done by any script or PR.

1. Create the table. Run `ops/sql/companion_chat_outbox.sql` by hand, as the owner, in the characters database that the worldserver uses (the same one `CharacterDatabase` queries). Do this **before** step 3: the game side checks once per worldserver run whether the table exists and remembers the answer (`gChatOutboxTableChecked`). If you enable the key first, the table is not found until the worldserver restarts.
2. Python: set `HEARTHCORE_CHAT_ENABLED=1` and `HEARTHCORE_SMART_PACING=1` in `.env`. Check that `ANTHROPIC_API_KEY` is set. The next brain cycle picks it up (each cycle is a new process).
3. Game: set `AiPlayerbot.Companion.ChatOutbox.Enabled = 1` in the playerbots conf. The consumer reads the key on every pass (every 60 seconds).
4. Optional: set the audience keys (`ChildModeAll`, `ChildAccounts`) and, only if wanted, `AllowWhisper`, `AllowMail`, `AllowedRecipients`.
5. Watch the first messages with the queries below.

## Turn it off at once (kill switch)

- **Game:** set `AiPlayerbot.Companion.ChatOutbox.Enabled = 0`. The consumer returns before it reads any row, so nothing more is sent.
- **Python:** remove or set `HEARTHCORE_CHAT_ENABLED` to `0` in `.env`. No new rows are made from the next brain cycle.
- Rows already queued expire after 20 minutes (`ttl_expired`).

## Cost and the budget gate

Chat is made only when smart pacing is on (`HEARTHCORE_SMART_PACING`) and the budget tier is one of:

| Tier | Model used for the chat line | Effort |
|---|---|---|
| `full_sonnet` | `claude-sonnet-5-5` | `low` |
| `max_quality` | `claude-sonnet-5-5` | `low` |
| `boost_qm` | `claude-haiku-5-5` | `low` |
| `conserve`, `economy` | none (no chat) | - |

Tiers come from the daily allowance (`usable remaining budget / days left`): below 0.25 USD is `conserve`, below 0.60 `economy`, below 1.40 `boost_qm`, below 2.50 `full_sonnet`, else `max_quality` (`recommend_pacing` in `hearthcore/budget.py`).

Cost per message, worst case reserved before the call (from `conservative_max_cost_usd`, 200 output tokens and at least 625 input tokens, with the prices in `MODEL_PRICING`): about 0.0033 USD with Sonnet, about 0.00016 USD with Haiku. The ledger then records the real usage. In child mode one more Haiku call is reserved at the same worst case. Adult mode makes one call. Every call is reserved through the same ledger as the rest of the brain, so the monthly cap and daily call cap apply (`BudgetExceeded` stops the run; the brain logs `companion_chat_outbox skipped`).

## Cooldowns

From `chatter.check_cooldowns`, using `chat_audit` rows with status `queued` or `sent`:

- Same milestone (`event_source_id`) twice: `duplicate_event`.
- Same bot within 3 hours: `bot_cooldown`.
- Any guild message within 25 minutes: `guild_global_cooldown`.
- Whisper to the same recipient within 60 minutes: `recipient_whisper_cooldown` (whisper channel only).

Other early stops return a reason without a model call: `pacing_gate:<tier>`, `no_human_online`, `no_event_journal`, `no_recent_milestone`, `sender_offline`, `missing_guid`.

On the game side a row is marked `skipped` (`sender_offline`, `no_bot_ai`, `sender_busy`, `no_owner_online`, `target_offline`), `rejected` (a filter reason, `whisper_disabled`, `mail_disabled`, `recipient_not_allowed`, `unknown_channel`) or `expired` (`ttl_expired`). The bot must be alive, out of combat, and an owner must be online for guild lines.

## Where to read what was sent and what was refused

The Python side writes every generated, queued and refused line (with the refused text and the reason) to `chat_audit` in `brain.db` (default `runtime/brain.db`, under `HEARTHCORE_RUNTIME_DIR` if set). Rows older than 90 days are deleted. Delivery results from the game table are copied back into `chat_audit` for rows still `queued`.

Last 20 lines, newest first:

```bash
sqlite3 runtime/brain.db "SELECT datetime(created_at,'unixepoch'), sender_name, channel, status, reject_reason, body FROM chat_audit ORDER BY id DESC LIMIT 20;"
```

Why things were refused, counted:

```bash
sqlite3 runtime/brain.db "SELECT status, reject_reason, COUNT(*) FROM chat_audit GROUP BY status, reject_reason ORDER BY 3 DESC;"
```

The game side also logs `[CompanionChat] ... sent guild message id=...` to the `playerbots` log, and every row in MySQL `companion_chat_outbox` has `status`, `sent_at` and `fail_reason`.

## Nothing is sent: check in this order

1. `HEARTHCORE_CHAT_ENABLED` is on in the environment the brain command reads, and `ANTHROPIC_API_KEY` is set.
2. The table `companion_chat_outbox` exists, and the worldserver was started (or the key first enabled) after it was created.
3. `AiPlayerbot.Companion.ChatOutbox.Enabled = 1`.
4. Smart pacing is on and the tier is `boost_qm` or higher. A `pacing_gate:<tier>` reason in the brain log or result means no.
5. A human is online, a milestone is less than 30 minutes old, and the sender bot is online with a guid (`no_human_online`, `no_recent_milestone`, `sender_offline`, `missing_guid`).
6. Cooldowns and filters: look at `chat_audit` for `duplicate_event`, `bot_cooldown`, `guild_global_cooldown`, or a refusal reason, and at `companion_chat_outbox.fail_reason` for `sender_busy`, `no_owner_online`, `ttl_expired`.
