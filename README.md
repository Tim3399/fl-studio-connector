# FLLink

Astra (GPT-6.3) mixt und mastert in deinem offenen FL-Studio-Projekt. Astra schreibt Python, FLLink führt es aus,
nimmt das Ergebnis auf und schickt es als Audio zurück. Läuft auf macOS und Windows.

Zusätzlich gibt es einen schlanken MCP-Server für Claude und andere MCP-Clients: ein einziges Tool `run_python`
und die Dokumentation als Ressourcen (Abschnitt MCP).

**Stand:** Version 0.4. Alle Tests laufen gegen ein simuliertes FL. In einem echten FL Studio und mit der echten
OpenAI-API ist sie noch nicht gelaufen. Teste zuerst mit einer Kopie deines Projekts.

## Einrichten

Voraussetzung: Python 3.11 oder neuer, FL Studio 2025 oder neuer (empfohlen 2026), ein OpenAI-API-Key.

1. MIDI-Port `FLLink` anlegen. Er weckt nur das Skript in FL und braucht keine Systemrechte.
   - Windows: mit loopMIDI.
   - Mac: Audio-MIDI-Setup > Fenster > MIDI-Studio > IAC-Treiber doppelklicken, „Gerät ist bereit“ anhaken,
     Port in `FLLink` umbenennen, Anwenden.
2. In diesem Ordner: `pip install .`
3. `fllink install` legt das Controller-Skript und das Piano-Roll-Skript in FLs Einstellungsordner. Darf das Programm
   dort nicht schreiben (macOS schützt „Dokumente“), landen sie in `~/FLLink/install` zum Kopieren von Hand.
4. `fllink install-plugin` installiert das Aufnahme-Plugin **FLLink Tap** (VST3) in den Plugin-Ordner des Benutzers,
   ohne Adminrechte. `--rebuild` baut es aus `plugin/` neu (CMake, Compiler, lädt das VST-3-SDK 3.8.1 unter MIT).
5. FL neu starten.
   - Options > MIDI settings: Eingang `FLLink` (Mac: „IAC-Treiber FLLink“) auswählen, Controller type `FLLink`, Enable.
   - Options > Manage plugins > Find plugins.
6. `fllink check` setzt **FLLink Tap** in den letzten Slot des Masters (Slot 10 in FL 26.1). Das Plugin reicht den Ton
   unverändert durch und nimmt nur auf, solange FLLink es einschaltet. Dasselbe ist `fl.ensure_tap()` im Code und das
   MCP-Tool `check_start`; `fl.listen` ruft es beim ersten Mal selbst auf.
   - FL 2026 setzt Effekte über sein Modul `ilmcp` gezielt in einen Slot. Ist Slot 10 frei, kommt der Tap dorthin,
     ein älterer Tap weiter oben wird entfernt. Ist Slot 10 belegt, kommt er in den höchsten freien Slot, und der Check
     nennt die Plugins dahinter, die in der Aufnahme fehlen. Fremde Plugins verschiebt FLLink nie, ihre Einstellungen
     gingen dabei verloren.
   - Ältere FL-Versionen laden nur in den nächsten freien Slot; der Check sagt dann, wo der Tap sitzt.
7. `fllink doctor` prüft Plugins, Verbindung, Mixer und Aufnahme.

### Aufnahme

FLs Skript-API liefert kein Audio. FLLink nimmt deshalb mit dem eigenen Plugin FLLink Tap **in FL** auf: Das Skript
schaltet es über Parameter scharf, das Plugin schreibt nach `~/FLLink/tap`, FLLink schneidet sampelgenau ab der
Song-Position. Dafür sind keine Systemrechte, kein Loopback und kein virtueller Audiotreiber nötig, und andere
Programme landen nicht in der Aufnahme.

Das Fenster des Plugins zeigt, ob alles läuft: Statuslicht (rot „Nimmt auf“, grün „Verbunden mit FLLink“, wenn FLLink
in den letzten 30 s mit FL gesprochen hat, sonst grau „Bereit“), Pegel L/R mit Peak-Hold und die letzte Aufnahme mit
Bereich, Dauer, LUFS, True Peak und Datei. FLLink schreibt dafür `~/FLLink/tap/status.json`.

