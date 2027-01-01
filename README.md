# FLLink

[![CI](https://github.com/Tim3399/fl-studio-connector/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Tim3399/fl-studio-connector/actions/workflows/ci.yml)
[![CodeQL](https://github.com/Tim3399/fl-studio-connector/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/Tim3399/fl-studio-connector/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/Tim3399/fl-studio-connector/badge)](https://scorecard.dev/viewer/?uri=github.com/Tim3399/fl-studio-connector)

FLLink is the interface between a language model and the FL Studio project you have open. The model writes Python,
FLLink runs it against FL, records the result inside FL and returns measurements and the WAV file. It runs on macOS and
Windows. **FLLink needs no API key and no account:** the model runs in whatever app you already use.

**Recommended: let the model write code.** Any app that can run a shell command (the ChatGPT desktop app with Astra,
Codex, Claude Code, Cursor, any coding agent) sends one script to `fllink exec`, and that script does as many steps as
it needs: scan, change ten tracks, record, compare, undo. One call, one result, plain text the model can read, nothing
to register. `fllink docs` gives the model the whole API. See [Connect your AI app](#connect-your-ai-app).

**Optional: MCP**, for clients that cannot run commands, such as Claude Desktop: `fllink mcp`. It is a thin wrapper
around the same runner (`run_python`), so nothing is lost, but it adds a server process and a client
configuration. Prefer `fllink exec` wherever the app allows it.

**In your own Python:** `from fllink import FL`.

**The tool settles it, not the model.** FLLink checks every precondition of a call itself and fixes what it can
(MIDI port, connector, browser view, piano-roll window, pattern). What only the user can do (start the piano-roll
script once, press Ctrl+R, save a file) FLLink asks for itself, in English, on a blue card in FLLink Tap's window, and
waits until the check passes. The API never hands the model a sentence to pass on to the user, so a model that sees
FLLink for the first time can rely on every call either doing its job or stopping with a complete error. Checking
never changes the project: a check only reads.

**Status:** version 0.7, in development. Everything new since 0.6 has only run against the simulated FL, not in a real
one: work on a copy of your project. The test suite runs against a simulated FL. Connection, recording, mixer, effects,
snapshots, patterns and multitrack recording were tested live on macOS (FL 26.1.7) in 0.5. The 0.6 features were
tested live on Windows only (FL 26.1.6): the self-created MIDI port, the task queue in FLLink Tap, `move_notes` and
`ensure_channel` with FLEX. Not tested live yet: everything new in 0.6 on macOS, the read-only piano-roll channel
check, the browser search, the Done card and the connector start from FLLink Tap. Try it on a copy of your project
first.

## Setup

Ready-made packages for macOS (universal) and Windows (64-bit) are on the
[Releases](https://github.com/Tim3399/fl-studio-connector/releases) page; [docs/INSTALL.md](docs/INSTALL.md) installs
one in four commands. The steps below install from a checkout of this repository.

Requirements: Python 3.11 or newer, FL Studio 2025 or newer (2026 recommended).

1. The MIDI port `FLLink` only wakes the script inside FL and needs no system permissions. FLLink creates it itself
   when `fllink connect` or the MCP server starts, and keeps it while they run; an existing port of that name is used.
   - Windows: install loopMIDI once, for its driver (teVirtualMIDI); the loopMIDI app need not run.
   - Mac: nothing to install; FLLink creates a virtual CoreMIDI port. An IAC port named `FLLink` works as well.
2. In this folder: `pip install -e ".[plugin]"` (the extra brings CMake and Ninja to build the plug-in; a C++ compiler
   is needed too: Xcode command line tools on the Mac, Visual Studio Build Tools on Windows).
3. `fllink install` puts the controller script and the piano-roll script into FL's settings folder. If the program may
   not write there (macOS protects "Documents"), they go to `~/FLLink/install` to copy by hand.
4. `fllink install-plugin` installs the recording plug-in **FLLink Tap** (VST3) into the VST3 folder (on macOS the
   user's folder, without admin rights). `--rebuild` builds it from `plugin/` (CMake, a C++ compiler; fetches the VST 3 SDK 3.8.1, MIT).
   - Windows: FL 2026 scans VST3 plug-ins only in `C:\Program Files\Common Files\VST3`; folders added under Plugin
     search paths are scanned as VST2 only. The plug-in therefore goes there, and Windows asks once for admin rights.
5. Restart FL.
   - Start `fllink connect` once, so the port exists, then in Options > MIDI settings: select the input `FLLink`,
     controller type `FLLink`, Enable. FL remembers this by the port's name. Later FLLink Tap starts the connector
     by itself (see [Recording](#recording)).
   - Options > Manage plugins > Find plugins.
6. **FLLink Tap belongs on the master only, in its LAST slot (slot 10 in FL 26.1).** The plug-in passes audio through
   unchanged and only records while FLLink arms it. `fllink check` (`fl.ensure_tap()` in code, MCP tool `check_start`)
   checks this before every recording. If the tap is anywhere else, FLLink does not record: a tap before an effect
   would silently miss that effect. `fl.ensure_tap()` then asks the user on FLLink Tap's card (and in FL's hint bar,
   for when no tap is loaded yet) and waits until the tap sits in the last slot; `fllink check` only reports.
   - Controller scripts in FL 26.1.7 can only load into the **first free slot**, so FLLink loads the tap itself only
     when that is the last slot. Otherwise load FLLink Tap into slot 10 of the master by hand once (click the slot,
     pick FLLink Tap); it stays there with the project. FLLink never moves your plug-ins: their settings would be lost.
   - FL 2026's own assistant uses a module `ilmcp` that loads an effect into a given slot. If a future FL makes it
     available to controller scripts, the check uses it automatically when slot 10 is free.
7. `fllink doctor` checks plug-ins, the connection, the mixer and recording.

### Recording

FL's script API has no audio. FLLink therefore records **inside FL** with its own plug-in FLLink Tap: the script arms
it through its parameters, the plug-in writes to `~/FLLink/tap`, and FLLink cuts the take sample-exactly at the song
position. No system permission, no loopback and no virtual audio driver are needed, and other programs never end up in
the recording.

The plug-in's window shows that everything works: a status light (red "Recording" while recording, green "Connected to
FLLink" when FLLink talked to FL within the last 30 s, grey "Ready" otherwise), L/R meters with peak hold, and the
latest recording with its range, length, LUFS, true peak and file. FLLink writes `~/FLLink/tap/status.json` for it.
The header shows the version and the commit the plug-in was built from, so you can see which build FL loaded.

It is also where FLLink talks to the user:

- **Tasks:** the running task and the queue. Tasks that come less than 10 s apart form one batch with one progress
  bar ("Task 3 of 12 · about 0:40 left") instead of a new countdown per task.
- **Hands off:** while FLLink presses keys in FL (sorting, browser, piano-roll shortcut) a card asks the user not to
  touch mouse and keyboard, with the time left.
- **Asks (blue):** when a step needs the user, the card says what to do in FL, in English, and FLLink waits until its
  check passes (up to 5 minutes by default, 15 for an offline export).
- **Done:** when a batch has finished, a green card (orange if a task failed) with the number of tasks and the time
  comes to the front together with FL. A click closes it.
- **Errors:** shown in full, in English.
- **Connector:** the bottom row shows whether the connector runs. If it stops, FLLink Tap starts it again by itself
  (setting `start_connector`, on by default), without a window: it runs `~/FLLink/connect-hidden.sh` (macOS) or
  `%USERPROFILE%\FLLink\connect-hidden.cmd` (Windows, window hidden), which `fllink install` and `fllink connect`
  write; the output goes to `~/FLLink/connector.log`. The button "Start connector" does the same by hand. Such a
  connector (`fllink connect --with-tap`) ends by itself when no FLLink Tap has run for 20 s: FL closed, the tap
  removed or FL crashed (every tap renews `~/FLLink/tap/alive/<id>.txt` every 2 s and deletes it when FL unloads
  it). `fllink connect` typed in a terminal keeps running until Ctrl+C, as before. A script sent while the connector
  starts waits up to 30 s for it.

![FLLink Tap](docs/fllink-tap.jpg)

## Connect your AI app

**The recommended way is code.** Start FL Studio, then start the connector in a terminal and leave it open:

```
fllink connect
```

The model sends whole scripts to it with one shell command and knows the API from `fllink docs`. The connector keeps
one session, so variables survive between scripts. One script does many steps:

```
fllink exec -m "Vocals forward, check the chorus" <<'PY'
fl.snapshot("before")
v = fl.track("Vocals"); v.volume(change=1.5); v.compressor(threshold=-20, ratio=3)
c = fl.listen((33, 41), hear=False)
c.stats["lufs"], c.stats["tracks"]["Vocals"]
PY
```

**ChatGPT desktop app (Astra) and Codex.** In local mode the app runs shell commands on your computer
([developer commands](https://learn.chatgpt.com/docs/developer-commands)), inside a sandbox
([sandboxing](https://developers.openai.com/codex/concepts/sandboxing)) that cannot reach MIDI and may write only the
project folder and the temp folder. That is why the connector exists: inside the sandbox the model drops its script
into a mailbox in the user's temp folder and the connector, running outside, answers. Nothing to configure. The
connector also writes two small launchers there, so the sandbox does not even need Python (Codex on Windows cannot
start a user-installed Python):

```
sh "$TMPDIR/fllink/exec.sh" script.py          macOS
& "$env:TEMP\fllink\exec.cmd" script.py        Windows (PowerShell)
```

Give the app a project folder and put the guide there: `fllink docs --write <folder>` writes `AGENTS.md`, which Codex
and the ChatGPT app read by themselves, and a mailbox `<folder>/.fllink` that the connector serves from its next start.
The model then uses `sh .fllink/exec.sh script.py` or `& .\.fllink\exec.cmd script.py`, relative to its folder. This is
the reliable way: a sandbox may always write its own folder, while the ChatGPT app's sandbox on Windows gives every
command its own temp folder.

**Claude Code, Cursor and other coding agents** run commands directly: point them at `fllink docs` (or put the
`AGENTS.md` into the folder they work in) and let them use `fllink exec`. No MCP needed.

**Only if your app cannot run commands, use MCP** (see [MCP](#mcp-optional)). Claude Desktop runs local MCP servers
([guide](https://support.claude.com/en/articles/10949351-getting-started-with-local-mcp-servers)): add `fllink` with the
command `<path to the venv>/bin/fllink` and the argument `mcp` to `claude_desktop_config.json`.

The model gets measurements as text. Whether it can also listen to the WAV files depends on the app; with MCP,
`FLLINK_MCP_AUDIO=1` attaches the audio to the answer for clients that accept it.

## Usage

```
fllink scan                          show the mixer
fllink check                         start check: FLLink Tap must sit in the master's last slot
fllink plugins limiter               search installed effects
fllink listen 17-25 --solo Vocals    record a range and measure it
fllink listen                        the whole song
fllink reference ref.wav 49-57       compare the master with a finished song
fllink multitrack 17-25              master and every track alone, with overlaps
fllink notes 17-25 --file song.flp   notes of a range, from the file, without FL
fllink learn                         load every effect once and check it (empty project only!); --yes without a terminal
fllink connect                       start after FL and leave open: runs the scripts models send
fllink exec script.py                a whole script, `fl` is ready; prints output, recordings and measurements
fllink exec --project Song.flp x.py  only if this project is open in FL (or a line "# project: Song.flp" in the script)
fllink exec -m "purpose" <<'PY'      the same from stdin, the way a model sends it
fllink export --bars 17-25           an MP3 for a model in ~/FLLink/exports (or name a file)
fllink log                           what FLLink changed in the open project
fllink restore start                 back to the snapshot "start"
fllink docs                          the guide for models (--write DIR puts it into DIR/AGENTS.md)
```

```python
v = fl.track("Vocals")
comp = v.add("Fruity Limiter")          # next free slot
comp.set("Gain", "3 dB")                # finds the setting that shows "3 dB"
comp.set("Gain", 0.58)                  # raw value 0..1
before = fl.listen(bars=(17, 25))       # bar 17 up to the start of bar 25
v.volume(change=-1.5)
v.stereo(-0.3); v.polarity(True)        # stereo separation (-1 mono .. 1 wide) and polarity, read back
bus = fl.ensure_mixer_track("Drum Bus") # existing, else the next free insert, named (empty tracks are found by name)
fl.track("Kick").route_to(bus.index)    # through the bus instead of straight to the master; send() keeps the master route
fl.ab(before, fl.listen(bars=(17, 25))) # both at equal loudness, plus the measured difference
```

## Effects

Every argument is optional. A call sets up the last plug-in of that kind on the track, or loads one. `new=True` loads
another, `mix=0..1` is the slot's mix, `preset="Name"` loads a preset (`fl.presets("Distructor")`).

Plug-in classes: every plug-in is an `Effect` (slot, mix, bypass, `params`, `get`, `set` by name). Plug-ins FLLink
knows well have their own class in [`fllink/fx/`](fllink/fx) with commands in real units, found through a registry by
FL's plug-in name: `ParametricEQ2.band(3, freq=250, gain=-2, q=1.2)`, `Limiter.ceiling(-1)`,
`Compressor.threshold(-18).ratio(4)`. A new one is a module there with a subclass decorated `@register`.

**Gross Beat** (time and volume effects): `t.gross_beat(time_slot=5, volume_slot=3, time_mix=100, release=20)` picks two
of its 36 + 36 slots and sets its knobs; `preset="..."` loads one of `fl.presets("Gross Beat")`, which decides what the
slots do. In FL 26.1 a slot shows its NAME ("Basic 9", "Empty"): pass the name (`volume_slot="Basic 9"`) or a position
1..36, and the answer names what FL shows; `fx.slot_names("time")` lists all 36. Where the display proves nothing, the
old slot comes back and FLLink Tap asks the user to click the slot. Parameter names read from FL 26.1 on Windows.
Scripts cannot draw the envelopes.

For EQ, FLLink uses **Fruity Parametric EQ 2** as an insert effect (`t.parametric_eq`), not the mixer track's built-in
3-band EQ. `t.eq()` still sets the built-in EQ, but the guide tells models to use it only when the user asks for it.

```python
t.parametric_eq([{"type": "high pass", "freq": 80, "order": 4}, {"freq": 300, "gain": -3, "q": 1.4}])
t.compressor(threshold=-18, ratio=4, attack=10, release=120, gain=2)
t.reverb(decay=1.4, predelay=20, wet=100, dry=0)
t.delay(note="1/8", feedback=35, wet=20)      # or time=120 for milliseconds
t.chorus(delay=12, depth=40, stereo=90)
t.stereo_enhancer(width=30)                   # -100 mono to 100 wide
t.stereo_shaper(cross=-25)                    # negative wider, positive narrower
t.emphasis(input=4, mode="Versatile", ceiling=-1, true_peak=True)
t.emphasizer(amount=30, input=3)
t.waveshaper(pre=60, wet=30)
t.distructor(preset="...")
t.overdrive(drive=20, output=80)
t.pitcher(key="A minor", speed=40, gender=0)   # pitch correction, see below
t.limiter(ceiling=-1); t.soft_clipper(threshold=-3)
t.soundgoodizer(mode="B", amount=40)          # mode A to D, amount 0..100; see Limits
fl.sidechain("Kick", "Bass", bars=(17, 21))   # silent route + limiter compressor; Tap asks for the SC input; measured
```

**Pitch correction** uses FL's Pitcher. `key` takes "A minor", "F# dorian", "Eb major pentatonic" and the other scales
of `p.fit_scale`; `fx.notes(["A", "C", "E"])` allows only these notes, `fx.allowed()` reads them back. FL 26.1's Pitcher
has no key, scale, A3, minimum frequency or formant parameter (read on Windows): FLLink enables the scale's notes with
"Key C Bypass" .. "Key B Bypass" and checks all 12 afterwards. Other controls: `speed` (Correction Speed 0..100),
`fine_tune`, `gender` (-100..100), `stereo`. If Pitcher sits behind other effects, the answer says so. Pitcher needs a
single voice, not chords or a full mix. MIDI and harmony mode are not covered.

Pitch of a recorded voice:

```python
r = fl.tuning("Lead Vox", key="A minor")      # every sung note with its cents, nothing in FL changes
print(r["off_cents"], r["worst"], r["keys"])
fl.newtone("Lead Vox", key="A minor")         # correct it in NewTone, check it by measurement
```

`fl.tuning` measures a single voice (an audio clip channel, a recording from `fl.listen` or a file); chords and full
mixes have no single pitch. `fl.newtone` measures the clip, loads NewTone on its mixer track and lets FLLink Tap show
the clicks that only work in NewTone's own window: load the file, move the notes in the plan, Send to playlist. It asks
for the global Center knob only when every note is held steadily; glides and vibrato are listed as marks, not as moves.
A note the user leaves as sung is listed under `skipped`. `preview=True` returns the plan without opening NewTone,
`bars=(41, 49)` limits it to one part and `plan=` takes the moves of `fl.compare_voices`. FLLink then finds the new
audio clip and measures it against the targets. The original is muted only if the new clip covers every place it plays;
for a part, FLLink Tap asks the user to remove only the clips that were replaced. After an abort or a miss the original
plays on.
Neither command saves the project. With unsaved changes FLLink reads the last save and says so (`stale`, `note`). If the
channel cannot be told apart from another one, it stops and asks for a file or a solo take. Not yet tested in a real FL.

### Lead, double and the vocal chain

```python
r = fl.compare_voices("Lead Vox", "Double", bars=(41, 49), key="F# minor")   # reads only
r["listen"]                                   # up to 3 places to hear: bar, file time, cents, WAV (lead, double, both)
fl.newtone("Double", plan=r["plan"]["double"], bars=(41, 49))                # the user makes the moves, FLLink measures
fl.compare_voices("Lead Vox", "Double", bars=(41, 49), key="F# minor", before=r)   # same places again, A/B files
fl.pitcher_check("Lead Vox", bars=(41, 49))   # what Pitcher really changes: sung and corrected pitch per note
fl.vocal_check("Lead Vox", bars=(41, 49), double="Double", key="F# minor")   # the whole chain, "next" says what first
fl.space("Vocal Verb")                        # direct, wet, slot mix, sends, predelay, decay, sync, each on its own
fl.compare_effect("Master", 3, bars=(49, 57)) # one effect on and off at equal loudness (Emphasis, a clipper, ...)
```

`fl.compare_voices` records both tracks solo and the mix, pairs the held notes and corrects for the delay between them
before it compares pitch. Only a clear, steady note 25 to 150 cents off its partner is a candidate. Thirds and other
intervals count as harmony, late endings go to `timing`, everything doubtful to `marked`. `intent="harmony"` or
`[(41, 43, "unison"), (43, 45, "free")]` sets what is wanted per bar. The time in the audio file is only given when the
file's loudness curve matches the recording at the clip's place; with a stretched or replaced clip it is `None`. These
limits are FLLink's own choice, tested with synthetic voices, not with real singing or a real FL.

`fl.vocal_check` lists uneven phrases, dropping word endings, loud breaths, sharp S sounds, what Pitcher does and how much
each compressor takes away per band and in total. It names effects that run in another order than pitch, EQ, saturation,
compression, space; scripts cannot move them. It changes nothing.

Before every block of writes FLLink checks that the effect still sits in its slot. If the user moved it, or swapped two
instances of one plug-in, nothing is written and the message names the new order.

Recordings of a bar range follow tempo changes: FLLink reads the tempo FL plays at the start, middle and end of the
range (and the song start); if one differs, it adds up the range bar by bar.

`fl.master_to(lufs=-14, true_peak=-1, bars=(49, 57))` brings the master to a loudness target: it records the bars,
measures integrated LUFS and true peak, sets the gain and ceiling of the master's Fruity Limiter and records again,
up to four passes in real time. If the target is not reached, the limiter is set back to what it was.

Whatever FL does not accept is listed in the answer under `NOT SET`. Plug-ins that show no values are reported as
`knob position`: 50 is the middle of the knob, not a unit.

Where the parameter names come from: for EQ 2, Compressor, Limiter, Reeverb 2, Delay 3, Soft Clipper and the width of
Stereo Enhancer, FLStudioMCP lists names from a running FL 26.1. Single controls in them and all other plug-ins follow
the FL manual and are unverified. `fllink learn` shows what matches on your system and writes `~/FLLink/effects.json`.

### Maximus

```python
fx = t.maximus(low={"pre": 3, "attack": 5, "release": 120}, high={"post": -1, "compression": False},
               crossovers=(120, 5000), low_cut=25, lookahead=2)
fx.band("master", pre=2, detection="Peak"); fx.compression("low", False)   # COMP OFF of one band
fx.crossovers(); fx.mapping()     # read the crossovers; which FL parameter FLLink takes for which control
```

Bands are low, mid, high and master, each with `pre`, `post` (dB), `attack`, `release`, `release2`, `sustain` (ms),
`curve` (release curve) and `attack_curve` 1..8, `detection` (FL: sustain mode, PEAK/RMS), `separation`, `ceiling` (dB)
and `saturation` (the text FL shows, such as "50% mode A"). The names were read from FL 26.1 on Windows ("Low band pre
gain", "Master release curve", ...); FL 26.1 has no band solo and no linear phase, so those are refused. In other FL
versions FLLink reads the names at run time and assigns them strictly: every word must say one band and one control, no
second parameter may claim the same, and FL must show the expected unit.
Whatever is not clear is not set and is listed with the reason. Maximus has no threshold or ratio knob; both are points of
the curve in its window. Drive the curve with `pre`, or load a preset (`t.maximus(preset="...")`).

### Sibilants (de-esser) and multiband compression

```python
r = fl.sibilance("Vocals", bars=(17, 25))     # every sharp S: bar, length, level against the voice, frequency
fl.deess("Vocals", bars=(17, 25), reduce=5)   # tame them by about 5 dB, checked by measurement
fl.deess("Vocals", bars=(17, 25), freq=(5000, 9000))   # only this range; freq=6000: everything above it
t.multiband(low={"threshold": -24, "ratio": 3, "attack": 10, "release": 120}, high={"threshold": -28, "ratio": 2},
            crossovers=(200, 4000))           # bands left out pass uncompressed in a new instance
fl.dynamics("Vocals", slot=3, bars=(17, 25), off="compression")   # what it compresses, per band over time
```

FL has no de-esser of its own. Image-Line recommends Fruity Multiband Compressor or Maximus for the job, because
compression acts only while an S is too loud, where an EQ dulls the whole track
([article](https://www.image-line.com/fl-studio-news/de-essing-options-in-fl-studio)). FLLink uses Fruity Multiband
Compressor: its high band from a frequency upward, or its mid band for a narrow range; the other bands stay at 1:1.

`fl.deess` records the track solo, finds the sibilants and picks the frequency from them (or takes `freq`). It sets the
compressor, records again and corrects the threshold until the sibilants drop by `reduce` within 1 dB, in up to four
real-time passes. If there are no sibilants, no plug-in is loaded. The answer also says whether the voice between the
sibilants lost brightness (`voice_highs_db`, with a warning). If the sibilants drop by less than half of `reduce`,
FLLink sets everything back and stops with an error. A second call reuses the de-esser; a multiband compressor used for
other work is left alone. Effects behind the de-esser are off while measuring and can bring sibilants back.

The detection compares 4-12 kHz with the range below 3 kHz, so it needs a single voice: cymbals and full mixes look like
sibilants. It was checked on synthetic and a few spoken recordings, not on singing. No parameter name of the plug-in is
known from a running FL yet: FLLink reads them at run time and sorts them by their words. In `fl.deess`, FLLink Tap asks
the user for whatever does not fit; `t.multiband` leaves it unset and reports it. Not yet tested in a real FL.

### Compare with a reference song

```python
r = fl.compare_reference("~/Music/ref.wav", bars=(49, 57))    # records bars 49-56, takes the song's loudest passage
r["deviations"]                                               # what lies outside the reference's own range, largest first
r["bands"]["bass 60-120"]["level"]                            # mix, reference, difference, the reference's range
fl.compare_reference("ref.wav", bars=(17, 25), at=(30, 46))   # a passage of the reference, in seconds
fl.compare_reference("ref2.flac", mix=clip)                   # a clip of fl.listen or a file, no new recording
```

On the command line: `fllink reference ref.wav 49-57`, or without FL `fllink reference ref.wav --mix mix.wav`.

It reads WAV, FLAC, AIFF, OGG and MP3 up to 15 minutes. Both sides are compared at equal loudness, so a louder master
does not look better: band levels are relative to each recording's own LUFS, and every difference is mix minus
reference. For seven bands the answer holds the level, how far the peaks stick out of the mean (density) and side
versus mid (width), also third octaves, LUFS, true peak, peak to loudness, loudness range and stereo of both.

`reference_range_db` is where 80 % of the reference's 10-second windows lie, so a difference inside it also occurs
between two passages of that song. `deviations` leaves those out. If the bars are shorter than half the song, FLLink
takes the song's loudest passage of the same length; `passage` says which. `notes` names a mono reference and a lossy
file that holds nothing above a frequency. Both come back as clips at equal loudness, stored in FLLink's folder. The
comparison changes nothing in the project. Tested with generated signals, not yet with a recording from FL.

### Compression over time (Maximus and other dynamics effects)

```python
r = fl.dynamics("Master", bars=(49, 57))                         # the Maximus on the master, at its crossovers
r["summary"]; r["moments"]; r["per_bar"]; r["files"]             # files: timeline as CSV, SVG picture and JSON
fl.dynamics("Drums", slot=2, bars=(17, 21), file="drums-comp")   # any effect, slots count from 0
fl.dynamics("Master", bars=(49, 57), off="compression")   # Maximus' compression alone, see below
```

On the command line: `fllink dynamics Master 49-57 --compression --out master-comp`.

FL's script API reports no gain reduction of any plug-in, so FLLink measures it: it records the bars in real time with
the effect and with its mix at 0, lines both passes up and compares 50 ms windows per band. Per band and window the
CSV holds the level without the effect, the change and the reduction. The numbers mean:

- `change_db`: everything the effect does to the band's level, so also its gain and saturation.
- `reduction_db`: the change below its resting value (where the effect acts least). Fixed output gain drops out. If the
  effect never lets go, it really reduces more: read it as "at least".
- `off="compression"` compares with Maximus' COMP OFF in every band instead of mix 0. That turns off only a band's
  compression envelope and leaves the rest of the band active
  ([manual](https://flstudio.image-line.com/help/html/plugins/Maximus_Controls.htm)), so the change is the compression
  alone. If FLLink cannot tell the switches, it says so before recording. `off={"<parameter>": value}` does the same
  with any parameters of any effect.

Effects behind the measured one (later slots, buses, the master) are at mix 0 in both passes, because a limiter there
would even out the difference; every mix is set back and checked. A track other than the master plays solo, so an
effect keyed by another track may not react. Without `bands` FLLink takes Maximus' crossovers if FL shows
them in Hz, else 200 Hz and 4 kHz; `bands` in the answer says which. If the song plays differently each time, the answer carries a `warning`. Not yet tested live.

## Export

```python
fl.export(bars=(17, 25))                          # MP3 for a model: ~/FLLink/exports/<project>/<time> bars 17-25.mp3
fl.export("~/Music/mix.flac")                     # whole song with its reverb tail; wav, flac, aiff, mp3, ogg
fl.export("~/Music/mix.wav", bits=16)             # 16 (dithered), 24 (default) or 32 bit float
fl.export("~/Music/stems", stems=True)            # master and every playing track as its own file
```

`fl.export` renders audio through FLLink Tap. The answer names each file with its size, length, LUFS, true peak, spectrum
and stereo image, all measured on the written file, plus the bar range, the tempo and how it was recorded.

- **For a language model:** without a path the file is an MP3 at 192 kbit/s, less for very long songs so that it stays
  at about 10 MB. Every recording FLLink reports (`fl.listen`, `fl.multitrack`, `fl.ab`) also names an MP3 copy
  next to its WAV; `clip.mp3()` returns it. An MP3 you name yourself has 320 kbit/s (`bitrate=` changes it).
- **Never clipped in silence:** a recording above 0 dBFS is turned down until its true peak is -1 dBTP. All files of one
  export get the same gain, so stems keep their balance. `gain_db` and `warning` say so. `clipping="clip"` keeps the
  level and cuts the peaks like a DAW export, `bits=32` keeps everything.
- **End of the song:** the whole song is recorded up to 8 s beyond its end (`tail=`), so reverb and delay ring out;
  silence is cut off. `preroll=1` starts a bar early so tails from before a range are in it.
- **Stems:** each track is soloed and recorded at the master, one playback per track.

How it is recorded is decided by FLLink, for `fl.listen` too, not by the model:

| What | Way |
| --- | --- |
| up to 16 s, a solo track, stems | live: FL plays, FLLink Tap records |
| longer | FL's own export, faster than real time: FLLink Tap asks the user to press Ctrl+R and Start |
| longer, but nobody starts the export within the length of the range (at most 30 s), or the user clicks "Record live now" | live |

`offline=False` always records live, `offline=True` waits for the export (up to `timeout`, 900 s). `route` and `why` in
the answer (`clip.stats["route"]`) say what happened. FL's meters per track exist only in live recordings.

For the offline way FLLink selects the bars in the playlist, so FL renders only them, and arms FLLink Tap (parameter
"Offline"); the tap records the render (the host reports VST3 `kOffline` processing), FLLink cuts the bars at the beats FL
reported, also across tempo changes, and writes its own file. The file FL writes itself does not matter. FL's script API
has no render command and its command-line renderer (`FL64.exe /R`) does not run while FL is open, so one click by the
user is needed. With FLLink Stems in the master's last slot `offline=True, stems=True` also writes its aux inputs as
stems. The automatic choice, the tail and the cut at tempo changes are not tested live yet; the last one needs a FLLink
Tap built from 0.7.0 on.

Project files: at most two per song, the main project and one FLLink project `<name>_fllink.flp`. Work
happens in the main project, with `fl.snapshot()`/`fl.restore()` as undo; `fl.save()` overwrites the open file and
returns the path it checked on disk. FL's API cannot save to a chosen path (only `midi.FPT_Save` and `FPT_SaveNew`,
which would create numbered copies such as `Song_2.flp`), so FLLink never creates project files:
`fl.use_fllink_project()` checks whether the FLLink project is open; if not, FLLink Tap asks the user to save or open it
and the call waits until it is. `fl.save()` asks the same way when the project was never saved.
If FL names a file that FLLink does not find (its folder was moved) or finds twice, both stop with an error and save
nothing; `fl.project_lookup()` tells found, unnamed, missing and ambiguous apart without asking anybody, and
`fl.add_project_root(folder)` adds the new place.
`fl.save_new_version()` is refused. Snapshots do not bring back plug-ins.

## Names, colours, notes, playlist

```python
fl.track("Insert 5").rename("Lead Vox").color("#ff8800")      # likewise fl.channel, fl.pattern, fl.playlist_track
fl.channel("Kick").to_mixer("Drums")
p = fl.pattern("Verse", create=True); p.length(bars=4)        # FL has a longest length, see below
p.steps("Kick", "x...x...x...x...")                           # step sequencer
old = p.write("Piano", [("C5", 0, 1), ("E5", 1, 1, 0.7)])     # pitch, start, length, velocity in beats
p.write("Piano", old["before"])                               # undo
p.read("Piano")                                               # notes as dicts
p.move_notes("Ch 0", "Kick", pitches=["C5"])                  # move notes to another channel, checked
p.quantize("Bass", "1/16"); p.humanize("Keys", seed=0)        # each returns "before": p.write(ch, r["before"]) undoes it
p.transpose("Lead", -12); p.fit_scale("Lead", "A minor")
p.key(); fl.key()                                             # likely keys (Krumhansl-Schmuckler) of a pattern or the song
b = p.clone("Drums B")                                        # a copy for a variation; repeats reuse ONE pattern
p.split_by_channel()                                          # one checked pattern per channel; the original stays
fl.marker(17, "Drop"); fl.markers()                           # added once, checked in the saved file
fl.select((17, 25)); fl.play(17); fl.stop()
```

### Arrangement check

```python
a = fl.arrangement()          # every clip: track, bar, length in bars, pattern, its channels; markers, time signature
r = fl.check_arrangement()    # names promise bars: "Drums Verse @ 17, 33"; missing, extra and overlapping clips
                              # "track_on": False = on a switched-off playlist track, silent; "source_ms": the part of
                              # its recording an audio clip plays; "cut_unknown": why its place is not certain
fl.check_song()               # final check with bars: arrangement, empty bars, muted parts, clipping, true peak,
                              # bass mono, cut tail, loudness per section (plays the song once in real time)
fl.time_signature(3, 4)       # FLLink Tap asks for FL's project settings, FLLink waits until FL's bar length fits
fl.why_silent("Bass", 17)     # the first break: no note there, muted playlist track, muted channel, mixer, routing
```

Arranging, with what FL offers:

```python
fl.ensure_playlist_track("Drums", "#ff3b30")          # existing, else the next free track, named and coloured
fl.duplicate_bars((17, 25))                           # every track's clips in bars 17-24, again from bar 25
fl.copy_bars((1, 9), to=33); fl.delete_bars((41, 45))   # refused if a range edge cuts through a clip: FL's time
                                                         # selection takes such clips whole (tested on Windows)
fl.arrange({"Drums": {"Drums Verse": [1, 9, 17], "Fill": 16},      # the whole song: {track: {pattern: bars}}
            "Bass": {"Bass Verse": [1, 9, 17]}})                   # dry=True only shows clicks and copies
fl.place_pattern("Drums Verse", 17, "Drums")          # FLLink Tap asks the user to click there; FLLink checks
fl.ensure_automation("Bass Cutoff", "the Cutoff knob of 'Bass'")   # FLLink Tap asks; FLLink names and checks it
```

FL's script API cannot place, copy or delete clips or create automation clips. Whole sections go with FL's own keys
on a time selection (Ctrl+B, Ctrl+C/V, Delete; FL must be in front): FLLink saves before and after, compares the
playlist in the saved file with what the step should give, and undoes it with FL's undo if anything else changed.
A single pattern at a given place, and a new automation clip, need a click: FLLink prepares FL (pattern selected, bar
marked), FLLink Tap asks the user, and FLLink checks the result by itself. These steps save the project.

`fl.arrange` needs about one click per pattern and playlist track, however often the pattern plays: FLLink works out which
bar ranges can be copied to fill the plan, asks for the remaining clicks on one card, one after the other, and copies the
rest. A clip that never stands alone in its bars is clicked once after the song's end, copied from there and removed. A
click in the wrong place is taken back and asked again. Clips that are already there count, clips outside the plan stay
and are listed, and running the same plan again continues an interrupted one. Patterns with exactly the same notes and
automation are placed as one pattern (`reused`). If FL does not take the copy keys as expected, FLLink undoes that step
and asks for the remaining clicks instead.

Not yet tested live: `fl.arrange`, the keys on a time selection, scrolling to the bar where FL pastes, and whether FL puts a new automation clip on the
playlist by itself.

FL's script API cannot read playlist clips, so these read the saved project file and say so in `source` (file, time
of the save, and whether FL holds changes that are not saved yet). Mutes, mixer and routing come from FL live. Nothing
is changed.

### Channels, instruments, samples and presets

```python
fl.ensure_channel("Bass", "3x Osc")          # the channel, created if missing
fl.ensure_channel("Kick", "Kicks/22in Kick.wav")
fl.channel("Lead").load("Pluck.fst")         # a preset file, sample or plug-in from FL's browser
fl.channel("Lead").presets(); fl.channel("Lead").preset("Pluck")   # internal presets, then .params()
fl.browser.find("FLEX"); fl.browser.selected()
fl.instruments("osc")                         # installed instruments from FL's plug-in database
fl.samples("kick 808", measure=True)          # files in FL's Packs (+ config "sample_roots"): item, length, LUFS, bands
r = fl.process_audio("riser.wav", trim=(0, 4), fade_out=0.5, normalize_db=-1)   # numpy, always a new file
fl.import_audio(r["file"], channel="Riser")   # copied where FL's browser looks, then loaded like a sample
ch = fl.channel("Lead")
ch.volume(db=-6); ch.pan(-0.2); ch.pitch(20); ch.mute(); ch.solo(False)   # channel rack levels, read back
ch.set("Cutoff", "2 kHz"); ch.get("Cutoff"); ch.instrument().params("cut")  # the instrument's parameters
fl.tempo(92)                                  # song tempo in BPM, read back
fl.tempo_at(33); fl.tempo_changes({1: 120, 33: 128})   # tempo automation: read per bar; Tap asks for the points
fl.swing(50)                                  # experimental: FL's main swing control, read back, else Tap
fl.automate(fl.track("Bass").fx[0], "Cutoff", {17: "200 Hz", 25: "8 kHz"})   # experimental curve, see below
```

**Experimental, not yet tried in FL.** FL adds script functions with new versions, and the API stubs FLLink was
written against (version 37) have no swing, no plug-in mute and no automation points. FLLink therefore asks FL at run
time which functions it has (`link.api`), never guesses one, and keeps a write only if reading it back matches:
`fl.swing(percent)` sets FL's main swing control (REC_MainShuffle; FL 2026 has no swing function for scripts) through
FLLink's script in FL, never while FL records, and reads it back; else FLLink Tap asks the user to turn the knob.
`fx.mute()` sets the slot's mix to 0 and `fx.mute(False)` puts the mix from before back, both read back. FL 2026's
`mixer.setPluginMuteState` is not used: on Windows its getter returned 0 whatever the slot did, so it could not be
checked. If FL reports mix 0 already, `mute()` changes nothing and says why.
`fl.automate(fx, name, points)` draws a curve. FL records into the pattern that is selected, so FLLink makes a new
pattern of the curve's length ("Cutoff 17-25") and FLLink Tap asks the user to place it on the playlist track
"Automation"; the song's own patterns stay as they are. The user then arms FL's recording for automation on a card,
FLLink plays the bars and moves the control along the points, the user disarms, and FLLink reads the control at
every point to check what FL plays. Whether FL records a script's changes at all is the open question.

Channel levels and instrument parameters are part of `fl.snapshot()`/`fl.restore()`. `ch.set` works like an effect's
`set`: a raw value 0..1, or a text that FLLink finds by FL's own display of the parameter. If this FL cannot set the
tempo by script, FLLink Tap asks the user to type it and FLLink waits until FL shows it.

FL's script API cannot add a channel or load an instrument, sample or preset file into one. FLLink therefore uses FL's
own keys, and checks every step: `ensure_channel` returns the channel if it exists; otherwise it clones a channel
(Alt+C, the channel count is checked), finds the item with the browser's search (Ctrl+F, in the browser's "All" tab,
folders never match), loads it into the clone with Enter and compares the full channel list before and after, so a
load into the wrong channel stops with an error. If a key press does nothing, FLLink focuses the window again, checks
channel and item once more and repeats it. An effect name is refused before any key. If the load fails, the clone is removed with FL's undo and the list
is checked again. FL must be in front while it runs; FLLink Tap shows the hands-off card. `preset()` steps through a
generator's internal presets until FL reports the wanted name.

`fl.drop_test("Kick.wav")` is an experiment for Windows: would the channel rack take the file dropped onto it as from
Explorer? It only hovers; `drop=True` lets go once, reports what changed and undoes it.

`move_notes` reads the source, adds the notes to the target, reads the target back and compares every note property
(pitch, start, length, velocity, pan, release, filter, colour, fine pitch, slide, porta, mute). Only then does it
remove them from the source; on any difference the source stays as it was.

### Colour, name and sort by instrument group

```python
plan = fl.style()                       # nothing changes: group, new name, colour and mixer order per track
r = fl.style(apply=True)                # colour + tag ("DR Kick", "VX Lead"), sort the mixer by group
fl.style(apply=True, groups={"Lead": "synth", "Odd one": None}, sort=False)   # decide yourself, keep the order
fl.restore(r["snapshot"]); fl.unsort_mixer(r["moves"])                       # undo: names and colours, then order
fl.theme()                              # the groups, tags and colours
```

One theme, the dark-appearance system colours of Apple's
[Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines/color):
Drums red, Bass purple, Keys blue, Synth/Lead yellow, Pads mint, Guitar brown, Vocals pink, FX green, Returns/Bus gray.
Colour is never the only cue: every styled name starts with a two-letter tag and the mixer is sorted by group.
Channels take the colour of their mixer track; named playlist tracks get colour and tag. FL's script API cannot move
tracks, so the mixer is sorted with FL's own shortcut Alt+Left/Right (Mac Opt), pressed only while FL has the keyboard
(Mac: the same Accessibility permission as below). Plug-ins, sends and channel links move with the track. Playlist
tracks keep their order (FL offers only Shift+mouse wheel for that).

Notes need a piano-roll script. The first time in each FL session the user starts it: Piano roll > tools menu >
Scripts > `FLLinkNotes`. FLLink Tap asks for this on a card and waits; the model does nothing. After that FLLink
presses the shortcut "repeat last script" (Ctrl+Alt+Y, Mac Cmd+Opt+Y), up to three times, and asks again only if the
script still does not answer. If you run another piano-roll script in between, the shortcut repeats that one, and
FLLink Tap asks for `FLLinkNotes` again. On a Mac the terminal needs the "Accessibility" permission for the shortcut.

FL's piano roll shows the channel that was selected when it was last opened, and no window title names it. So FLLink
selects the channel, closes the piano roll and opens it again, and before every press checks, by reading only, that
the piano roll has the focus, exactly this channel is selected and the right pattern is current. `FLLinkNotes` (version
5, `fllink install`) also checks before it changes anything: every step-sequencer step of the channel must have a note
in the piano roll, and the notes must be the ones FLLink read just before or, if FL has no unsaved changes, those in
the saved project file. Anything else means it shows another channel: it stops, and no note is changed. If FL fails
while writing, the script puts the earlier notes back.
When a call ends, for any reason, its request is withdrawn, so a later manual start of `FLLinkNotes` never applies it
elsewhere.

FL starts piano-roll scripts only from its menu; neither controller scripts nor the command line can start one, and its
documentation names no other way ([piano roll scripting](https://www.image-line.com/fl-studio-learning-content/fl-studio-online-manual/html/pianoroll_scripting_api.htm)).
FL 26.1 also lets a script open files only in its own folder, so the request and answer files live next to
`FLLinkNotes.pyscript` in `Piano roll scripts`. `fl.piano_roll_status()` says whether notes can be written now and what
the user has to do; `fl.ensure_piano_roll_ready()` waits for that one start. The script reports its problems in FL's
script output and to FLLink instead of failing silently.

## Measurements

Every recording comes back measured; the model does not have to work anything out itself:

| Value | Source |
| --- | --- |
| Peak level, typical level, activity, left-right balance and loudest bar per mixer track | FL's meters, all tracks in one pass |
| LUFS, short-term LUFS, true peak, seven frequency bands, stereo width | computed by FLLink from the recording |

FL gives scripts only peak levels: no LUFS, no spectrum and no gain reduction (`fl.dynamics` measures
it from two recordings). FLLink reads the meters about seven times
a second, so very short peaks can be missed. For the output, the true peak is what counts.

## Master plus single tracks

```python
m = fl.multitrack((17, 25))                              # master and every instrument, the model hears all of them
m = fl.multitrack((17, 25), tracks=["Kick", "Bass"])     # record only these tracks
m = fl.multitrack((17, 25), hear=["Kick", "Bass"])       # measure all, send only these
m = fl.multitrack((17, 25), one_pass=True)               # everything in ONE playback
m = fl.multitrack((17, 25), folder="C:/Export")          # files from FL's export instead of playback
print(m)                                                 # levels, bands, stereo, overlaps
```

- By default FL plays the range once for the master and once per track with that track soloed; FLLink Tap on the
  master records each. A stem holds the track's effects, fader, pan, sends and buses; the master's own effects are set
  to mix 0 for the single tracks (a compressor there would react to each track alone) and restored afterwards.
  16 tracks of 8 bars at 120 BPM take a little over 4 minutes. Tracks that are silent in the range are skipped.
- `one_pass=True` is an option for one playback: it needs FLLink Tap in the **last** slot of every recorded track.
  Tracks without it are left out and `m.skipped` says why; their stems have no pan and no bus effects.
- Prototype, to be tested live: `fl.stems_sidechain((17, 25))` records the master and up to 16 stems in **one**
  playback. Put **FLLink Stems** (built with FLLink Tap, 16 extra stereo inputs) into the master's last slot instead of
  FLLink Tap, route or sidechain the tracks to the master, and in its wrapper choose Processing > Auto map inputs.
  Input n is then the n-th lowest track routed into the master; FLLink labels each input with that guess.
- With `folder`: export WAV from FL with "Split mixer tracks" on, including the master. That is faster than real time
  and works for the whole song, but needs a new export after every change.
- Stems contain their own effects and their reverb sends, but not the master's effects.
- `overlaps` names pairs of tracks that each carry at least a quarter of the energy in the same octave at the same
  time. It is a hint, not an error.

## Notes for the model

`fl.multitrack(...)` sends the notes of the range as text, per channel and with their mixer track. `fl.notes((17, 25))`
returns only the notes.

- The source is the saved project file. FLLink looks for it in `FL Studio/Projects` by the project's title. If it is
  elsewhere, use `notes="C:/Songs/song.flp"` or the environment variable `FLLINK_PROJECT`.
- Save first: unsaved changes are missing. FLLink says so.
- A MIDI export works too: `notes="song.mid"`.
- The file is only read. The first arrangement counts. Muted clips are not detected and are listed too.
- If no file is found, everything continues without notes.

## Change log

FLLink keeps a log of everything it changed in a project, so you can see afterwards what the AI did: one JSON line per
step in `~/FLLink/log/<project id>.jsonl`, with time, source (`exec`, `mcp`, `cli` or `python`), the step's purpose,
its code, every change (`mixer.setTrackVolume`, loaded plug-ins, names, routing, piano-roll writes, ...) and the mixer
tracks touched. Reads, playback and FLLink's own recording steps are left out. The audio itself carries no mark.

The project id is kept by FLLink Tap on the master inside the project file (its read-only parameter "Project"), so the
log follows the project across renames and machines. Without a tap the id is the project title from FL's project info.

- `fllink log` (or `--json`) shows the log of the open project.
- In code: `fl.changes.entries()`, `fl.changes.path()`.
- MCP resource `fllink://project/log`.

## Security

- Inside FL only allow-listed API calls run, never code that was sent.
- The model's Python runs with your user rights, or inside the sandbox of the app that runs it. Approving each
  command is the app's job (ChatGPT/Codex, Claude). FLLink itself sends nothing anywhere; recordings stay in `~/FLLink`.
- The change log shows afterwards what was changed, by which source and with which code.

## Limits

- Scripts cannot move plug-ins to another slot. `restore` sets plug-ins added since the snapshot to mix 0.
- Scripts cannot place, move or delete pattern clips or create automation clips. FLLink copies, duplicates and
  deletes whole sections with FL's keys and asks the user (FLLink Tap) for single clips and automation clips.
- Scripts cannot delete channels. Channels are added and loaded only through FL's own keys and browser
  (`ensure_channel`, `load`), with FL in front.
- Patterns: FL 26.1 has a longest pattern length (it kept 512 of its units; whether these are beats, as its manual
  says, or 16th steps is not proven yet). `length()` finds the unit out by reading unused patterns ("unit" in the
  answer), reads back what FL kept and warns; split longer parts into several patterns.
- Playlist steps (`duplicate_bars`, `copy_bars`, `delete_bars`, `arrange`, `marker`, `place_pattern`) work only in
  projects with one arrangement. To check a step FLLink has to save the project; the version from before lies in
  `~/FLLink/backups/<name>.flp.before`.
- Scripts cannot start a piano-roll script or an export; the user does that once, asked by FLLink Tap.
- Soundgoodizer gives scripts no parameters (seen in FL 26.1.6). `t.soundgoodizer` loads it from a preset file FLLink
  writes with the wanted mode and amount (not live-tested yet). The first change takes another slot and puts the old
  instance to mix 0. With one unused instance left behind, if a new one would change the order of the effects, or if no
  slot is free, FLLink Tap asks the user to set the open one. The setting cannot be read back: `fx.settings()` shows the
  slot mix from FL and, apart from it, the mode and amount FLLink set in this session.
- Reverbs and delays: `fl.space` shows only what FL reports. The impulse response loaded in EW Spaces II is not among it.
- The WaveShaper's curve and Distructor's modules can only be set through presets.
- `restore` also brings back names and colours, but not notes and not markers.
- The SIDECHAIN input of Fruity Limiter is chosen in its window: `fl.sidechain` asks the user in FLLink Tap and
  then measures the ducking.
- NewTone's notes, file menu and export cannot be reached by script: `fl.newtone` asks for those clicks in FLLink Tap. It
  corrects the recording's file, so a clip that is time-stretched or pitched in FL comes back without that stretch.
  NewTone stays in its slot afterwards (scripts cannot remove plug-ins).
- `set("Name", "-18 dB")` needs a plug-in that shows its values; otherwise use raw values 0..1. While searching, the
  control jumps back and forth for a moment.
- A range is computed with the current tempo. With tempo changes in the song, its length is off.
- Recording runs in real time.
- While FLLink records, FL's transport belongs to it. If Play or Stop is pressed or the position moved during a take
  (FLLink Tap's song positions show the break), the take is thrown away and recorded again, up to three times; a
  playback that already runs is stopped first, because FL's play command is play/pause. A take that is too short or
  starts elsewhere is an error, never a result.
- After a take FLLink puts Record, solo, mutes, selection, loop mode and position back and reads them again. If another
  project was opened meanwhile, it writes nothing there and says what could not be put back.

## Steps, progress and mouse and keyboard

- **Many steps per job.** A model should plan a task and send it as one script, not one call per step. FLLink Tap
  shows the running job as "Step 2 of 14" with the step's name: every top-level statement is a step, named by the
  comment line right above it (`# Cut 250 Hz on the vocals`), else by its first line.
- **Mouse and keyboard need the user's OK, once per job.** Before FLLink presses its first key in a job (new
  channels, notes, playlist edits, mixer sorting), FLLink Tap shows a blue card with an **Allow** button. After the
  click the job runs through; the next job (the next `fllink exec` script or MCP call) asks again. Without a click
  within 3 minutes FLLink presses no key and the job gets an error saying so.

- **Checked before the first step.** FLLink reads the whole script before it runs any of it. With a syntax error, an
  unknown name or module, a command FLLink does not have, a wrong argument or a clearly wrong type, nothing runs: the
  answer starts with `NOTHING RAN` and lists each error with its line and the right call. Only what is certain to fail
  stops a script; doubts come as hints with the answer. Names inside a project (tracks, plug-in parameters) are only
  known while the script runs.
- **The right project.** A script that changes something names its project in the first lines, `# project: Song.flp`
  (`fllink exec --project Song.flp`, MCP: `project="Song.flp"`). If FL has another project open, or the name is missing,
  nothing runs and the answer names the open one. `Song.flp` and `Song_fllink.flp` count as two projects. Scripts that
  only read need no name. A project without a known file name (never saved, or on macOS, where FL does not show it)
  is named by the id in the `[FL project: ...]` line, or `unsaved` if it has none.

## MCP (optional)

Use MCP only for apps that cannot run shell commands. `fllink exec` is simpler and cleaner: no server process, no client
configuration, and the same runner. `fllink mcp` starts an MCP server over stdio. On purpose it offers one main tool,
`run_python`, which also takes a whole script, instead of dozens of single tools. In addition:

- Tool `help`: the full guide for models (the same text as `fllink docs` and `fllink://docs/api`). The server's
  instructions tell the model to call it first.
- Tool `one_call(purpose, call, project)`: exactly ONE FLLink call, such as `fl.track("Bass").volume(db=-3)` (a chain on one
  object counts as one); anything longer is refused. Its description tells the model to avoid it: from two steps
  on, the steps go together as code into `run_python` or `fllink exec`.

- Tool `search_knowledge` works offline with FL closed. Pass an empty query to list topics, search for
  `kick and bass` or `true peak`, then pass a result's slug or URI to read the full article. Search accepts
  English and German keywords. Articles are written in English.
- Resource `fllink://knowledge/index` links to the bundled mixing and mastering articles under
  `fllink://knowledge/<slug>`. To extend the library, add a Markdown file with a
  title and keywords to `fllink/knowledge/articles/`.
  Include a symptom, a listening test, a reversible intervention and a way to check the result.
- Tool `check_start`: the start check (FLLink Tap must sit in the master's last slot).
- Resources `fllink://docs/api` (every command and the recommended way to work), `fllink://docs/effects`, and live
  `fllink://project/mixer`, `fllink://project/plugins` and `fllink://project/log`.
- Prompt `mix`.

Recordings come back as measurements and a WAV path; with `FLLINK_MCP_AUDIO=1` the server attaches the audio as well.

## Environment variables

`FLLINK_MIDI_PORT`,
`FLLINK_EXCHANGE` (exchange folder; default is the script folder, because FL's Python opens files only there),
`FLLINK_VST3_DIR`, `FLLINK_USER_DATA` (the Image-Line folder), `FLLINK_FL_DIR` (FL's install folder), `FLLINK_SESSION`
(recordings, snapshots and the change log), `FLLINK_SOURCE` (source name in the log), `FLLINK_MAILBOX` (the connector's
mailbox; default `fllink` in the user's temp folder).

## Tests

`pip install -e ".[test]"`, then `PYTHONPATH=.:tests pytest tests`; on Windows `$env:PYTHONPATH=".;tests"; pytest tests`.

## Credits

Own code. [FLStudioMCP](https://github.com/geezoria/FLStudioMCP) and
[fl-bridge-mcp](https://github.com/MadBlast0/Fl-Studio-MCP) (both MIT) served as references: the idea of a file plus a
MIDI wake-up, loading effects through `ui.launchAudioEditor`, and the measured curves of the fader, mixer EQ, EQ 2 and
Delay 3. The project file format comes from FLStudioMCP, [flpkit](https://pypi.org/project/flpkit/) (MIT) and PyFLP.
Notes, clips and names match flpkit on six sample projects from FL 20 to 26.1.

## License

MIT, see [LICENSE](LICENSE).

## Versions, branches and releases

- The version is written once, in `fllink/__init__.py`. The Python package (`pyproject.toml`) and the plug-in
  (`plugin/CMakeLists.txt`) read it from there.
- Nobody pushes to `main`. Work goes to the integration branch `int-<version>` (for example `int-0.5.0`), whose name
  must match the version, and reaches `main` only through a pull request.
- GitHub Actions ([ci.yml](.github/workflows/ci.yml)) runs on every push to `int-*`, on pull requests into `main` and on
  `main`: the tests on macOS and Windows, the Python package, FLLink Tap for macOS (universal, ad-hoc signed) and
  Windows (x64), and an install of each package into a clean environment.
- A pull request into `main` fails if its version is already released. Each merge into `main` publishes the GitHub
  Release `v<version>` with `FLLink-<version>-macOS.zip` and `FLLink-<version>-Windows.zip`, so every state of `main`
  is tested and ready to install.
- Next version: create `int-<next>` from `main` and raise `__version__` in its first commit.

### Quality and security checks

Every push to `int-*` and every pull request into `main` also runs these; each one blocks the merge when it fails:

| Check | Tool | What it covers |
|---|---|---|
| Lint, spelling, workflow security | [ruff](https://docs.astral.sh/ruff/), [codespell](https://github.com/codespell-project/codespell), [zizmor](https://docs.zizmor.sh/) | Python bugs, clean-code and security rules (incl. Bandit's `S` rules), typos in code and docs, insecure GitHub Actions |
| C++ static analysis | [cppcheck](https://cppcheck.sourceforge.io/) | FLLink Tap against the VST 3 SDK headers |
| Secrets scan | [gitleaks](https://github.com/gitleaks/gitleaks) | API keys and passwords in the whole git history |
| Tests (…) | [pip-audit](https://github.com/pypa/pip-audit) | known vulnerabilities in the installed dependencies, per OS and Python |
| CodeQL (python, c-cpp, actions) | [CodeQL](https://codeql.github.com/) | security and quality queries; results under Security > Code scanning |
| Dependency review | [dependency-review-action](https://github.com/actions/dependency-review-action) | pull requests only: new dependencies with known vulnerabilities (moderate or worse) or GPL/AGPL licenses |
| Scorecard | [OpenSSF Scorecard](https://github.com/ossf/scorecard) | security practices of the repository, weekly and on `main`; score in the badge above |

Rules and exceptions live in `pyproject.toml` (`[tool.ruff]`, `[tool.codespell]`). Run them locally before pushing:

```
pip install ruff codespell
ruff check . && codespell
```

## Contributors

- **Tim** ([@Tim3399](https://github.com/Tim3399)): creator and maintainer; product direction, design decisions and
  live testing in FL Studio on macOS and Windows.

FLLink is released under the [MIT License](LICENSE).

## Contact

- Questions, requests and contributions: [git@timratermann.de](mailto:git@timratermann.de), or an issue on GitHub.
- Licensing: [licensing@timratermann.de](mailto:licensing@timratermann.de).
