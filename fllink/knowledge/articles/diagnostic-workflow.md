---
title: A repeatable mix diagnostic workflow
order: 10
keywords: diagnosis workflow analyse analyze messen messung vergleich abhoeren abhören
---
Start with evidence, change one thing, and compare at equal loudness.

### Diagnose
Inspect routing and effects with `fl.scan()`. Confirm which bars define the deliverable. For bars 21 through 50, use `c = fl.listen((21, 51), preroll=1, offline=False)`. The end is exclusive. Compare two short windows, one where the balance works and one where it breaks down. Use `c.stats["tracks"]` for relative activity and the bar of the highest meter reading. Use `c.stats["true_peak_db"]` for the recorded signal.

### Act and listen
Capture `s = fl.snapshot("before-balance")`, change one fader, record the same bars and compare with `fl.ab(before, after)`. If the problem persists at equal loudness, restore with `fl.restore(s)` and inspect the returned `skipped` list. Before chain edits save the main project with `fl.save()` (or work in `<name>_fllink.flp` via `fl.use_fllink_project()`); never create other project copies. A snapshot cannot recreate missing plug-ins or recover overwritten notes.

### Pitfalls
Do not diagnose from a static meter alone, compare unmatched loudness, or treat track names as proof of what they contain. Audio delivered to an assistant may be mono or reduced-rate, so combine listening with FLLink's measurements.