![FLLink Tap](docs/fllink-tap.jpg)

Fallback mit `FLLINK_CAPTURE=system`: Windows nimmt per WASAPI-Loopback das Standard-Ausgabegerät auf (dann in FL
„FL Studio ASIO“ wählen), macOS per Core-Audio-Process-Tap nur FL (macOS 14.4+, braucht die Freigabe
„Systemaudioaufnahme“). `FLLINK_AUDIO_DEVICE` wählt stattdessen ein Eingangsgerät, etwa BlackHole.

## Benutzen

```
fllink scan                         Mixer anzeigen
fllink plugins limiter              installierte Effekte suchen
fllink listen 17-25 --solo Vocals   Bereich aufnehmen und messen
fllink listen                       ganzer Song
fllink multitrack 17-25             Master und jede Spur einzeln, mit Überlappungen
fllink notes 17-25 --file song.flp   Noten eines Bereichs zeigen, ohne FL und ohne API-Key
fllink learn                        alle Effekte einmal laden und prüfen (leeres Projekt!)
fllink run mein_skript.py           eigenes Skript, `fl` ist schon da
fllink astra "Vocals sitzen zu weit hinten, Ziel -14 LUFS"
fllink restore start                alles auf den Stand vor Astra
```

Der Key gehört in die Umgebungsvariable `OPENAI_API_KEY`.

```python
v = fl.track("Vocals")
comp = v.add("Fruity Limiter")          # nächster freier Slot
comp.set("Gain", "3 dB")                # sucht die Einstellung, die "3 dB" anzeigt
comp.set("Gain", 0.58)                  # Rohwert 0..1
vorher = fl.listen(bars=(17, 25))       # Takt 17 bis Anfang Takt 25
v.volume(change=-1.5)
fl.ab(vorher, fl.listen(bars=(17, 25))) # beide gleich laut an Astra, plus Messdifferenz
```

## Effekte

Alle Angaben sind optional. Ein Aufruf stellt das letzte Plugin dieser Art auf der Spur ein oder lädt es. `new=True`
lädt ein weiteres, `mix=0..1` ist der Slot-Anteil, `preset="Name"` lädt ein Preset (`fl.presets("Distructor")`).

```python
t.parametric_eq([{"type": "high pass", "freq": 80, "order": 4}, {"freq": 300, "gain": -3, "q": 1.4}])
t.compressor(threshold=-18, ratio=4, attack=10, release=120, gain=2)
t.reverb(decay=1.4, predelay=20, wet=100, dry=0)
t.delay(note="1/8", feedback=35, wet=20)      # oder time=120 für Millisekunden
t.chorus(delay=12, depth=40, stereo=90)
t.stereo_enhancer(width=30)                   # -100 mono bis 100 breit
t.stereo_shaper(cross=-25)                    # negativ breiter, positiv schmaler
t.emphasis(input=4, mode="Versatile", ceiling=-1, true_peak=True)
t.emphasizer(amount=30, input=3)
t.waveshaper(pre=60, wet=30)
t.distructor(preset="...")
t.overdrive(drive=20, output=80)
t.limiter(ceiling=-1); t.soft_clipper(threshold=-3)
```

Was FL nicht annimmt, steht in der Antwort unter `NICHT EINGESTELLT`. Plugins ohne Werteanzeige werden als
`Reglerstellung` gemeldet: Dort sind 50 die Mitte des Knopfs und keine Maßeinheit.

Woher die Parameternamen stammen: Für EQ 2, Compressor, Limiter, Reeverb 2, Delay 3, Soft Clipper und die Breite des
Stereo Enhancers nennt FLStudioMCP Namen aus einem laufenden FL 26.1. Einzelne Regler darin und alle übrigen Plugins
folgen dem FL-Handbuch und sind ungeprüft. `fllink learn` zeigt, was bei dir passt, und schreibt `~/FLLink/effekte.json`.

## Namen, Farben, Noten, Playlist

