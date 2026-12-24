"""Gemeinsame Teile von Host und Gast: Netzprotokoll, Layouts, GStreamer-Helfer."""

from __future__ import annotations

import os
import secrets
import shlex
import shutil
import struct
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "kb2pad"))

from core import BUTTONS, NEUTRAL, PadState  # noqa: E402,F401

DEFAULT_CONFIG = ROOT / "kb2pad" / "config.toml"
USER_CONFIG = (Path(os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
               / "splitplay" / "tasten.toml")


def config_path() -> Path:
    """Eigene Tastenbelegung (im Fenster eingestellt), sonst die mitgelieferte."""
    return USER_CONFIG if USER_CONFIG.exists() else DEFAULT_CONFIG


DEFAULT_PORT = 47800          # UDP: Controller-Eingaben der Gaeste
# Video fuer Slot N:  SRT auf DEFAULT_PORT + N  (also 47801..47804)

# ---------------------------------------------------------------- Netzprotokoll
# Version 2: jedes Controller-Paket traegt das geheime Gast-Kennwort aus dem Beitritt. Der Host prueft
# es statt der Absender-IP - ueber den Tunnel kommen alle Gaeste von 127.0.0.1.
MAGIC = b"SPL2"
_FMT = struct.Struct("<4sBQIHBBhhhh")  # magic, slot, token, seq, buttons, lt, rt, lx, ly, rx, ry
PACKET_SIZE = _FMT.size


def _f2i(v: float) -> int:
    return max(-32767, min(32767, int(round(v * 32767))))


OVERVIEW_BIT = 1 << 15   # im Knopf-Feld: "Spieler will das ganze Bild sehen" (15 Knoepfe belegen Bit 0-14)


def pack_state(slot: int, token: int, seq: int, s: PadState, overview: bool = False) -> bytes:
    mask = OVERVIEW_BIT if overview else 0
    for i, b in enumerate(BUTTONS):
        if b in s.buttons:
            mask |= 1 << i
    return _FMT.pack(MAGIC, slot, token, seq & 0xFFFFFFFF, mask, int(s.lt * 255), int(s.rt * 255),
                     _f2i(s.lx), _f2i(s.ly), _f2i(s.rx), _f2i(s.ry))


def unpack_state(data: bytes) -> tuple[int, int, int, PadState, bool] | None:
    """-> (slot, token, seq, Zustand, Uebersicht)"""
    if len(data) != PACKET_SIZE:
        return None
    magic, slot, token, seq, mask, lt, rt, lx, ly, rx, ry = _FMT.unpack(data)
    if magic != MAGIC:
        return None
    buttons = frozenset(b for i, b in enumerate(BUTTONS) if mask & (1 << i))
    return slot, token, seq, PadState(buttons=buttons, lt=lt / 255, rt=rt / 255,
                                      lx=lx / 32767, ly=ly / 32767, rx=rx / 32767, ry=ry / 32767), \
        bool(mask & OVERVIEW_BIT)


# Beitreten: Gast -> Host  b"SPJ2" + gewuenschter Slot (0 = egal) + geheimes Gast-Kennwort (64 Bit, zufaellig)
#            Host -> Gast  b"SPA2" + Slot + SRT-Port + SRT-Passwort   bzw.  b"SPLF" (voll)
# Aeltere Gaeste (b"SPLJ") bekommen b"SPLV" zurueck: Versionen passen nicht zusammen.
_JOIN = struct.Struct("<4sBQ")
SRT_PASS_LEN = 32
_ACCEPT = struct.Struct(f"<4sBH{SRT_PASS_LEN}s")
OLD_JOIN = b"SPLJ"
VERSION_MISMATCH = b"SPLV"


def new_token() -> int:
    return secrets.randbits(64) or 1


def new_srt_passphrase() -> str:
    return secrets.token_hex(SRT_PASS_LEN // 2)        # 32 Zeichen, SRT erlaubt 10-79


def pack_join(wanted_slot: int, token: int) -> bytes:
    return _JOIN.pack(b"SPJ2", wanted_slot, token)


def unpack_join(data: bytes) -> tuple[int, int] | None:
    if len(data) == _JOIN.size and data[:4] == b"SPJ2":
        _, slot, token = _JOIN.unpack(data)
        return slot, token
    return None


# Austreten: Gast -> Host  b"SPX2" + Slot + Gast-Kennwort. Der Platz ist damit sofort wieder frei.
# Aeltere Hosts kennen das Paket nicht und verwerfen es.
def pack_leave(slot: int, token: int) -> bytes:
    return _JOIN.pack(b"SPX2", slot, token)


def unpack_leave(data: bytes) -> tuple[int, int] | None:
    if len(data) == _JOIN.size and data[:4] == b"SPX2":
        _, slot, token = _JOIN.unpack(data)
        return slot, token
    return None


def pack_accept(slot: int, srt_port: int, passphrase: str) -> bytes:
    return _ACCEPT.pack(b"SPA2", slot, srt_port, passphrase.encode("ascii"))


def unpack_accept(data: bytes) -> tuple[int, int, str] | None:
    if len(data) == _ACCEPT.size and data[:4] == b"SPA2":
        _, slot, port, pw = _ACCEPT.unpack(data)
        return slot, port, pw.decode("ascii", "replace")
    return None


FULL = b"SPLF"
END = b"SPLE"      # Host -> Gast: Spiel ist beendet


def video_sink(windowed: bool = False) -> str:
    """Passende Vollbild-Ausgabe fuer die Plattform. SPLITPLAY_SINK ueberschreibt (z.B. 'fakesink' fuer Tests)."""
    if os.environ.get("SPLITPLAY_SINK"):
        return os.environ["SPLITPLAY_SINK"]
    if sys.platform == "win32":
        return f"d3d11videosink fullscreen={'false' if windowed else 'true'} sync=false"
    if os.environ.get("WAYLAND_DISPLAY") and has_element("waylandsink"):
        return f"videoconvert ! waylandsink fullscreen={'false' if windowed else 'true'} sync=false"
    return "videoconvert ! autovideosink sync=false"


def default_layout(players: int) -> str:
    return "2h" if players <= 2 else "4"


# ---------------------------------------------------------------- Layouts
# Name -> (Spalten, Zeilen). Slot 1 = oben links, dann zeilenweise.
LAYOUTS = {
    "2h": (2, 1),   # 2 Spieler nebeneinander (links | rechts)
    "2v": (1, 2),   # 2 Spieler uebereinander (oben / unten)
    "4": (2, 2),    # 3-4 Spieler, Viertel
}


def crop_for(layout: str, slot: int, width: int, height: int) -> dict[str, int]:
    """Pixel-Werte fuer GStreamers videocrop (left/right/top/bottom)."""
    cols, rows = LAYOUTS[layout]
    if not 1 <= slot <= cols * rows:
        raise ValueError(f"Slot {slot} passt nicht ins Layout {layout} ({cols * rows} Plaetze)")
    col, row = (slot - 1) % cols, (slot - 1) // cols
    cw, ch = width // cols, height // rows
    x, y = col * cw, row * ch
    return {"left": x, "right": width - x - cw, "top": y, "bottom": height - y - ch}


# ---------------------------------------------------------------- GStreamer
try:
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import GLib, Gst
    Gst.init(None)
    HAVE_GI = True
except (ImportError, ValueError):
    HAVE_GI = False


def has_element(name: str) -> bool:
    if HAVE_GI:
        return Gst.ElementFactory.find(name) is not None
    exe = shutil.which("gst-inspect-1.0")
    if not exe:
        return False
    return subprocess.run([exe, name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


class Pipeline:
    """Startet eine GStreamer-Pipeline: in-process (PyGObject) oder per gst-launch-1.0."""

    def __init__(self, desc: str, name: str = "pipeline", on_built=None):
        self.desc = desc
        self.on_built = on_built  # wird mit der Gst-Pipeline vor dem Start aufgerufen (nur PyGObject)
        self.name = name
        self.done = threading.Event()
        self.error: str | None = None
        self._proc: subprocess.Popen | None = None
        self._pipe = None

    def start(self) -> None:
        if os.environ.get("SPLITPLAY_DEBUG"):
            print(f"[{self.name}] {self.desc}")
        if HAVE_GI:
            self._pipe = Gst.parse_launch(self.desc)
            if self.on_built:
                self.on_built(self._pipe)
            bus = self._pipe.get_bus()
            threading.Thread(target=self._watch, args=(bus,), daemon=True).start()
            ret = self._pipe.set_state(Gst.State.PLAYING)
            if ret == Gst.StateChangeReturn.FAILURE:
                self.error = "Pipeline konnte nicht gestartet werden"
                self.done.set()
        else:
            exe = shutil.which("gst-launch-1.0")
            if not exe:
                raise SystemExit("Weder PyGObject noch gst-launch-1.0 gefunden. Bitte GStreamer installieren.")
            args = shlex.split(self.desc, posix=(os.name != "nt"))
            self._proc = subprocess.Popen([exe, "-q", *args])
            threading.Thread(target=self._wait_proc, daemon=True).start()

    def _watch(self, bus) -> None:
        while not self.done.is_set():
            msg = bus.timed_pop_filtered(200 * Gst.MSECOND,
                                         Gst.MessageType.ERROR | Gst.MessageType.EOS | Gst.MessageType.WARNING)
            if msg is None:
                continue
            if msg.type == Gst.MessageType.WARNING:
                w, dbg = msg.parse_warning()
                print(f"[{self.name}] Warnung: {w.message}")
                continue
            if msg.type == Gst.MessageType.ERROR:
                err, dbg = msg.parse_error()
                self.error = f"{err.message} ({msg.src.get_name()})"
                if os.environ.get("SPLITPLAY_DEBUG"):
                    self.error += f"\n{dbg}"
            self.done.set()

    def _wait_proc(self) -> None:
        code = self._proc.wait()
        if code:
            self.error = f"gst-launch beendet mit Code {code}"
        self.done.set()

    def stop(self, timeout: float = 3.0) -> None:
        if self._pipe is not None:
            # Abschalten kann haengen, wenn eine Quelle (z.B. PipeWire) tot ist -> mit Zeitlimit
            t = threading.Thread(target=self._pipe.set_state, args=(Gst.State.NULL,), daemon=True)
            t.start()
            t.join(timeout)
            if t.is_alive():
                print(f"[{self.name}] Pipeline reagiert nicht - beende hart")
                self.done.set()
                sys.stdout.flush()
                os._exit(1 if self.error else 0)
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self.done.set()
