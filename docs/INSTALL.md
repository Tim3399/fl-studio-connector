# Installing FLLink from a release package

Each release on GitHub has one package per system: `FLLink-<version>-macOS.zip` (Apple Silicon and Intel) and
`FLLink-<version>-Windows.zip` (64-bit). Each holds the Python package, the recording plug-in FLLink Tap (VST3) and
this guide. Requirements: Python 3.11 or newer, FL Studio 2025 or newer.

1. Unzip the package and open a terminal in its folder.
2. `pip install fllink-<version>-py3-none-any.whl`
3. `fllink install` puts the controller script into FL's settings folder.
4. `fllink install-plugin --bundle FLLinkTap.vst3` installs the plug-in. macOS: into your user plug-in folder, no
   admin rights. Windows: FL finds VST3 only in `C:\Program Files\Common Files\VST3`, so a small loader goes there
   once (Windows asks once for admin rights) and FLLink Tap itself into `%USERPROFILE%\FLLink\tap\core`. Later
   updates go only there, without admin rights; FL uses a new one from its next start.
5. Create the MIDI port `FLLink` (Windows: loopMIDI; Mac: IAC Driver, see the README), restart FL, then
   - Options > MIDI settings: input `FLLink`, controller type `FLLink`, Enable,
   - Options > Manage plugins > Find plugins.
6. `fllink doctor` checks the connection, the plug-in and recording.

macOS: the plug-in is signed ad hoc, not by an Apple developer id. If FL does not list it after the scan, remove the
download flag once: `xattr -dr com.apple.quarantine ~/Library/Audio/Plug-Ins/VST3/FLLinkTap.vst3`
