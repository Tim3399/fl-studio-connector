---
title: Final verification and delivery
order: 70
keywords: verification delivery export render prüfen pruefen kontrolle final stems
---
A mix is finished only after the complete signal path and deliverable have been checked.

### Verify
Measure the requested range including the intended tail. Use a fresh path. For example, export bars 21 through 50 with `result = fl.export("mix-v2.wav", bars=(21, 51), preroll=1)`. Check the actual file with `measure(result["files"]["Master"]["file"])`. The numbers in the export report are measured on the written file. Lossy encoding can change peaks, so check each format. If the report has `gain_db`, the mix went above 0 dBFS and the file was turned down: lower the master instead of delivering that file.

For stems, use a bounded range. Inspect `_skipped` and `_silent` in the returned files. Solo passes include bus processing with different inputs, so summing the stems may not reproduce the mix.

### Listening test
Compare the final version with the approved pre-master or earlier mix at equal loudness. Check mono compatibility where possible, quiet playback for hierarchy, and normal playback for impact. Confirm starts, ends, reverb tails and silence are intentional.

### Pitfalls
Do not report skipped one-pass stems as measured, ignore `m.skipped`, or assume a successful command means the artistic result is correct. List the changes and any remaining uncertainty clearly.
