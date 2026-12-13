@echo off
setlocal
cd /d "%~dp0"
python -m pip install -r requirements.txt || exit /b 1
if not exist "assets\icon.ico" python tools\make_icon.py
set BIN=
if exist "bin\ffmpeg.exe" (set BIN=--add-binary "bin\ffmpeg.exe;bin") else echo WARNING: bin\ffmpeg.exe not found - the exe will fall back to ffmpeg on PATH.
python -m PyInstaller --noconfirm --clean --onefile --windowed --name LyricVideoMaker ^
  --icon "assets\icon.ico" --add-data "assets\icon.ico;assets" --add-data "fonts;fonts" ^
  --copy-metadata keyring --collect-submodules keyring.backends --hidden-import win32ctypes.core ^
  --exclude-module scipy --exclude-module matplotlib --exclude-module tkinter --exclude-module pandas %BIN% main.py || exit /b 1
echo.
echo Built: dist\LyricVideoMaker.exe
