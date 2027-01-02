---
title: Comparing the mix with a reference song
order: 65
keywords: reference referenzsong vergleich compare tonal balance klangbalance vorbild commercial track
---
Use a finished song as a measured point of comparison, not as a target to copy band by band.

### Diagnose
Ask the user for a reference in the same genre with a similar arrangement, best as WAV or FLAC. Run `r = fl.compare_reference("ref.wav", bars=(49, 57))` on the fullest section; FLLink takes the reference's loudest passage of the same length. For a verse or a break name the matching passage: `at=(30, 46)` in seconds. Differences are mix minus reference at equal loudness. Start with `r["deviations"]`: these lie outside what the reference does between its own passages. `third_octaves_difference_db` shows where in a band.

### Act and listen
Find the cause before touching the master: `fl.multitrack` on the same bars shows which track carries the band. Correct there with small moves, then compare the same bars again with the same `at`. A second reference shows which deviations are only the taste of the first; pass the recording as `mix=clip` to save a playback. Listen to both clips, they come back at equal loudness.

### Pitfalls
A mix before mastering has a higher peak-to-loudness value than a mastered song; that alone is no fault. Bass differences often come from key and arrangement, not from EQ. A lossy reference holds nothing above its cutoff; `notes` says so. Do not match the spectrum with one EQ on the master.
