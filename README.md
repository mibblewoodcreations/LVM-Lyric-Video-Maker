# Lyric Video Maker

Audio + LRC lyrics + GIF/MP4/PNG/JPG background → karaoke-style MP4 (FFmpeg + ASS `\kf` fill), with an optional music visualizer.

## Run
```
pip install -r requirements.txt
python main.py
```
FFmpeg: put `ffmpeg.exe` in `bin\` next to the app, or have `ffmpeg` on PATH.

## Build single .exe
Put `ffmpeg.exe` in `bin\` (it gets embedded; the `fonts\` folder is embedded too), then run `build.bat` → `dist\LyricVideoMaker.exe`.

## Test
`python -m unittest discover -s tests` (uses `samples/sample.lrc`)

## Notes
- Encoder: Auto uses NVIDIA NVENC when a 1-second test encode passes at startup, else CPU (libx264).
- Theme is a custom dark QSS (pyqtdarktheme doesn't support current Python/PySide6); icons via qtawesome.
- Window size, folders and style settings are remembered (QSettings).
- Custom presets are saved as JSON in `%APPDATA%\LyricVideoMaker\presets`.
- Preview shows the real background frame at the chosen time (looped GIF/video position) and refreshes 500 ms after changes.
- `[offset:+N]` (ms) makes lyrics appear N ms earlier, per the LRC spec.
- Effects: 4 layouts (Classic Karaoke, Single Line, Stacked, Word Pop), entrance/exit animations, 6 highlight effects,
  gradient fill, text box, and a "Preview 5s clip" button (renders and plays a short MP4, since animations don't show in a still).
- Presets are grouped Classic / Flashy / Custom; saved custom presets store every setting.
- Renders pass a fonts folder to FFmpeg's `ass` filter (`fontsdir`), so bundled fonts never depend on installed Windows fonts.
  FFmpeg's fontsdir isn't recursive, so the app mirrors `fonts\` plus your custom fonts into `%APPDATA%\LyricVideoMaker\fontcache`.
- "Load custom font" copies a .ttf/.otf into `%APPDATA%\LyricVideoMaker\fonts`.

## Font licences
The fonts in `fonts\` come from Google Fonts and are licensed under the SIL Open Font License 1.1 (OFL).
Each font has its own `OFL.txt` next to it. They may be bundled, used and redistributed (including in videos you
publish and in this app's exe) provided the licence files stay with the fonts and the fonts aren't sold on their own.

Anton, Bangers, Bebas Neue, Knewave, Lilita One, Lobster, Monoton, Pacifico, Press Start 2P, Righteous.

Custom fonts you load are your responsibility: check their licence before publishing videos that use them.

## Timing editor
Load audio + an LRC, then **Timing Editor…**. Line start times from the LRC are locked by default (untick *Lock line starts* to
let tapping move them); the editor only sets word times inside each line. **Save timed LRC** writes an enhanced LRC
(`<mm:ss.xx>` per word) as `<name>_timed.lrc` next to the original, never over it, and loads it in the main window.
Progress is autosaved to `%APPDATA%\LyricVideoMaker\sessions` and offered back on reopening.

- **Tap-along:** Space starts the current line (1 s pre-roll), then Space on the start of each highlighted word.
  R redo line, Backspace undo tap, PageUp/PageDown previous/next line, P play back with karaoke highlight, click a line in the list to jump.
  Taps outside the line's window are rejected; taps under 40 ms apart are merged. Speed 0.5x / 0.75x keeps pitch (FFmpeg `atempo` pre-render).
- **Calibration:** *Recalibrate* plays a 100 BPM click for 16 beats; tap Space on each click (first 4 taps ignored, median of the rest).
  The offset is stored in settings, subtracted from every tap, and editable by hand.
- **Waveform:** the selected line plus 0.5 s either side, one marker per word. Drag a marker (it can't cross neighbours or the line
  edges), click a word to play from it, Left/Right nudge 10 ms (Shift 50 ms), mouse wheel zooms (Alt+wheel pans). Orange = estimated by auto-alignment.
- **Auto-alignment (optional):** Settings > Auto-alignment, Replicate (WhisperX). Results load into the editor for review, never straight into the render.

### API key privacy
The key is stored only in Windows Credential Manager (via `keyring`), never in a file, the settings or logs. With no key the app works as before.
Auto-alignment uploads a compressed (mono 64 kbps) copy of the song to Replicate; usage is billed to your own Replicate account.
The WhisperX model version is looked up from Replicate each time it runs, not hardcoded.

## Visualizer
Tick **Visualizer > Enable** to get visuals that react to the music. Lyrics are optional: with no LRC loaded you get music + visuals only.
With it off, rendering works exactly as before.

- **Background:** the usual GIF / MP4 / PNG / JPG, or a solid colour, or a two-colour gradient (vertical, horizontal, diagonal).
- **Logo:** PNG (transparent) or JPG, centre or any corner, size slider. Effects, each with on/off + strength: pulse (scales with a band),
  glow (halo brightens on beats), slow rotation, shake on beats.
- **Frame effects:** zoom pulse, flash on beats (colour), breathing vignette, screen shake, RGB split on beats, colour tint shift, border glow.
  Each band-driven effect has a "Driven by" choice: Bass / Mids / Highs / Overall. Flash, RGB split and logo shake follow beat onsets.
- **Shapes:** spectrum bars (bottom or top, optional mirrored), spectrum ring around the logo (or screen centre), waveform line,
  particle bursts on beats. Per shape: colour or gradient, opacity, size/height, count, position.
- **Controls:** global *Sensitivity* (scales every effect) and *Smoothing* (fast attack, smooth release).
- **Presets:** 8 built-in (Club Pulse, Chill Glow, Neon Ring, Retro Bars, Minimal Logo, Bass Shake, Dreamy, Particle Burst).
  The disk icon saves your own to `%APPDATA%\LyricVideoMaker\vizpresets`. A preset never changes your logo file or the on/off switch.
- **Preview:** the still preview shows the visuals (and lyrics, if loaded) at the scrubber position; *Preview 5s clip* includes them with audio.

How it works: FFmpeg decodes the song to mono 22.05 kHz PCM; numpy computes, per video frame (30 fps), loudness, bass (20-150 Hz),
mids (150-2000 Hz), highs (2-8 kHz), a 96-band spectrum, a waveform slice and beat onsets (spectral flux + peak picking).
The analysis is cached per audio file (path + size + mtime) in `%APPDATA%\LyricVideoMaker\analysis`, so re-renders and previews skip it.
Sensitivity and smoothing are applied afterwards, so changing them never re-analyses.
Frames are composed one at a time with Pillow and piped as raw RGB into FFmpeg, which adds the audio, burns the lyrics ASS on top and
encodes (Auto / NVENC / CPU as usual). Memory stays flat (a 5-minute song analyses in under 100 MB, one frame in flight at render time).
Expect roughly 2x real time at 1080p with many effects on (about 10 min for a 5-minute song); fewer effects render faster.
Cancel stops both FFmpeg processes immediately.

Tests: `tests/test_visualizer.py` covers band energy, beat detection on a synthetic click track, smoothing, caching, frame-to-time
mapping, presets, and renders a 3-second clip end to end (skipped if FFmpeg is missing).
