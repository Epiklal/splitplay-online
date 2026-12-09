#!/bin/sh
# splitplay - Installation fuer Linux
#
#   ./install.sh              Startmenue-Eintrag + Befehl "splitplay" anlegen, fehlende Pakete anzeigen
#   ./install.sh --deps       zusaetzlich fehlende Pakete installieren (fragt nach dem sudo-Passwort)
#   ./install.sh --uninstall  Startmenue-Eintrag, Befehl und Icon wieder entfernen
#
# Installiert wird nur fuer deinen Benutzer (~/.local), nichts systemweit ausser den Paketen bei --deps.

set -e
DIR=$(cd "$(dirname "$0")" && pwd)
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICONS="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
BIN="$HOME/.local/bin"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/splitplay"

refresh_menu() {
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS" 2>/dev/null || true
    command -v kbuildsycoca6 >/dev/null 2>&1 && kbuildsycoca6 >/dev/null 2>&1 || true
    command -v kbuildsycoca5 >/dev/null 2>&1 && kbuildsycoca5 >/dev/null 2>&1 || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -q "${ICONS%/256x256/apps}" 2>/dev/null || true
}

if [ "$1" = "--uninstall" ]; then
    rm -f "$APPS/splitplay.desktop" "$ICONS/splitplay.png" "$BIN/splitplay"
    refresh_menu
    echo "splitplay entfernt (Startmenue-Eintrag, Befehl, Icon)."
    if [ -f "$DATA/splitplay-run" ]; then
        echo
        echo "Hinweis: Spiele, die du mit splitplay gestartet hast, haben noch den Eintrag"
        echo "  $DATA/splitplay-run %command%"
        echo "in den Steam-Startoptionen. Vorher entfernen mit:"
        echo "  python3 \"$DIR/splitplay/launcher.py\" remove \"<Spielname>\""
        echo "oder in Steam: Spiel -> Eigenschaften -> Startoptionen leeren."
    fi
    exit 0
fi

# ---------------------------------------------------------------- Pakete pruefen
missing=""
check() {  # check <Beschreibung> <python-Test>
    if ! python3 -c "$2" >/dev/null 2>&1; then missing="$missing $1"; fi
}
command -v python3 >/dev/null 2>&1 || { echo "python3 fehlt - bitte zuerst installieren."; exit 1; }
check gi       "import gi"
check gst      "import gi; gi.require_version('Gst','1.0'); from gi.repository import Gst; Gst.init(None); assert Gst.ElementFactory.find('srtsrc') and Gst.ElementFactory.find('h264parse') and Gst.ElementFactory.find('opusdec')"
check libav    "import gi; gi.require_version('Gst','1.0'); from gi.repository import Gst; Gst.init(None); assert Gst.ElementFactory.find('avdec_h264')"
check pipewire "import gi; gi.require_version('Gst','1.0'); from gi.repository import Gst; Gst.init(None); assert Gst.ElementFactory.find('pipewiresrc')"
check evdev    "import evdev"
check tk       "import tkinter"
command -v gamescope >/dev/null 2>&1 || missing="$missing gamescope"

if [ -n "$missing" ]; then
    if command -v apt-get >/dev/null 2>&1; then
        PM="apt"; PKGS=""
        for m in $missing; do case $m in
            gi) PKGS="$PKGS python3-gi gir1.2-gstreamer-1.0" ;;
            gst) PKGS="$PKGS gstreamer1.0-plugins-good gstreamer1.0-plugins-bad gstreamer1.0-plugins-ugly" ;;
            libav) PKGS="$PKGS gstreamer1.0-libav" ;;
            pipewire) PKGS="$PKGS gstreamer1.0-pipewire" ;;
            evdev) PKGS="$PKGS python3-evdev" ;;
            tk) PKGS="$PKGS python3-tk" ;;
            gamescope) PKGS="$PKGS gamescope" ;;
        esac; done
        CMD="sudo apt install$PKGS"
    elif command -v dnf >/dev/null 2>&1; then
        PM="dnf"; PKGS=""
        for m in $missing; do case $m in
            gi) PKGS="$PKGS python3-gobject" ;;
            gst) PKGS="$PKGS gstreamer1-plugins-good gstreamer1-plugins-bad-free gstreamer1-plugins-ugly-free" ;;
            libav) PKGS="$PKGS gstreamer1-plugin-libav" ;;
            pipewire) PKGS="$PKGS pipewire-gstreamer" ;;
            evdev) PKGS="$PKGS python3-evdev" ;;
            tk) PKGS="$PKGS python3-tkinter" ;;
            gamescope) PKGS="$PKGS gamescope" ;;
        esac; done
        CMD="sudo dnf install$PKGS"
    elif command -v pacman >/dev/null 2>&1; then
        PM="pacman"; PKGS=""
        for m in $missing; do case $m in
            gi) PKGS="$PKGS python-gobject" ;;
            gst) PKGS="$PKGS gst-plugins-good gst-plugins-bad gst-plugins-ugly" ;;
            libav) PKGS="$PKGS gst-libav" ;;
            pipewire) PKGS="$PKGS gst-plugin-pipewire" ;;
            evdev) PKGS="$PKGS python-evdev" ;;
            tk) PKGS="$PKGS tk" ;;
            gamescope) PKGS="$PKGS gamescope" ;;
        esac; done
        CMD="sudo pacman -S --needed$PKGS"
    else
        CMD=""
    fi
    echo "Es fehlt noch:$missing"
    case " $missing " in *" gamescope "*|*" pipewire "*)
        echo "  (gamescope und pipewire braucht nur, wer Spiele hostet. Zum Beitreten reicht der Rest."
        echo "   gamescope auf Debian 13: siehe docs/HANDBUCH.md)";; esac
    if [ -n "$CMD" ]; then
        if [ "$1" = "--deps" ]; then
            echo "Installiere: $CMD"
            $CMD || echo "Installation fehlgeschlagen - bitte von Hand pruefen."
        else
            echo "Installieren mit:"
            echo "  $CMD"
            echo "oder: ./install.sh --deps"
        fi
    fi
    echo
fi

# ---------------------------------------------------------------- Startmenue + Befehl
mkdir -p "$APPS" "$ICONS" "$BIN"
cp "$DIR/splitplay/assets/splitplay.png" "$ICONS/splitplay.png"

cat > "$APPS/splitplay.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=splitplay
GenericName=Splitscreen online spielen
Comment=Lokale Splitscreen-Spiele online spielen - jeder mit eigenem Vollbild
Exec=python3 "$DIR/splitplay/launcher.py"
Path=$DIR
Icon=splitplay
Terminal=false
Categories=Game;
Keywords=splitscreen;steam;multiplayer;koop;coop;
StartupWMClass=Splitplay
EOF
chmod 644 "$APPS/splitplay.desktop"

cat > "$BIN/splitplay" <<EOF
#!/bin/sh
exec python3 "$DIR/splitplay/launcher.py" "\$@"
EOF
chmod 755 "$BIN/splitplay"
refresh_menu

echo "Fertig: splitplay steht im Startmenue (Kategorie Spiele)."
case ":$PATH:" in
    *":$BIN:"*) echo "Im Terminal: splitplay" ;;
    *) echo "Im Terminal: $BIN/splitplay  (oder ~/.local/bin zum PATH hinzufuegen)" ;;
esac

if ! id -nG | tr ' ' '\n' | grep -qx input; then
    echo
    echo "Wichtig: Damit splitplay deine Tastatur als Controller nutzen kann, einmal ausfuehren:"
    echo "  sudo usermod -aG input \$USER"
    echo "und danach ab- und wieder anmelden."
fi