```python
fl.track("Insert 5").rename("Lead Vox").color("#ff8800")      # ebenso fl.channel, fl.pattern, fl.playlist_track
fl.channel("Kick").to_mixer("Drums")
p = fl.pattern("Vers", create=True); p.length(bars=4)
p.steps("Kick", "x...x...x...x...")                           # Step-Sequencer
alt = p.write("Piano", [("C5", 0, 1), ("E5", 1, 1, 0.7)])     # Tonhöhe, Start, Länge, Velocity in Schlägen
p.write("Piano", alt["before"])                               # rückgängig
fl.marker(17, "Drop"); fl.select((17, 25)); fl.play(17); fl.stop()
```

Noten brauchen ein Piano-Roll-Skript. Beim ersten Mal in jeder FL-Sitzung startest du es selbst: Piano Roll >
Werkzeugmenü > Scripts > `FLLinkNotes`. Danach drückt FLLink das Kürzel „letztes Skript wiederholen“ (Strg+Alt+Y, Mac
Cmd+Opt+Y). Startest du zwischendurch ein anderes Piano-Roll-Skript, starte danach einmal `FLLinkNotes`, sonst
wiederholt das Kürzel das andere. Auf dem Mac braucht das Terminal die Freigabe „Bedienungshilfen“.

## Messwerte

Jede Aufnahme kommt fertig gemessen, Astra muss nichts selbst erfassen:

| Wert | Quelle |
| --- | --- |
| Spitzenpegel, typischer Pegel, Aktivität, Links-rechts-Abstand und lautester Takt je Mixer-Spur | Anzeigen aus FL, alle Spuren in einem Durchlauf |
| LUFS, kurzzeitige LUFS, True Peak, sieben Frequenzbänder, Stereobreite | von FLLink aus der Aufnahme berechnet |

FL gibt Skripten nur Spitzenpegel heraus, keine LUFS, kein Spektrum und keine Gain Reduction. FLLink liest die Anzeigen
etwa siebenmal pro Sekunde, sehr kurze Spitzen können also fehlen. Für den Ausgang zählt deshalb der True Peak.

## Master plus Einzelspuren

```python
m = fl.multitrack((17, 25))                              # Master und alle Instrumente, Astra hört alles
m = fl.multitrack((17, 25), tracks=["Kick", "Bass"])     # nur diese Spuren aufnehmen
m = fl.multitrack((17, 25), hear=["Kick", "Bass"])       # alles messen, nur diese senden
m = fl.multitrack((17, 25), folder="C:/Export")          # Dateien aus FLs Export statt Abspielen
print(m)                                                 # Pegel, Bänder, Stereo, Überlappungen
```

- Mit `one_pass=True` nimmt FLLink Master und alle Spuren in **einem** Durchlauf auf. Dafür lädt es FLLink Tap einmal in
  den letzten Slot jeder aufgenommenen Spur (bleibt dort, reicht den Ton durch). Die Einzelspuren kommen nach den
  Effekten der Spur, mit ihrem Fader skaliert, ohne Panorama.
- Ohne `folder` und ohne `one_pass` spielt FL den Bereich einmal für den Master und einmal je Spur ab. 16 Spuren mit 8 Takten bei 120 BPM
  dauern gut 4 Minuten. Spuren, die im Bereich schweigen, werden übersprungen.
- Mit `folder`: in FL als WAV exportieren und „Split mixer tracks“ einschalten, Master mit exportieren. Das geht schneller
  als Echtzeit und taugt für den ganzen Song. Nach jeder Änderung ist ein neuer Export nötig.
- Einzelspuren enthalten ihre eigenen Effekte und ihren Hall-Anteil, aber nicht die Effekte des Masters.
- `overlaps` nennt Spurpaare, die in einer Oktave gleichzeitig je mindestens ein Viertel der Energie haben. Das ist ein
  Hinweis, kein Fehler.

## Noten für Astra

`fl.multitrack(...)` schickt die Noten des Bereichs als Text mit, nach Channel getrennt und mit Mixer-Spur. `fl.notes((17, 25))`
liefert nur die Noten.

- Quelle ist die gespeicherte Projektdatei. FLLink sucht sie im Ordner `FL Studio/Projects` nach dem Namen im Fenstertitel.
  Liegt sie woanders, hilft `notes="C:/Songs/song.flp"` oder die Umgebungsvariable `FLLINK_PROJECT`.
