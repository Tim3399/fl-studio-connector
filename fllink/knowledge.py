"""Small, dependency-free mixing and mastering knowledge base for FLLink."""

from __future__ import annotations

import re


TOPICS: dict[str, tuple[str, str]] = {
    "diagnostic-workflow": (
        "A repeatable mix diagnostic workflow",
        """Start with evidence, change one thing, and compare at equal loudness.

### Diagnose
Inspect routing and effects with `fl.scan()`. Confirm which bars define the deliverable. For bars 21 through 50, use `c = fl.listen((21, 51), preroll=1)`. The end is exclusive. Compare two short windows, one where the balance works and one where it breaks down. Use `c.stats["tracks"]` for relative activity and the bar of the highest meter reading. Use `c.stats["true_peak_db"]` for the recorded signal.

### Act and listen
Capture `s = fl.snapshot("before-balance")`, change one fader, record the same bars and compare with `fl.ab(before, after)`. If the problem persists at equal loudness, restore with `fl.restore(s)` and inspect the returned `skipped` list. Before chain edits save the main project with `fl.save()` (or work in `<name>_fllink.flp` via `fl.use_fllink_project()`); never create other project copies. A snapshot cannot recreate missing plug-ins or recover overwritten notes.

### Pitfalls
Do not diagnose from a static meter alone, compare unmatched loudness, or treat track names as proof of what they contain. Audio delivered to an assistant may be mono or reduced-rate, so combine listening with FLLink's measurements.""",
    ),
    "kick-bass": (
        "Kick and bass: weight without masking",
        """Decide which part supplies the deepest weight, then make the pair readable in the actual arrangement.

### Diagnose
Check the saved notes with `fl.notes((start, end))` and confirm attacks by ear. Inspect `m = fl.multitrack((start, end), tracks=["Kick", "Bass"], preroll=1)` using names from the scan. A high share in `m.overlaps` identifies candidates. For example, two 808s near 38 Hz can share the 31.5 Hz octave. That label describes a band, not an exact EQ frequency.

### Act and listen
Snapshot first. Try lowering the sustained part by 1 dB. Compare a simultaneous hit with a kick that plays alone. If only simultaneous hits lose impact, inspect note tails and phase before EQ. For persistent masking, try a shallow cut on one part using Fruity Parametric EQ 2 via `t.parametric_eq`. For rhythmic ducking, the user must select the sidechain input in the plug-in. Verify the trigger with both tracks playing. A solo pass may remove the detector signal.

### Pitfalls
Do not automatically high-pass either part, carve both aggressively, or infer masking only because two tracks share an octave. Check `stereo_below_120hz`; phase- or delay-based widening of deep bass can disappear in mono.""",
    ),
    "vocals": (
        "Vocals: intelligibility and stable placement",
        """Fix vocal audibility in context before reaching for a large effect chain.

### Diagnose
Record a quiet phrase and a crowded hook with the same lead. Compare `fl.listen((start, end))` with `fl.listen((start, end), solo="Vocals")` using the actual track name. If consonants return in solo, lower the competing instrument briefly. If only word endings disappear in both takes, check the volume envelope, gate and reverb tail.

### Act and listen
Snapshot first. Try a small fader move. For persistent masking, use a shallow cut with `t.parametric_eq` on the competing source, then compare in context. For inconsistent peaks try `t.compressor` and inspect the returned settings. Use a dedicated return with dry 0 and wet 100 for ambience. Compare lyrics, breaths and sibilance on the same phrase at matched loudness.

### Pitfalls
Do not boost presence blindly, compress until breaths dominate, or use send effects with dry signal enabled. A soloed vocal can sound thin while fitting perfectly in the mix.""",
    ),
    "space-and-mono": (
        "Depth, stereo space and mono compatibility",
        """Create contrast in depth and width while keeping the center and low end dependable.

### Diagnose
Inspect `c.stats["stereo"]` and `c.stats["stereo_below_120hz"]`. Listen for a missing bass note or a hollow lead when summed to mono. A single whole-song correlation value can hide a short cancellation.

### Act and listen
Snapshot first. For two overlapping percussion parts, try modest opposite pans and check the groove in mono. Compare a shorter, darker reverb return against a longer one at equal perceived level. Keep the return wet only. Check the center, bass and word endings after each change. Judge panning on the master because one-pass stems omit mixer pan and bus processing.

### Pitfalls
Delay- or phase-based widening can sound impressive in stereo and cancel in mono. Do not widen every source, judge reverb only in solo, or stack new effects without checking slot order: FLLink loads plug-ins into the next free slot and cannot reorder them.""",
    ),
    "compression": (
        "Compression: control dynamics without losing motion",
        """Identify whether peaks jump out, quiet details vanish or a drum loses punch.

### Diagnose
Check the bus and individual hits at the same timestamps. If the kick pulls the entire groove down, check which tracks feed the compressor. A solo pass changes the level driving a bus compressor.

### Act and listen
Snapshot first. Try a gentle ratio, then adjust the threshold until loud hits settle. If the attack disappears, lengthen attack time. If the next hit still sounds buried, shorten release. If bass notes distort, try a longer release. A sixteenth at 124 BPM lasts about 121 ms, a useful listening reference. Check accepted values in the `t.compressor` report. Match loudness before judging punch and decay.

### Pitfalls
Do not use peak reduction as a success metric, add make-up gain before level-matched evaluation, or assume compression fixes arrangement conflicts. FLLink cannot choose a sidechain source yet; ask the user to select it in the plug-in window.""",
    ),
    "loudness-and-mastering": (
        "Loudness and mastering without guesswork",
        """Master only after the mix translates, and work toward the listener's stated delivery target.

### Diagnose
Confirm destination, exact range, integrated target and peak ceiling. Compare the loudest hook with the quietest phrase. Check the input to the limiter if cymbals turn grainy or the vocal ducks with each bass hit.

### Act and listen
Save a project version and inspect the last slots. Keep the master Tap last. If a target is -14 LUFS and the measured mix is -11.8 LUFS, try 2.2 dB less gain upstream of limiting and measure again. Nonlinear processing may change the result. Use `t.emphasis` with true peak enabled when available. Read the actual settings back. Check punch, sibilance and bass recovery at matched loudness.

### Pitfalls
Do not master before fixing the mix, maximize to an unstated target, or confuse sample-peak ceiling with measured true peak. Short excerpts can miss loudness variation and inter-section failures and final verification must cover the full song.""",
    ),
    "final-verification": (
        "Final verification and delivery",
        """A mix is finished only after the complete signal path and deliverable have been checked.

### Verify
Measure the requested range including the intended tail. Use a fresh path. For example, export bars 21 through 50 with `result = fl.export("mix-v2.wav", bars=(21, 51), preroll=1)`. Check the actual file with `measure(result["files"]["Master"]["file"])`. The export report can reflect the source clip. PCM conversion can clip peaks and lossy encoding can change them. Recheck each format independently.

For stems, use a bounded range. Inspect `_skipped` and `_silent` in the returned files. Solo passes include bus processing with different inputs, so summing the stems may not reproduce the mix.

### Listening test
Compare the final version with the approved pre-master or earlier mix at equal loudness. Check mono compatibility where possible, quiet playback for hierarchy, and normal playback for impact. Confirm starts, ends, reverb tails and silence are intentional.

### Pitfalls
Do not report skipped one-pass stems as measured, ignore `m.skipped`, or assume a successful command means the artistic result is correct. List the changes and any remaining uncertainty clearly.""",
    ),
    "session-layout": (
        "Session layout: colour, name and sort by instrument group",
        """Make the project readable at a glance before mixing, without changing the sound.

### Diagnose
Run `p = fl.style()`: it changes nothing and returns per mixer track the guessed group (Drums, Bass, Keys, Synth/Lead, Pads, Guitar, Vocals, FX, Returns/Bus), the new name with its two-letter tag, the colour and the new mixer order. Check `p["notes"]` for tracks without a group. The track name decides before channels and plug-ins; in names like "Hook | Lead" the part before "|" decides. Names can lie: a channel called "Lead" may be a vocal. When the scan or a short listen says otherwise, pass `groups={"Lead": "vocals"}`; `None` leaves a track alone.

### Act and check
Tell the user what will change, then `r = fl.style(apply=True)`. Sorting presses FL's Alt+arrow shortcut, so FL must be in front; if it is not, FLLink raises an error before changing anything. Use `sort=False` to only colour and tag, `rename=False` to keep names. Verify with `fl.scan()`. Undo with `fl.restore(r["snapshot"])` first, then `fl.unsort_mixer(r["moves"])`.

### Pitfalls
Snapshots taken before sorting no longer fit the mixer afterwards, because they address tracks by number. Playlist tracks keep their order: FL cannot move them by script. Do not restyle a project the user has coloured by hand unless asked. The theme follows Apple's Human Interface Guidelines: system colours, and never colour alone (the tag and the order carry the same information).""",
    ),
}


