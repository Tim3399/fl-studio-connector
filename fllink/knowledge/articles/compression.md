---
title: Compression: control dynamics without losing motion
order: 50
keywords: compression compressor dynamics kompression kompressor dynamik pumping transienten
---
Identify whether peaks jump out, quiet details vanish or a drum loses punch.

### Diagnose
Check the bus and individual hits at the same timestamps. If the kick pulls the entire groove down, check which tracks feed the compressor. A solo pass changes the level driving a bus compressor.

To see how much an existing compressor or Maximus reduces, when and in which band, run `fl.dynamics(track, slot, bars)`. It records twice and returns the strongest moments with their bars.

### Act and listen
Snapshot first. Try a gentle ratio, then adjust the threshold until loud hits settle. If the attack disappears, lengthen attack time. If the next hit still sounds buried, shorten release. If bass notes distort, try a longer release. A sixteenth at 124 BPM lasts about 121 ms, a useful listening reference. Check accepted values in the `t.compressor` report. Match loudness before judging punch and decay.

If only one range jumps out (a booming low end, a harsh top), compress that range: `t.multiband(low={"threshold": -24, "ratio": 3}, crossovers=(200, 4000))` leaves the other bands uncompressed. For sharp S sounds use `fl.deess`.

### Pitfalls
Do not use peak reduction as a success metric, add make-up gain before level-matched evaluation, or assume compression fixes arrangement conflicts. FLLink cannot choose a sidechain source yet; ask the user to select it in the plug-in window.
