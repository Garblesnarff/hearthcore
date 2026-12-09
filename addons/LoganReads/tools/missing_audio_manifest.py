#!/usr/bin/env python3
"""Write docs/lantern/MISSING_AUDIO_MANIFEST.json: what the compact keyboard layout and the pet/profession
prompts would need recorded, and where the existing audio sources disagree. Generates NO audio, spends NO money.

Usage: python3 missing_audio_manifest.py [--check]
  --check   exit 1 if the committed manifest is out of date (used by the unit tests)
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADDON = HERE.parent
REPO = ADDON.parent.parent
OUT = REPO / "docs" / "lantern" / "MISSING_AUDIO_MANIFEST.json"


def generator_lines() -> dict[str, str]:
    """LINES dict of make_coach_audio.py, read without importing it (no side effects)."""
    tree = ast.parse((HERE / "make_coach_audio.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "LINES":
            return ast.literal_eval(node.value)
    raise SystemExit("LINES not found")


def manifest_names() -> set[str]:
    text = (ADDON / "LoganReads_Coach_Audio.lua").read_text(encoding="utf-8")
    return set(re.findall(r'\["([^"]+)"\]\s*=\s*true', text))


def compact_layouts() -> dict[str, str]:
    """ability -> compact key, for every class in K.COMPACT. Form suffixes are not spoken ("Mangle (Cat)" -> "Mangle").
    Death Coil is in two classes (warlock, death knight) and must have the same key in both: they share one clip."""
    text = (ADDON / "LoganReads_Keys.lua").read_text(encoding="utf-8")
    block = text[text.index("K.COMPACT"):]
    block = block[: block.index("\n}\n")]
    out = {}
    for key, name in re.findall(r'\[?"?([A-Za-z0-9])"?\]?\s*=\s*"([^"]+)"', block):
        name = re.sub(r" \((Cat|Feral)\)$", "", name)
        if out.setdefault(name, key) != key:
            raise SystemExit(f"{name} has two compact keys but only one clip: {out[name]} and {key}")
    return out


def build() -> dict:
    lines = generator_lines()
    manifest = manifest_names()
    compact = compact_layouts()
    spoken = {}  # ability -> (clip id, key spoken by the recorded level-1 clip)
    for clip, text in lines.items():
        m = re.match(r"^Press (\w)! (.+)!$", text)
        if clip.startswith("L1_") and m:
            spoken[m.group(2)] = (clip, m.group(1))
    wrong, wanted = [], []
    for ability, key in sorted(compact.items()):
        if ability in spoken and spoken[ability][1] != key:
            clip, old = spoken[ability]
            wrong.append({"clip": clip, "says": f"Press {old}!", "compact_layout_key": key,
                          "runtime_behaviour": "addon plays the ability-only L2 clip instead; the screen shows the real key"})
        if ability in spoken:
            slug = spoken[ability][0][3:]
        else:
            slug = re.sub(r"[^a-z0-9]", "", ability.lower())
        wanted.append({"id": f"K_{slug}", "text": f"Press {key}! {ability}!"})
    return {
        "schema": 1,
        "note": "Request list only. Nothing here is generated, wired into the addon or paid for. Visual prompts "
                "(big key letter and ability name) always work without audio.",
        "level1_clips_that_are_wrong_under_the_compact_layout": wrong,
        "wanted_compact_level1_clips": wanted,
        "wanted_pet_and_care_clips": [
            {"id": "pet_attack", "text": "Send your pet!"},
            {"id": "pet_follow", "text": "Call your pet back!"},
            {"id": "pet_call", "text": "Call your pet!"},
            {"id": "pet_feed", "text": "Feed your pet!"},
        ],
        "wanted_profession_clips": [
            {"id": "prof_craft", "text": "You can make something!"},
            {"id": "prof_train", "text": "Visit a trainer!"},
        ],
        "source_discrepancies": {
            "manifest_entries_without_generator_line": sorted(n for n in manifest if n not in lines),
            "generator_lines_missing_from_manifest": sorted(n for n in lines if n not in manifest),
            "manifest_header_claims": "ElevenLabs voice: Liam",
            "generator_claims": "Piper voice (must match the quest audio)",
            "audio_files_in_repository": "none (audio/ is not tracked); cannot verify the mp3 files from the cloud",
        },
    }


def main() -> int:
    data = json.dumps(build(), indent=2, sort_keys=True) + "\n"
    if "--check" in sys.argv:
        return 0 if OUT.exists() and OUT.read_text(encoding="utf-8") == data else 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(data, encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