_ALIASES: dict[str, str] = {
    "diagnostic-workflow": "diagnosis workflow analyse analyze messen messung vergleich abhoeren abhören",
    "kick-bass": "kick bass low end sub masking maskierung matsch druck sidechain",
    "vocals": "vocal vocals voice stimme gesang verständlichkeit verstaendlichkeit harshness zischlaute",
    "space-and-mono": "space depth width stereo mono raum räumlichkeit breite phase reverb hall delay",
    "compression": "compression compressor dynamics kompression kompressor dynamik pumping transienten",
    "loudness-and-mastering": "loudness mastering lautheit master limiter true peak lufs ceiling zielpegel",
    "session-layout": "colour color farbe farben färben faerben name names benennen sort sortieren order reihenfolge "
                      "theme themes group gruppe layout ordnung style",
    "final-verification": "verification delivery export render prüfen pruefen kontrolle final stems",
}


def _plain(text: str) -> str:
    text = text.casefold().translate(str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _summary(body: str) -> str:
    return body.split("\n", 1)[0].strip()


def search(query: str) -> str:
    """Return a Markdown index or ranked matches with stable FLLink resource URIs."""
    words = set(_plain(query).split()) - {"und", "der", "die", "das", "and", "the", "of", "a", "in"}
    ranked: list[tuple[int, str]] = []
    for slug, (title, body) in TOPICS.items():
        title_text = _plain(title)
        slug_text = _plain(slug)
        aliases = _plain(_ALIASES.get(slug, ""))
        body_text = _plain(body)
        score = 0
        for word in words:
            if word in title_text.split():
                score += 8
            elif word in slug_text.split():
                score += 7
            elif word in aliases.split():
                score += 6
            elif len(word) >= 4 and (word in title_text or word in aliases):
                score += 3
            elif word in body_text.split():
                score += 1
        if score:
            ranked.append((score, slug))

    if not words:
        ranked = [(0, slug) for slug in TOPICS]
        heading = "# FLLink mixing and mastering knowledge"
    elif ranked:
        ranked.sort(key=lambda item: (-item[0], list(TOPICS).index(item[1])))
        heading = f"# FLLink knowledge matches for {query.strip()}"
    else:
        return f"No bundled FLLink knowledge matched {query.strip()!r}."

    rows = [heading, ""]
    for _, slug in ranked:
        title, body = TOPICS[slug]
        rows.append(f"- [{title}](fllink://knowledge/{slug}) — {_summary(body)}")
    return "\n".join(rows)


def ask(query: str = "") -> str:
    """The article for a slug or fllink://knowledge/<slug>, else the ranked matches; "" lists every topic.
    In scripts: print(knowledge("kick und bass")). Works without FL."""
    slug = query.strip().lower().removeprefix("fllink://knowledge/")
    if slug in TOPICS:
        title, body = TOPICS[slug]
        return f"# {title}\n\n{body}"
    return search(query)
