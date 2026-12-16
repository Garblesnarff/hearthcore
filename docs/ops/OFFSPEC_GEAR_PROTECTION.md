# Off-Spec / Alternate-Role Gear Protection (#300)

Config option (in `playerbots.conf`, default OFF):

```ini
# Protect up to 1 uncommon+ alternate-role item per slot in hybrid companions' bags from vendor/DE/guild-bank (0 = off, 1 = on).
AiPlayerbot.Companion.ProtectOffSpecGear = 0
```

- Default `0` (off): zero change to sell, disenchant, vendor, or guild bank classification.
- When `1`: precomputed once per inventory scan in `BuildInventoryEvalContext` (`CompanionEvalContextLogic.h`) for hybrid classes (`Warrior`, `Paladin`, `Death Knight`, `Shaman`, `Druid`), capped at 1 highest-iLvl verified candidate per `InventoryType`, never below the currently equipped `ItemLevel` for that slot. Active Warrior/Paladin/DK tanks protect only 2H weapons for melee off-spec.
