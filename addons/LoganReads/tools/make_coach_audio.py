#!/usr/bin/env python3
"""Make the LoganReads coach voice lines with Piper, then write the Lua manifest.

Usage (the voice MUST be the same Piper voice used for the quest audio in audio/):
  python3 make_coach_audio.py --voice /path/to/voice.onnx
  python3 make_coach_audio.py --list          # print the lines only, no audio

Writes:
  audio/coach/<name>.mp3                 one file per line
  LoganReads_Coach_Audio.lua             manifest: name -> true (read by the addon)
Needs: piper (command line, reads text on stdin) and ffmpeg.
"""
import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ADDON = HERE.parent
OUT_DIR = ADDON / "audio" / "coach"
MANIFEST = ADDON / "LoganReads_Coach_Audio.lua"

# name -> text. L1 = key and name (level 1), L2 = name only (level 2).
LINES = {
    "L1_charge": "Press C! Charge!",
    "L2_charge": "Charge!",
    "L1_rend": "Press R! Rend!",
    "L2_rend": "Rend!",
    "L1_heroicstrike": "Press 1! Heroic Strike!",
    "L2_heroicstrike": "Heroic Strike!",
    "L1_battleshout": "Click Battle Shout!",
    "L2_battleshout": "Battle Shout!",
    "L1_thunderclap": "Press T! Thunder Clap!",
    "L2_thunderclap": "Thunder Clap!",
    "L1_victoryrush": "Press V! Victory Rush!",
    "L2_victoryrush": "Victory Rush!",
    "L1_hamstring": "Press H! Hamstring!",
    "L2_hamstring": "Hamstring!",
    "L1_overpower": "Press 2! Overpower!",
    "L2_overpower": "Overpower!",
    "L1_execute": "Press 4! Execute!",
    "L2_execute": "Execute!",
    "L1_mortalstrike": "Press 5! Mortal Strike!",
    "L2_mortalstrike": "Mortal Strike!",
    "L1_bladestorm": "Press 6! Bladestorm!",
    "L2_bladestorm": "Bladestorm!",
    # Hunter Lv 1-80
    "L1_concussiveshot": "Press C! Concussive Shot!",
    "L2_concussiveshot": "Concussive Shot!",
    "L1_serpentsting": "Press R! Serpent Sting!",
    "L2_serpentsting": "Serpent Sting!",
    "L1_huntersmark": "Press T! Hunter's Mark!",
    "L2_huntersmark": "Hunter's Mark!",
    "L1_mendpet": "Press V! Mend Pet!",
    "L2_mendpet": "Mend Pet!",
    "L1_wingclip": "Press H! Wing Clip!",
    "L2_wingclip": "Wing Clip!",
    "L1_arcaneshot": "Press 1! Arcane Shot!",
    "L2_arcaneshot": "Arcane Shot!",
    "L1_raptorstrike": "Press 2! Raptor Strike!",
    "L2_raptorstrike": "Raptor Strike!",
    "L1_autoshot": "Press 3! Auto Shot!",
    "L2_autoshot": "Auto Shot!",
    "L1_killshot": "Press 4! Kill Shot!",
    "L2_killshot": "Kill Shot!",
    "L1_steadyshot": "Press 5! Steady Shot!",
    "L2_steadyshot": "Steady Shot!",
    "L1_multishot": "Press 6! Multi-Shot!",
    "L2_multishot": "Multi-Shot!",
    "L1_revivepet": "Click Revive Pet!",
    "L2_revivepet": "Revive Pet!",
    "L1_aspectviper": "Click Aspect of the Viper!",
    "L2_aspectviper": "Aspect of the Viper!",
    "L1_bestialwrath": "Click Bestial Wrath!",
    "L2_bestialwrath": "Bestial Wrath!",
    "L1_aspecthawk": "Click Aspect of the Hawk!",
    "L2_aspecthawk": "Aspect of the Hawk!",
    "L1_aspectmonkey": "Click Aspect of the Monkey!",
    "L2_aspectmonkey": "Aspect of the Monkey!",
    # Combat Rogue Lv 1-80
    "L1_sinisterstrike": "Press 1! Sinister Strike!",
    "L2_sinisterstrike": "Sinister Strike!",
    "L1_eviscerate": "Press 2! Eviscerate!",
    "L2_eviscerate": "Eviscerate!",
    "L1_sliceanddice": "Press 3! Slice and Dice!",
    "L2_sliceanddice": "Slice and Dice!",
    "L1_rupture": "Press 4! Rupture!",
    "L2_rupture": "Rupture!",
    "L1_riposte": "Press 5! Riposte!",
    "L2_riposte": "Riposte!",
    "L1_adrenalinerush": "Press 6! Adrenaline Rush!",
    "L2_adrenalinerush": "Adrenaline Rush!",
    "L1_cheapshot": "Press C! Cheap Shot!",
    "L2_cheapshot": "Cheap Shot!",
    "L1_kick": "Press R! Kick!",
    "L2_kick": "Kick!",
    "L1_gouge": "Press T! Gouge!",
    "L2_gouge": "Gouge!",
    "L1_evasion": "Press V! Evasion!",
    "L2_evasion": "Evasion!",
    "L1_bladeflurry": "Click Blade Flurry!",
    "L2_bladeflurry": "Blade Flurry!",
    "L1_killingspree": "Click Killing Spree!",
    "L2_killingspree": "Killing Spree!",
    "poison": "Poison your weapon!",
    # Retribution Paladin Lv 1-80
    "L1_judgementoflight": "Press 1! Judgement of Light!",
    "L2_judgementoflight": "Judgement of Light!",
    "L1_crusaderstrike": "Press 2! Crusader Strike!",
    "L2_crusaderstrike": "Crusader Strike!",
    "L1_divinestorm": "Press 3! Divine Storm!",
    "L2_divinestorm": "Divine Storm!",
    "L1_hammerofwrath": "Press 4! Hammer of Wrath!",
    "L2_hammerofwrath": "Hammer of Wrath!",
    "L1_consecration": "Press 5! Consecration!",
    "L2_consecration": "Consecration!",
    "L1_exorcism": "Press 6! Exorcism!",
    "L2_exorcism": "Exorcism!",
    "L1_sealofrighteousness": "Press C! Seal of Righteousness!",
    "L2_sealofrighteousness": "Seal of Righteousness!",
    "L1_sealofcommand": "Press C! Seal of Command!",
    "L2_sealofcommand": "Seal of Command!",
    "L1_hammerofjustice": "Press R! Hammer of Justice!",
    "L2_hammerofjustice": "Hammer of Justice!",
    "L1_holylight": "Press T! Holy Light!",
    "L2_holylight": "Holy Light!",
    "L1_flashoflight": "Press T! Flash of Light!",
    "L2_flashoflight": "Flash of Light!",
    "L1_layonhands": "Press V! Lay on Hands!",
    "L2_layonhands": "Lay on Hands!",
    "L1_judgementofwisdom": "Press H! Judgement of Wisdom!",
    "L2_judgementofwisdom": "Judgement of Wisdom!",
    "L1_blessingofmight": "Click Blessing of Might!",
    "L2_blessingofmight": "Blessing of Might!",
    # Feral Druid Lv 1-80
    "L1_wrath": "Press 1! Wrath!",
    "L2_wrath": "Wrath!",
    "L1_claw": "Press 1! Claw!",
    "L2_claw": "Claw!",
    "L1_mangle": "Press 1! Mangle!",
    "L2_mangle": "Mangle!",
    "L1_ferociousbite": "Press 2! Ferocious Bite!",
    "L2_ferociousbite": "Ferocious Bite!",
    "L1_moonfire": "Press 3! Moonfire!",
    "L2_moonfire": "Moonfire!",
    "L1_rake": "Press 3! Rake!",
    "L2_rake": "Rake!",
    "L1_rip": "Press 4! Rip!",
    "L2_rip": "Rip!",
    "L1_savageroar": "Press 5! Savage Roar!",
    "L2_savageroar": "Savage Roar!",
    "L1_tigersfury": "Press 6! Tiger's Fury!",
    "L2_tigersfury": "Tiger's Fury!",
    "L1_catform": "Press C! Cat Form!",
    "L2_catform": "Cat Form!",
    "L1_faeriefire": "Press R! Faerie Fire!",
    "L2_faeriefire": "Faerie Fire!",
    "L1_rejuvenation": "Press T! Rejuvenation!",
    "L2_rejuvenation": "Rejuvenation!",
    "L1_barkskin": "Press V! Barkskin!",
    "L2_barkskin": "Barkskin!",
    "L1_swipe": "Press H! Swipe!",
    "L2_swipe": "Swipe!",
    "L1_markofthewild": "Click Mark of the Wild!",
    "L2_markofthewild": "Mark of the Wild!",
    # Frost Mage Lv 1-80
    "L1_fireball": "Press 1! Fireball!",
    "L2_fireball": "Fireball!",
    "L1_frostbolt": "Press 1! Frostbolt!",
    "L2_frostbolt": "Frostbolt!",
    "L1_fireblast": "Press 2! Fire Blast!",
    "L2_fireblast": "Fire Blast!",
    "L1_icelance": "Press 3! Ice Lance!",
    "L2_icelance": "Ice Lance!",
    "L1_coneofcold": "Press 4! Cone of Cold!",
    "L2_coneofcold": "Cone of Cold!",
    "L1_frostnova": "Press 5! Frost Nova!",
    "L2_frostnova": "Frost Nova!",
    "L1_icyveins": "Press 6! Icy Veins!",
    "L2_icyveins": "Icy Veins!",
    "L1_summonwaterelemental": "Press C! Summon Water Elemental!",
    "L2_summonwaterelemental": "Summon Water Elemental!",
    "L1_counterspell": "Press R! Counterspell!",
    "L2_counterspell": "Counterspell!",
    "L1_icebarrier": "Press T! Ice Barrier!",
    "L2_icebarrier": "Ice Barrier!",
    "L1_blink": "Press V! Blink!",
    "L2_blink": "Blink!",
    "L1_polymorph": "Press H! Polymorph!",
    "L2_polymorph": "Polymorph!",
    "L1_evocation": "Click Evocation!",
    "L2_evocation": "Evocation!",
    "L1_frostarmor": "Click Frost Armor!",
    "L2_frostarmor": "Frost Armor!",
    "L1_icearmor": "Click Ice Armor!",
    "L2_icearmor": "Ice Armor!",
    "L1_arcaneintellect": "Click Arcane Intellect!",
    "L2_arcaneintellect": "Arcane Intellect!",
    # Demonology Warlock Lv 1-80
    "L1_shadowbolt": "Press 1! Shadow Bolt!",
    "L2_shadowbolt": "Shadow Bolt!",
    "L1_corruption": "Press 2! Corruption!",
    "L2_corruption": "Corruption!",
    "L1_curseofagony": "Press 3! Curse of Agony!",
    "L2_curseofagony": "Curse of Agony!",
    "L1_immolate": "Press 4! Immolate!",
    "L2_immolate": "Immolate!",
    "L1_drainlife": "Press 5! Drain Life!",
    "L2_drainlife": "Drain Life!",
    "L1_deathcoil": "Press 6! Death Coil!",
    "L2_deathcoil": "Death Coil!",
    "L1_soulfire": "Press C! Soul Fire!",
    "L2_soulfire": "Soul Fire!",
    "L1_drainsoul": "Press R! Drain Soul!",
    "L2_drainsoul": "Drain Soul!",
    "L1_fear": "Press T! Fear!",
    "L2_fear": "Fear!",
    "L1_lifetap": "Press V! Life Tap!",
    "L2_lifetap": "Life Tap!",
    "L1_incinerate": "Press H! Incinerate!",
    "L2_incinerate": "Incinerate!",
    "L1_summonfelguard": "Click Summon Felguard!",
    "L2_summonfelguard": "Summon Felguard!",
    "L1_summonvoidwalker": "Click Summon Voidwalker!",
    "L2_summonvoidwalker": "Summon Voidwalker!",
    "L1_summonimp": "Click Summon Imp!",
    "L2_summonimp": "Summon Imp!",
    "L1_demonarmor": "Click Demon Armor!",
    "L2_demonarmor": "Demon Armor!",
    "L1_felarmor": "Click Fel Armor!",
    "L2_felarmor": "Fel Armor!",
    # Shadow Priest Lv 1-80
    "L1_smite": "Press 1! Smite!",
    "L2_smite": "Smite!",
    "L1_mindflay": "Press 1! Mind Flay!",
    "L2_mindflay": "Mind Flay!",
    "L1_shadowwordpain": "Press 2! Shadow Word: Pain!",
    "L2_shadowwordpain": "Shadow Word: Pain!",
    "L1_mindblast": "Press 3! Mind Blast!",
    "L2_mindblast": "Mind Blast!",
    "L1_vampirictouch": "Press 4! Vampiric Touch!",
    "L2_vampirictouch": "Vampiric Touch!",
    "L1_devouringplague": "Press 5! Devouring Plague!",
    "L2_devouringplague": "Devouring Plague!",
    "L1_shadowworddeath": "Press 6! Shadow Word: Death!",
    "L2_shadowworddeath": "Shadow Word: Death!",
    "L1_powerwordshield": "Press C! Power Word: Shield!",
    "L2_powerwordshield": "Power Word: Shield!",
    "L1_psychicscream": "Press R! Psychic Scream!",
    "L2_psychicscream": "Psychic Scream!",
    "L1_lesserheal": "Press T! Lesser Heal!",
    "L2_lesserheal": "Lesser Heal!",
    "L1_flashheal": "Press T! Flash Heal!",
    "L2_flashheal": "Flash Heal!",
    "L1_renew": "Press V! Renew!",
    "L2_renew": "Renew!",
    "L1_shadowform": "Click Shadowform!",
    "L2_shadowform": "Shadowform!",
    "L1_powerwordfortitude": "Click Power Word: Fortitude!",
    "L2_powerwordfortitude": "Power Word: Fortitude!",
    # Enhancement Shaman Lv 1-80
    "L1_lightningbolt": "Press 1! Lightning Bolt!",
    "L2_lightningbolt": "Lightning Bolt!",
    "L1_stormstrike": "Press 2! Stormstrike!",
    "L2_stormstrike": "Stormstrike!",
    "L1_lavalash": "Press 3! Lava Lash!",
    "L2_lavalash": "Lava Lash!",
    "L1_earthshock": "Press 4! Earth Shock!",
    "L2_earthshock": "Earth Shock!",
    "L1_flameshock": "Press 5! Flame Shock!",
    "L2_flameshock": "Flame Shock!",
    "L1_feralspirit": "Press 6! Feral Spirit!",
    "L2_feralspirit": "Feral Spirit!",
    "L1_shamanisticrage": "Press C! Shamanistic Rage!",
    "L2_shamanisticrage": "Shamanistic Rage!",
    "L1_windshear": "Press R! Wind Shear!",
    "L2_windshear": "Wind Shear!",
    "L1_healingwave": "Press T! Healing Wave!",
    "L2_healingwave": "Healing Wave!",
    "L1_lesserhealingwave": "Press T! Lesser Healing Wave!",
    "L2_lesserhealingwave": "Lesser Healing Wave!",
    "L1_rockbiterweapon": "Click Rockbiter Weapon!",
    "L2_rockbiterweapon": "Rockbiter Weapon!",
    "L1_flametongueweapon": "Click Flametongue Weapon!",
    "L2_flametongueweapon": "Flametongue Weapon!",
    "L1_windfuryweapon": "Click Windfury Weapon!",
    "L2_windfuryweapon": "Windfury Weapon!",
    "L1_watershield": "Click Water Shield!",
    "L2_watershield": "Water Shield!",
    "L1_lightningshield": "Click Lightning Shield!",
    "L2_lightningshield": "Lightning Shield!",
    # Blood Death Knight Lv 55-80
    "L1_deathstrike": "Press 1! Death Strike!",
    "L2_deathstrike": "Death Strike!",
    "L1_deathgrip": "Press 2! Death Grip!",
    "L2_deathgrip": "Death Grip!",
    "L1_icytouch": "Press 3! Icy Touch!",
    "L2_icytouch": "Icy Touch!",
    "L1_plaguestrike": "Press 4! Plague Strike!",
    "L2_plaguestrike": "Plague Strike!",
    "L1_bloodstrike": "Press 5! Blood Strike!",
    "L2_bloodstrike": "Blood Strike!",
    "L1_heartstrike": "Press 5! Heart Strike!",
    "L2_heartstrike": "Heart Strike!",
    "L1_pestilence": "Press C! Pestilence!",
    "L2_pestilence": "Pestilence!",
    "L1_mindfreeze": "Press R! Mind Freeze!",
    "L2_mindfreeze": "Mind Freeze!",
    "L1_runestrike": "Press T! Rune Strike!",
    "L2_runestrike": "Rune Strike!",
    "L1_iceboundfortitude": "Press V! Icebound Fortitude!",
    "L2_iceboundfortitude": "Icebound Fortitude!",
    "L1_vampiricblood": "Press H! Vampiric Blood!",
    "L2_vampiricblood": "Vampiric Blood!",
    "L1_hornofwinter": "Click Horn of Winter!",
    "L2_hornofwinter": "Horn of Winter!",
    "L1_bloodpresence": "Click Blood Presence!",
    "L2_bloodpresence": "Blood Presence!",
    # Shared cues
    "tab": "Press Tab!",
    "eat": "Eat!",
    "drink": "Drink!",
    "closer": "Move closer!",
    "stance": "Battle Stance!",
    "newpower": "New power!",
    "dodged": "They dodged!",
    "missed": "You missed!",
    "praise1": "Good!",
    "praise2": "Nice!",
    "praise3": "Great job!",
    # Profession Coach Phase 1 — Skinning
    "skin_loot": "Loot the beast!",
    "skin_ready": "You can skin this beast!",
    "skin_knife": "You need a skinning knife!",
    "skin_skill": "Need more skinning skill!",
    "skin_train": "Visit a skinning trainer!",
}


