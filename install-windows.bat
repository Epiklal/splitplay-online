@echo off
rem splitplay - Installation fuer Windows (Mitspieler)
rem Doppelklick genuegt. Mit "install-windows.bat uninstall" wird die Verknuepfung entfernt.
setlocal
chcp 65001 >nul
set "DIR=%~dp0"
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\splitplay.lnk"

if /i "%~1"=="uninstall" (
    del "%LNK%" 2>nul
    echo splitplay-Verknuepfung entfernt.
    pause
    exit /b 0
)

echo === splitplay installieren ===
echo.

rem --- Python
where pythonw >nul 2>nul
if errorlevel 1 (
    echo Python fehlt. Bitte installieren: https://www.python.org/downloads/
    echo Beim Installieren "Add python.exe to PATH" anhaken, danach diese Datei nochmal starten.
    pause
    exit /b 1
)
for /f "delims=" %%p in ('where pythonw') do (set "PYW=%%p" & goto :havepy)
:havepy
echo Python gefunden: %PYW%

rem --- pynput (Tastatur + Maus lesen)
python -c "import pynput" >nul 2>nul
if errorlevel 1 (
    echo Installiere pynput ...
    python -m pip install --user pynput
)

rem --- GStreamer (Bild empfangen)
where gst-launch-1.0 >nul 2>nul
if errorlevel 1 (
    if exist "C:\Program Files\gstreamer\1.0\msvc_x86_64\bin\gst-launch-1.0.exe" (
        echo GStreamer gefunden, aber nicht im PATH - fuege ihn fuer deinen Benutzer hinzu ...
        powershell -NoProfile -Command "$p=[Environment]::GetEnvironmentVariable('Path','User'); $g='C:\Program Files\gstreamer\1.0\msvc_x86_64\bin'; if(-not ($p -split ';' -contains $g)){[Environment]::SetEnvironmentVariable('Path', ($p.TrimEnd(';') + ';' + $g), 'User')}"
    ) else (
        echo.
        echo GStreamer fehlt. Bitte installieren: https://gstreamer.freedesktop.org/download/
        echo   Windows, MSVC 64-bit, "runtime installer", bei der Auswahl "Complete" waehlen.
        echo Danach diese Datei nochmal starten.
        pause
        exit /b 1
    )
)

rem --- Startmenue-Verknuepfung
powershell -NoProfile -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);" ^
  "$s.TargetPath=$env:PYW;" ^
  "$s.Arguments='\"' + $env:DIR + 'splitplay\launcher.py\"';" ^
  "$s.WorkingDirectory=$env:DIR;" ^
  "$s.IconLocation=$env:DIR + 'splitplay\assets\splitplay.ico';" ^
  "$s.Description='Lokale Splitscreen-Spiele online spielen';" ^
  "$s.Save()"

if exist "%LNK%" (
    echo.
    echo Fertig: splitplay steht jetzt im Startmenue.
) else (
    echo Verknuepfung konnte nicht angelegt werden. Starten geht auch mit:
    echo   pythonw "%DIR%splitplay\launcher.py"
)
echo.
pause
