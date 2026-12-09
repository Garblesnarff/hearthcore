# Mining and herbalism guidance: bounded read-only protocol (DESIGN ONLY)

**Nothing in this file is implemented.** It makes no claim that live resource detection or TomTom waypoints work.
Parent roadmap: issue #152 (Phase 2).

## Finding: the client does not give us live node coordinates (source-inspected, not client-verified)

In the one Blizzard 3.3.5 UI file inspected (`FrameXML/Minimap.lua`, which only manages tracking *types* via `GetNumTrackingTypes` / `GetTrackingInfo` / `SetTracking`-style calls) no function lists nearby gatherable objects. The rest of the client API was not exhaustively searched. Tracking blips are drawn by the
client engine. Addons such as GatherMate record nodes that the player *found*, which are recorded sightings, not proof of
current availability. A client-only prototype therefore cannot say "Copper nearby" truthfully. This is a source-inspection
conclusion and needs a real-client check (checklist item G1).

## If server support is wanted: protocol sketch

Direction: server to addon only. Purpose: say "a node you could see is within N yards". The server never receives
instructions from the addon.

| Property | Rule |
|---|---|
| Transport | Not chosen. Do **not** assume AIO, Eluna or a chat-addon channel exists; the owner must pick one after checking what the realm runs. |
| Scope | One authorised player character, requested by that character's own addon only. |
| Query | Read-only, once per 5 seconds at most, radius <= the normal discovery radius (about 40 yd), same map / instance / phase, only for professions the character has and the skill level can gather, only while the matching tracking is active. |
| Result | At most 3 nodes: `{ id, type, x, y, z, map, observedAt }` with ids stable per spawn. `observedAt` is server time. |
| Freshness | `live` (< 10 s old), `stale` (older, never shown as present), `unknown`. The addon shows only `live`. |
| Safety | Never include nodes beyond normal sight, hidden or quest-gated nodes, or nodes inside hostile camps flagged by the server. No pathing, no movement. |
| Limits | Message size cap, rate limit per account, drop on malformed input, no executable content, no free text. |
| Child safety | Cue is optional and parent-enabled (`gather on|off`), quiet mode, no streaks, no pressure to detour. |
| TomTom | Optional. If `TomTom` is absent the addon skips waypoints. Coordinate conversion (world x/y to map fractions per zone) and the real TomTom API (`AddMFWaypoint` / `AddZWaypoint`) must be verified against the installed version before any code. Existing quest waypoints must be saved and restored. |
| Cost | The native query reuses the existing spatial lookup. It must be measured on a staging server (Crucible) before use. |

## Acceptance (from issue #152, Phase 2) still open

Source-backed feasibility decision, live-vs-recorded distinction, one temporary waypoint, de-duplication, stale removal,
restoration of prior navigation, tracking off, TomTom absent, bounded query cost, no cross-character leakage; in-game test
on spawned and despawned nodes.
