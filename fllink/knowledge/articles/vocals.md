---
title: Vocals: intelligibility and stable placement
order: 30
keywords: vocal vocals voice stimme gesang verständlichkeit verstaendlichkeit harshness zischlaute sibilance sibilants de-esser deesser deess
---
Fix vocal audibility in context before reaching for a large effect chain.

### Diagnose
Record a quiet phrase and a crowded hook with the same lead. Compare `fl.listen((start, end))` with `fl.listen((start, end), solo="Vocals")` using the actual track name. If consonants return in solo, lower the competing instrument briefly. If only word endings disappear in both takes, check the volume envelope, gate and reverb tail.

`fl.vocal_check("Lead", bars=(41, 49), double="Double")` does the measuring part in one call and changes nothing.

### Order
Usual order: Pitcher, EQ, gentle saturation, compression, then reverb and delay. `chain` in the answer shows the order FL really runs. Scripts cannot move effects: tell the user what differs. Even out phrases, breaths and word endings with clip gain or volume automation before the compressor; that can be undone, and the compressor then has less to do.

### Act and listen
Snapshot first. Try a small fader move. For persistent masking, use a shallow cut with `t.parametric_eq` on the competing source, then compare in context. For inconsistent peaks try `t.compressor` and inspect the returned settings. Use a dedicated return with dry 0 and wet 100 for ambience. Compare lyrics, breaths and sibilance on the same phrase at matched loudness.

### Lead and double
`fl.compare_voices("Lead", "Double", bars=(41, 49), key="F# minor")` first. Hear the places in `listen`, then correct only what `plan` names. A third is not a mistake, a late ending is a timing question, and `marked` is for the ear. Correct with `fl.newtone("Double", plan=r["plan"]["double"], bars=(41, 49))`, then run the comparison again with `before=r`. Do not turn NewTone's global Center to 100 % for a few notes: it flattens slides and vibrato everywhere.

### Pitch
Measure before correcting: `fl.tuning("Lead Vox", key="A minor")` lists each sung note with its cents. Up to about 15 cents, vibrato and slides into notes are normal singing. If whole phrases are off, `fl.newtone` corrects the audio clip and measures the result. `fl.pitcher_check` shows what an active Pitcher really moves; an enabled key alone proves nothing. Lead and double need the same allowed notes, unless they sing different parts.

### Sibilance
Measure first: `fl.sibilance("Lead Vox", bars=(17, 25))` lists each sharp S with its bar and its level against the voice (`vs_voice_db`). If a few stick out, `fl.deess("Lead Vox", bars=(17, 25), reduce=5)` compresses only their range and measures the result. Start with 3 to 6 dB and listen: too much sounds like a lisp. Do it after the vocal's compressor and brightening EQ, which raise sibilants. If only one or two words are sharp, lower those instead.

### Pitfalls
Do not boost presence blindly, compress until breaths dominate, or use send effects with dry signal enabled. A soloed vocal can sound thin while fitting perfectly in the mix.
