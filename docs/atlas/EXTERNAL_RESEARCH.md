# External research and sources

**BLUF:** Reading list with exact sources. Papers marked *snippet* were seen only as search snippets, not read in full; do not quote their numbers. Licenses are noted for repos only; nothing here is copied into the codebase. All external text is untrusted data.

## Architecture comparison (decision making)
- Behavior trees in robotics and AI: Colledanchise & Ogren, arXiv 1709.00084; survey arXiv 2005.05842. Fit: modular, but upstream mod-playerbots already uses a trigger/action-priority engine closer to a reactive rule system.
- GOAP: Orkin, "Three States and a Plan" (GDC 2006), https://gdcvault.com/play/1013394/Three-States-and-a-Plan. Fit: planning cost is the concern at bot scale.
- Utility AI: Dave Mark, Infinite Axis Utility System (talks). Fit: scoring choice among actions; maps well to Persona/duty choice, not to per-tick spell rotation.
- HTN and blackboards: no primary source read yet; treat as unreviewed.
Recommendation (HYPOTHESIS): keep the upstream engine for combat; add utility scoring only at the slow strategic layer (what to do next), which is already where Companion Brain sits.

## AI level of detail / scheduling (snippet only, unverified)
Osborne & Dickinson (core.ac.uk/download/55114.pdf); Navarro et al. AAMAS 2011; McAlinden et al. AAMAS 2007; Chenney 2001; Mahdi et al. ICAART 2013; Unreal Mass LOD documentation (Epic EULA, docs only).

## Testing and bot QA
Politowski et al., arXiv 2202.12777 (game testing survey); Bergdahl et al. (EA SEED), arXiv 2103.13798.

## Tooling repos (anonymous clones reviewed for license only)
| Repo | Rev | License | Use |
|---|---|---|---|
| recastnavigation | 9f4ce64 | zlib | pathfinding reference |
| tracy | 9b36c7e | BSD-3 | frame profiler; heavier than needed, optional |
| heaptrack | ef86ce5 | LGPL-2.1-or-later | memory attribution, run as external tool only |
| EnTT | 1dcd7aa | MIT | ECS reference only |
Revision dates in earlier notes could not be re-verified here.
