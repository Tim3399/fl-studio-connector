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

**Status:** version 0.5. The test suite runs against a simulated FL. On a Mac with FL Studio 2026 (26.1.7) the
connection, recording, mixer, effects, snapshots, patterns and multitrack recording were tested live. The piano-roll
notes, the MCP server against a live FL, and everything on Windows have not been tested live yet. `fllink exec` was
tested live, also from inside Codex's sandbox through `fllink connect`. Try it on a copy of your project first.

## Setup

Ready-made packages for macOS (universal) and Windows (64-bit) are on the
[Releases](https://github.com/Tim3399/fl-studio-connector/releases) page; [docs/INSTALL.md](docs/INSTALL.md) installs
one in four commands. The steps below install from a checkout of this repository.

Requirements: Python 3.11 or newer, FL Studio 2025 or newer (2026 recommended).

1. Create the MIDI port `FLLink`. It only wakes the script inside FL and needs no system permissions.
   - Windows: with loopMIDI.
   - Mac: Audio MIDI Setup > Window > Show MIDI Studio > double-click IAC Driver, tick "Device is online", rename the
     port to `FLLink`, Apply.
2. In this folder: `pip install -e ".[plugin]"` (the extra brings CMake and Ninja to build the plug-in; a C++ compiler
   is needed too: Xcode command line tools on the Mac, Visual Studio Build Tools on Windows).
3. `fllink install` puts the controller script and the piano-roll script into FL's settings folder. If the program may
   not write there (macOS protects "Documents"), they go to `~/FLLink/install` to copy by hand.
4. `fllink install-plugin` installs the recording plug-in **FLLink Tap** (VST3) into the VST3 folder (on macOS the
   user's folder, without admin rights). `--rebuild` builds it from `plugin/` (CMake, a C++ compiler; fetches the VST 3 SDK 3.8.1, MIT).
   - Windows: FL 2026 scans VST3 plug-ins only in `C:\Program Files\Common Files\VST3`; folders added under Plugin
     search paths are scanned as VST2 only. The plug-in therefore goes there, and Windows asks once for admin rights.
5. Restart FL.
   - Options > MIDI settings: select the input `FLLink` (Mac: "IAC Driver FLLink"), controller type `FLLink`, Enable.
   - Options > Manage plugins > Find plugins.
6. **FLLink Tap belongs on the master only, in its LAST slot (slot 10 in FL 26.1).** The plug-in passes audio through
   unchanged and only records while FLLink arms it. `fllink check` (`fl.ensure_tap()` in code, MCP tool `check_start`)
   checks this before every recording. If the tap is anywhere else, FLLink does not record and says what to do: a tap
   before an effect would silently miss that effect.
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

The plug-in's window shows that everything works: a status light (red "Nimmt auf" while recording, green "Verbunden mit
FLLink" when FLLink talked to FL within the last 30 s, grey "Bereit" otherwise), L/R meters with peak hold, and the
latest recording with its range, length, LUFS, true peak and file. FLLink writes `~/FLLink/tap/status.json` for it. The
bottom row shows whether the connector runs ("Connector läuft"). When it does not, the button "Connector starten" opens
`~/FLLink/connect.command` (macOS, in Terminal) or `%USERPROFILE%\FLLink\connect.cmd` (Windows), which `fllink install`
and `fllink connect` write. So after starting FL you can start the connector from the plug-in.

![FLLink Tap](docs/fllink-tap.jpg)

Fallback with `FLLINK_CAPTURE=system`: Windows records the default output device by WASAPI loopback (then choose
"FL Studio ASIO" in FL), macOS records only FL with a Core Audio process tap (macOS 14.4+, needs the "System Audio
Recording" permission). `FLLINK_AUDIO_DEVICE` picks an input device instead, such as BlackHole.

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
fllink multitrack 17-25              master and every track alone, with overlaps
fllink notes 17-25 --file song.flp   notes of a range, from the file, without FL
fllink learn                         load every effect once and check it (empty project only!)
fllink connect                       start after FL and leave open: runs the scripts models send
fllink exec script.py                a whole script, `fl` is ready; prints output, recordings and measurements
fllink exec -m "purpose" <<'PY'      the same from stdin, the way a model sends it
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
fl.ab(before, fl.listen(bars=(17, 25))) # both at equal loudness, plus the measured difference
```

## Effects

Every argument is optional. A call sets up the last plug-in of that kind on the track, or loads one. `new=True` loads
another, `mix=0..1` is the slot's mix, `preset="Name"` loads a preset (`fl.presets("Distructor")`).

Plug-in classes: every plug-in is an `Effect` (slot, mix, bypass, `params`, `get`, `set` by name). Plug-ins FLLink
knows well have their own class in [`fllink/fx/`](fllink/fx) with commands in real units, found through a registry by
FL's plug-in name: `ParametricEQ2.band(3, freq=250, gain=-2, q=1.2)`, `Limiter.ceiling(-1)`,
`Compressor.threshold(-18).ratio(4)`. A new one is a module there with a subclass decorated `@register`.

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
t.limiter(ceiling=-1); t.soft_clipper(threshold=-3)
```

Whatever FL does not accept is listed in the answer under `NICHT EINGESTELLT` (not set). Plug-ins that show no values
are reported as `Reglerstellung` (knob position): 50 is the middle of the knob, not a unit.

Where the parameter names come from: for EQ 2, Compressor, Limiter, Reeverb 2, Delay 3, Soft Clipper and the width of
Stereo Enhancer, FLStudioMCP lists names from a running FL 26.1. Single controls in them and all other plug-ins follow
the FL manual and are unverified. `fllink learn` shows what matches on your system and writes `~/FLLink/effekte.json`.

## Export

`fl.export(path, bars="full", format=None, stems=False, preroll=0)` renders audio through FLLink Tap, without FL's
export dialog and in real time: WAV (24 bit) or MP3 (320 kbit/s, via libsndfile, which `soundfile` ships). A file name
exports the mixdown; with `stems=True` (or a list of tracks) a folder gets the master and every playing track as its own
file, each track soloed and recorded at the master (one playback per track). `preroll=1` starts a bar early so reverb
and delay tails from before the range are in it.

Long songs, faster than real time: `fl.export(path, offline=True)` arms FLLink Tap (parameter "Offline") for FL's own
export and returns `ask_user`, the sentence asking the user to press Ctrl+R and Start in FL. FL renders offline, the
tap records that render (the host reports VST3 `kOffline` processing) and `fl.export_finish()` cuts the bars and
writes the file to FLLink's path; the file FL writes itself does not matter. FL's script API has no render command
and its command-line renderer (`FL64.exe /R`) does not run while FL is open, so one click by the user is needed.
With FLLink Stems in the master's last slot the same render also writes its aux inputs as stems.

Project files: at most two per song, the main project and one FLLink project `<name>_fllink.flp`. Work
happens in the main project, with `fl.snapshot()`/`fl.restore()` as undo; `fl.save()` overwrites the open file and
returns the path it checked on disk. FL's API cannot save to a chosen path (only `midi.FPT_Save` and `FPT_SaveNew`,
which would create numbered copies such as `Song_2.flp`), so FLLink never creates project files:
`fl.use_fllink_project()` checks whether the FLLink project is open and otherwise returns the sentence asking the user to
save or open it by hand. `fl.save_new_version()` is refused. Snapshots do not bring back plug-ins.

## Names, colours, notes, playlist

```python
fl.track("Insert 5").rename("Lead Vox").color("#ff8800")      # likewise fl.channel, fl.pattern, fl.playlist_track
fl.channel("Kick").to_mixer("Drums")
p = fl.pattern("Verse", create=True); p.length(bars=4)
p.steps("Kick", "x...x...x...x...")                           # step sequencer
old = p.write("Piano", [("C5", 0, 1), ("E5", 1, 1, 0.7)])     # pitch, start, length, velocity in beats
p.write("Piano", old["before"])                               # undo
fl.marker(17, "Drop"); fl.select((17, 25)); fl.play(17); fl.stop()
```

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

Notes need a piano-roll script. The first time in each FL session you start it yourself: Piano roll > tools menu >
Scripts > `FLLinkNotes`. After that FLLink presses the shortcut "repeat last script" (Ctrl+Alt+Y, Mac Cmd+Opt+Y). If you
run another piano-roll script in between, run `FLLinkNotes` once afterwards, or the shortcut repeats the other one. On a
Mac the terminal needs the "Accessibility" permission for the shortcut.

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

FL gives scripts only peak levels: no LUFS, no spectrum and no gain reduction. FLLink reads the meters about seven times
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
- Scripts cannot place, move or delete pattern clips in the playlist. You do that by hand.
- The WaveShaper's curve and Distructor's modules can only be set through presets.
- `restore` also brings back names and colours, but not notes and not markers.
- You choose a compressor's sidechain input in the plug-in window.
- Only effects can be loaded, not instruments.
- `set("Name", "-18 dB")` needs a plug-in that shows its values; otherwise use raw values 0..1. While searching, the
  control jumps back and forth for a moment.
- A range is computed with the current tempo. With tempo changes in the song, its length is off.
- Recording runs in real time.

## MCP (optional)

Use MCP only for apps that cannot run shell commands. `fllink exec` is simpler and cleaner: no server process, no client
configuration, and the same runner. `fllink mcp` starts an MCP server over stdio. On purpose it offers one main tool,
`run_python`, which also takes a whole script, instead of dozens of single tools. In addition:

- Tool `search_knowledge` works offline with FL closed. Pass an empty query to list topics, search for
  `Kick und Bass` or `true peak`, then pass a result's slug or URI to read the full article. Search accepts
  English and German keywords. Articles are written in English.
- Resource `fllink://knowledge/index` links to the bundled mixing and mastering articles under
  `fllink://knowledge/<slug>`. To extend the library, add a topic and search terms in `fllink/knowledge.py`.
  Include a symptom, a listening test, a reversible intervention and a way to check the result.
- Tool `check_start`: the start check (FLLink Tap must sit in the master's last slot).
- Resources `fllink://docs/api` (every command and the recommended way to work), `fllink://docs/effects`, and live
  `fllink://project/mixer`, `fllink://project/plugins` and `fllink://project/log`.
- Prompt `mix`.

Recordings come back as measurements and a WAV path; with `FLLINK_MCP_AUDIO=1` the server attaches the audio as well.

## Environment variables

`FLLINK_CAPTURE` (`system` for loopback instead of the plug-in), `FLLINK_MIDI_PORT`, `FLLINK_AUDIO_DEVICE`,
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
