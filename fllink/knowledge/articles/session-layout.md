---
title: Session layout: colour, name and sort by instrument group
order: 80
keywords: colour color farbe farben färben faerben name names benennen sort sortieren order reihenfolge theme themes group gruppe layout ordnung style
---
Make the project readable at a glance before mixing, without changing the sound.

### Diagnose
Run `p = fl.style()`: it changes nothing and returns per mixer track the guessed group (Drums, Bass, Keys, Synth/Lead, Pads, Guitar, Vocals, FX, Returns/Bus), the new name with its two-letter tag, the colour and the new mixer order. Check `p["notes"]` for tracks without a group. The track name decides before channels and plug-ins; in names like "Hook | Lead" the part before "|" decides. Names can lie: a channel called "Lead" may be a vocal. When the scan or a short listen says otherwise, pass `groups={"Lead": "vocals"}`; `None` leaves a track alone.

### Act and check
Tell the user what will change, then `r = fl.style(apply=True)`. Sorting presses FL's Alt+arrow shortcut, so FL must be in front; if it is not, FLLink raises an error before changing anything. Use `sort=False` to only colour and tag, `rename=False` to keep names. Verify with `fl.scan()`. Undo with `fl.restore(r["snapshot"])` first, then `fl.unsort_mixer(r["moves"])`.

### Pitfalls
Snapshots taken before sorting no longer fit the mixer afterwards, because they address tracks by number. Playlist tracks keep their order: FL cannot move them by script. Do not restyle a project the user has coloured by hand unless asked. The theme follows Apple's Human Interface Guidelines: system colours, and never colour alone (the tag and the order carry the same information).