def run(cmd, **kw):
    subprocess.run(cmd, check=True, **kw)


def make_one(piper, voice, name, text, tmp):
    wav = Path(tmp) / (name + ".wav")
    run([piper, "--model", str(voice), "--output_file", str(wav)],
        input=text.encode("utf-8"), stdout=subprocess.DEVNULL)
    mp3 = OUT_DIR / (name + ".mp3")
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(wav), "-codec:a", "libmp3lame",
         "-q:a", "4", str(mp3)])
    return mp3


def write_manifest(names):
    lines = ["-- Auto-generated manifest of coach audio files. Written by tools/make_coach_audio.py. Do not edit by hand.",
             "LoganReads_Coach_Audio = {"]
    for n in sorted(names):
        lines.append('\t["%s"] = true,' % n)
    lines.append("}")
    MANIFEST.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--voice", help="path to the Piper .onnx voice (same voice as the quest audio)")
    ap.add_argument("--piper", default=shutil.which("piper") or "piper")
    ap.add_argument("--list", action="store_true", help="print the lines and exit")
    args = ap.parse_args()

    if args.list or not args.voice:
        for name, text in LINES.items():
            print(f"{name:18} {text}")
        if not args.voice and not args.list:
            print("\nno --voice given: nothing generated", file=sys.stderr)
            return 2
        return 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    made = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, text in LINES.items():
            make_one(args.piper, args.voice, name, text, tmp)
            made.append(name)
            print("made", name)
    write_manifest(made)
    print("manifest written:", MANIFEST)
    return 0


if __name__ == "__main__":
    sys.exit(main())
