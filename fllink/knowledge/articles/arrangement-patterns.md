---
title: Arrangement: reuse patterns instead of copying them
order: 75
keywords: arrangement arrangieren arrange pattern patterns reuse wiederverwenden copy kopie kopieren duplicate duplizieren clone clip clips playlist song structure struktur section abschnitt verse chorus hook strophe refrain
---
Build a song from as few patterns as possible: one pattern per distinct musical idea, placed again wherever that idea repeats.

### Diagnose
List the patterns with `fl.project()["patterns"]` and read their notes (`p.read(channel)`) before creating anything. Two patterns that hold the same notes on the same channels are one idea stored twice. Name patterns after their content and section ("Drums Verse", "Bass Chorus"), not after their position ("Pattern 14").

### Act and check
When a part repeats unchanged, place the existing pattern again instead of creating "Verse 2" with the same notes. A change made to that pattern then reaches every place it plays, which is what a repeated chorus needs. Create a new pattern only when the content really differs (a fill, a variation, a new section), and keep the shared part in the original: for example "Drums Chorus" stays, "Drums Chorus Fill" holds only the last bar's variation. Place all clips with one `fl.arrange({track: {pattern: bars}})`: a repeated pattern costs the user one click, however often it plays, while every extra copy of a pattern costs another. After changes, check again that no two patterns hold the same notes and that each name still says what it holds.

### Pitfalls
A duplicated pattern silently drifts: an edit to one copy is missing in the others, and the song sounds different in every chorus. Many near-identical patterns also make every later edit, move and check slower, because FLLink reads and writes per pattern. Keep a separate pattern when the user wants a part to differ on purpose, and say so in its name. FL caps a pattern at 32 bars in FL 26.1: split longer parts into patterns of at most 32 bars and reuse those.
