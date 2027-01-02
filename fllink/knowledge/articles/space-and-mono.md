---
title: Depth, stereo space and mono compatibility
order: 40
keywords: space depth width stereo mono raum räumlichkeit breite phase reverb hall delay
---
Create contrast in depth and width while keeping the center and low end dependable.

### Diagnose
Inspect `c.stats["stereo"]` and `c.stats["stereo_below_120hz"]`. Listen for a missing bass note or a hollow lead when summed to mono. A single whole-song correlation value can hide a short cancellation.

### Act and listen
Snapshot first. For two overlapping percussion parts, try modest opposite pans and check the groove in mono. Compare a shorter, darker reverb return against a longer one at equal perceived level. Keep the return wet only. Check the center, bass and word endings after each change. Judge panning on the master because one-pass stems omit mixer pan and bus processing.

### Pitfalls
Delay- or phase-based widening can sound impressive in stereo and cancel in mono. Do not widen every source, judge reverb only in solo, or stack new effects without checking slot order: FLLink loads plug-ins into the next free slot and cannot reorder them.
