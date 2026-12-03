# Acer handoff, minimal (for the local agent)

BLUF: copy 3 files, run 1 command, send back 1 archive. Nothing is changed on the Acer.

1. Copy `acer-recover.sh`, `acer_redact.py`, `acer_inventory.py` (from `ops/native-build/`) into one folder on the Acer.
2. Run (paste as is; set the two pins only if you know the upstream commits):

```bash
bash ~/acer-recover.sh --out ~/hearthcore-recovery-$(date +%Y%m%d)
```

3. Read the last line.
   - `done ->` : complete. Archive with the `tar czf` line it prints.
   - exit 4 `INCOMPLETE` : open `MANIFEST.json`, read `problems`, fix (usually a missing pin: add `--core-pin <40-hex> --module-pin <40-hex>`), run again with a NEW `--out`.
   - exit 3 : a secret was found in the output. Do not share. Report the file:line list in `SECRET-SCAN-FAILED.txt`.
4. Return the `.tgz` only after a `done ->` line. Check `host/binary-link.txt`: `binary_matches_checkout=no` means the source is not what runs.

Never run it with sudo (it refuses). It does not start, stop or write to the server.
