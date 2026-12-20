---
title: Kick and bass: weight without masking
order: 20
keywords: kick bass low end sub masking maskierung matsch druck sidechain
---
Decide which part supplies the deepest weight, then make the pair readable in the actual arrangement.

### Diagnose
Check the saved notes with `fl.notes((start, end))` and confirm attacks by ear. Inspect `m = fl.multitrack((start, end), tracks=["Kick", "Bass"], preroll=1)` using names from the scan. A high share in `m.overlaps` identifies candidates. For example, two 808s near 38 Hz can share the 31.5 Hz octave. That label describes a band, not an exact EQ frequency.

### Act and listen
Snapshot first. Try lowering the sustained part by 1 dB. Compare a simultaneous hit with a kick that plays alone. If only simultaneous hits lose impact, inspect note tails and phase before EQ. For persistent masking, try a shallow cut on one part using Fruity Parametric EQ 2 via `t.parametric_eq`. For rhythmic ducking, the user must select the sidechain input in the plug-in. Verify the trigger with both tracks playing. A solo pass may remove the detector signal.

### Pitfalls
Do not automatically high-pass either part, carve both aggressively, or infer masking only because two tracks share an octave. Check `stereo_below_120hz`; phase- or delay-based widening of deep bass can disappear in mono.
