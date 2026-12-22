# Hearthcore: rules for coding agents

Read `README.md` (map and safety invariants), `docs/NORTH_STAR.md`, and the playbook in `.agents/skills/hearthcore-qa-playbook/SKILL.md` (known pitfalls) first. This file sets how much to check.

## Must stay true
- Family play does not change. A cooperative or lab feature runs only in groups with bots only. `tests/test_owner_led_invariance.py` guards this; never loosen it.
- No model runs inside the game loop. The server and MySQL decide what is true.
- Progress is rules-true: no invented XP, gear or levels.
- Tests and scripts use an isolated test database that you name in full (host, port and database). An empty `HEARTHCORE_DB_HOST` means the production container, so never leave it empty for a tool that connects.
- No secrets, dumps or chat logs in the repo.
- After a change to the C++ mirror, run `python3 ops/native-build/rehash-mirror-state.py`, then `tests/test_native_mirror_verify.py`.

## How much to check
The full suite takes about 5 minutes for some 1,500 tests. CI runs it on every push (`python -m unittest discover -s tests`). Check for Risky first.
- **Risky change** (anything a family group can reach, locks, death and rez, database writes, a server build): check as much as you need, and say what nobody has tested in the game. Size does not matter.
- **Small change** (docs, a log line, one value outside companion behaviour): run the test files for the area you changed, and `tests/test_owner_led_invariance.py` (10 seconds), once. Then push.
- **Normal change:** the same, plus the tests of every module that calls the code you changed. Let CI do the full run and wait for both CI jobs to be green before a merge. Do not run the full suite locally as well, and do not repeat a run that passed.
- **After merges:** one full run on `master` for a batch of merges, not one for each merge. Run it at once only when two merged PRs change the same files.
- A test that only reads the C++ source text does not prove behaviour. Prefer a compiled test of the decision.

## Before you call it done
- Try five inputs that can break the rule: nobody online, the owner in the group, two bots at once, a dead or logged-out bot, and an instance change.
- For something the family sees (the LoganReads addon, quest text, the dashboard), show only the output to a new subagent, say who it is for, and fix what is true. Two rounds at most.
- Do the whole issue in one PR when its parts touch the same files.
- Another agent's objection is a claim. Check it in the code before you act on it.
