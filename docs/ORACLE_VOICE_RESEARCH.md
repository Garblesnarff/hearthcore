# Oracle and conversational civilization — research charter

## Mission and constraints
Build a shared authoritative world-intelligence gateway for operator Jarvis, autonomous player dialogue, and Lantern. Exploit existing tools and increasingly cheap intelligence rather than reinventing commodity infrastructure. Infinite Realms is the owner's primary project; minimize owner attention, maintenance and recurring expense. Research goal: near-zero marginal voice costs, aspirational <= USD 1/month for family voice use; evaluate <= USD 5/month fallback, never spend without an approved cap. No new paid service assumed.

## External research queue
Investigate upstream source, exact revisions, license, dependencies, maintenance, 3.3.5a compatibility and reusable components; links are leads, not verified compatibility or permission to copy.
- Willo (https://willocompanion.com/): UX, contextual voice and memory.
- https://github.com/ryanbauman/wow-ai and https://github.com/TravinDSO/woweye : agent/client context bridges, navigation, external tools.
- https://github.com/fedeya/wisp-ai and https://github.com/niStee/pantella-wow : quest/gear assistance and dialogue.
- https://agent-wow.sh/ : protocol-based agent experimentation and native navigation.
- https://github.com/art-from-the-machine/Mantella and https://github.com/FatelessAI/SkyrimNet-GamePlugin : game-grounded dialogue, memory, voice and action.
- https://github.com/pipecat-ai/pipecat : interchangeable voice providers; also evaluate LiveKit Agents and direct SDKs to avoid unnecessary framework overhead.
- https://arxiv.org/abs/2304.03442 and https://voyager.minedojo.org/ : social memory, reflection and reusable skills.

## Architecture
Versioned read-only world context and scoped tools over a small authenticated gateway, shared by operator assistant, persona dialogue and Lantern. Investigate native addon messages on installed fork; desktop audio client handles mic and playback. Prefer authoritative events over screen capture, no client injection. MCP as optional adapter to shared typed tools. Bind identity, actual goals, inventory and verified memories; distinguish unknown/stale data. Native server validates all actions; requests are proposals, not commands that override autonomy. No model inference on game tick. No unreviewed code execution or deployment.

## Voice research: native realtime first
Do not mandate STT/LLM/TTS. Benchmark native speech-to-speech (Gemini Live, OpenAI Realtime/Live, other eligible low-cost APIs), local speech-to-speech (Moshi/PersonaPlex candidates, verify Apple Silicon feasibility), and local modular fallback (Whisper-family ASR, small text model, Kokoro/Piper). Prefer direct SDK prototype over unnecessary orchestration. Model and transport replaceable; persistent identity/history remains outside provider session. Use existing Mac for inference, keep Acer worldserver isolated. Explore local VAD/PTT, session lifecycle, context deltas, cached audio, short replies and deterministic cues. Do not bill idle gameplay unnecessarily. No cloud fallback without explicit budget/privacy approval.

Pricing references checked 2026-11-30: https://ai.google.dev/gemini-api/docs/pricing/ lists Gemini Live audio input $0.005/min and output $0.018/min paid, free tier uses data to improve products; https://developers.openai.com/api/docs/pricing lists GPT-Live $0.05 active/min, $0.02 standby/min and Realtime mini audio $10/$20 per million input/output tokens. Recheck before experiments. Free cloud tiers only for synthetic/adult test data unless child use, retention and processing terms independently approved. Provider age eligibility and consent must be verified; no child audio to unapproved providers.

## Evidence and delivery
Independent agents produce reproducible small prototypes, license inventory, exact reusable code locations and measured p50/p95 first audio latency, interruption handling, context/tool accuracy, cost per useful conversation minute and per session, peak RAM/CPU, game tick impact, reconnect behavior, silence billing and safeguards. Compare identical synthetic/adult scenarios including 30-minute game session with 2/5/10 minutes actual dialogue. Target no recurring cost and no server tick regression; report tradeoffs rather than invent results. Local energy cost is not zero. Hard caps fail closed; no unlimited sessions.

Milestones: (1) research audit and native addon roundtrip; (2) read-only context gateway and operator voice spike; (3) adult-tested single persona conversation with real state; (4) permissioned proposals for group/crafting/help; (5) separately reviewed Lantern integration; (6) party/proximity/raid voice and natural social conversations rendered only when useful. No requirement to build all at once. Reuse existing Hearthcore memory, goals, budget and observability.

## Child-facing gates
Preserve Project Lantern and existing no raw model chat rule. Parent supervised opt-in, visible push-to-talk, no ambient recording, no persistent raw audio by default, private deletable records, transparent artificial identity, session limit and instant mute/disable. Native audio may be difficult to validate before playback; do not assume transcript moderation after speech protects the child. Evaluate bounded approved utterances or pre-playback validation and fallback to reviewed/local cues; if native provider cannot meet safeguards, adult-only. Test with adults and synthetic cases before any child use; no secrets, emotional pressure, personal-data solicitation or open-ended unreviewed tool access. No claim of educational efficacy.

Documentation and research only; no provider selected, implementation or deployment authorized by this charter.
