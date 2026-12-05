# Lyric Video Maker

Audio + LRC lyrics + GIF/MP4/PNG/JPG background → karaoke-style MP4 (FFmpeg + ASS `\kf` fill).

## Run
```
pip install -r requirements.txt
python main.py
```
FFmpeg: put `ffmpeg.exe` in `bin\` next to the app, or have `ffmpeg` on PATH.

## Build single .exe
Put `ffmpeg.exe` in `bin\` (it gets embedded), then run `build.bat` → `dist\LyricVideoMaker.exe`.

## Test
`python -m unittest discover -s tests` (uses `samples/sample.lrc`)

## Notes
- Encoder: Auto uses NVIDIA NVENC when a 1-second test encode passes at startup, else CPU (libx264).
- Theme is a custom dark QSS (pyqtdarktheme doesn't support current Python/PySide6); icons via qtawesome.
- Window size, folders and style settings are remembered (QSettings).
- Custom presets are saved as JSON in `%APPDATA%\LyricVideoMaker\presets`.
- Preview shows the real background frame at the chosen time (looped GIF/video position) and refreshes 500 ms after changes.
- `[offset:+N]` (ms) makes lyrics appear N ms earlier, per the LRC spec.