- Vorher speichern: Ungespeicherte Änderungen fehlen. FLLink weist dann darauf hin.
- Auch ein MIDI-Export geht: `notes="song.mid"`.
- Die Datei wird nur gelesen. Es zählt das erste Arrangement. Stummgeschaltete Clips erkennt FLLink nicht, sie stehen mit in der Liste.
- Wird keine Datei gefunden, läuft alles ohne Noten weiter.

## Sicherheit

- In FL laufen nur freigegebene API-Aufrufe, kein gesendeter Code.
- Astras Python läuft mit deinen Benutzerrechten auf deinem Rechner, ohne Sandbox. Deshalb zeigt FLLink jeden
  Codeblock und fragt nach. `--auto` schaltet das ab.
- Aufnahmen gehen zu OpenAI und werden am Ende der Sitzung dort gelöscht. Lokal bleiben sie in `~/FLLink`.

## Grenzen

- Plugins lassen sich per Skript nicht entfernen oder umsortieren. `restore` stellt neue Plugins auf Mix 0.
- Pattern-Clips lassen sich per Skript nicht in die Playlist legen, verschieben oder löschen. Das machst du von Hand.
- Die Kurve des WaveShapers und die Module des Distructors kommen nur über Presets.
- `restore` stellt auch Namen und Farben zurück, aber keine Noten und keine Marker.
- Den Sidechain-Eingang eines Kompressors wählst du im Plugin-Fenster.
- Instrumente lassen sich nicht laden, nur Effekte.
- `set("Name", "-18 dB")` braucht ein Plugin, das seine Werte anzeigt. Sonst Rohwerte 0..1 verwenden. Beim Suchen
  springt der Regler kurz hin und her.
- Ein Bereich wird mit dem aktuellen Tempo berechnet. Bei Tempowechseln im Song stimmt seine Länge nicht.
- Aufgenommen wird in Echtzeit.

## MCP

`fllink mcp` startet einen MCP-Server über stdio. Er bietet bewusst nur ein Tool, `run_python`, damit das Modell viele
Schritte in einem Snippet erledigt, statt Dutzende Einzeltools aufzurufen. Dazu kommen:

- Ressourcen `fllink://docs/api` (alle Befehle und Arbeitsweise), `fllink://docs/effects`, live `fllink://project/mixer`
  und `fllink://project/plugins`
- Prompt `mix`

Einbinden in Claude Code: `claude mcp add fllink -- <Pfad zur venv>/bin/fllink mcp`. Aufnahmen kommen als Messwerte und
WAV-Pfad zurück; mit `FLLINK_MCP_AUDIO=1` hängt der Server das Audio zusätzlich an. Das Python läuft mit deinen
Benutzerrechten; die Freigabe pro Aufruf übernimmt der MCP-Client.

## Umgebungsvariablen

`FLLINK_CAPTURE` (`system` für Loopback statt Plugin), `FLLINK_MIDI_PORT`, `FLLINK_AUDIO_DEVICE`, `FLLINK_EXCHANGE`
(Austauschordner, Standard: der Skriptordner, denn FLs Python öffnet nur dort Dateien), `FLLINK_VST3_DIR`, `FLLINK_USER_DATA` (Ordner Image-Line), `FLLINK_FL_DIR` (FLs
Installationsordner), `FLLINK_SESSION` (Aufnahmen und Snapshots).

## Tests

`pip install pytest` und dann `PYTHONPATH=.:tests pytest tests`, unter Windows `$env:PYTHONPATH=".;tests"; pytest tests`.

## Herkunft

Eigener Code. Als Vorlage dienten [FLStudioMCP](https://github.com/geezoria/FLStudioMCP) und
[fl-bridge-mcp](https://github.com/MadBlast0/Fl-Studio-MCP) (beide MIT): die Idee mit Datei plus MIDI-Signal, das Laden
von Effekten über `ui.launchAudioEditor` und die gemessenen
Kennlinien für Fader, Mixer-EQ, EQ 2 und Delay 3.
Das Format der Projektdatei stammt aus FLStudioMCP, [flpkit](https://pypi.org/project/flpkit/) (MIT) und PyFLP. Noten, Clips und
Namen stimmen bei sechs Beispielprojekten aus FL 20 bis 26.1 mit flpkit überein.
