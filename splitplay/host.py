#!/usr/bin/env python3
"""splitplay host - nimmt das (vergroesserte) Spielbild auf, schneidet es pro Spieler zu
und streamt jedem Gast nur seinen eigenen Ausschnitt. Empfaengt die Controller der Gaeste.
Der Host spielt selbst als Spieler 1 mit (eigenes Vollbild-Viertel + kb2pad).

Beispiel (4 Spieler, Spiel laeuft unsichtbar in gamescope mit 3840x2160):
    python3 splitplay/host.py --players 4
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from common import (DEFAULT_PORT, config_path, END, FULL, HAVE_GI, LAYOUTS, NEUTRAL, OLD_JOIN, ROOT,
                    VERSION_MISMATCH, Pipeline, crop_for, default_layout, has_element, new_srt_passphrase,
                    pack_accept, unpack_join, unpack_leave, unpack_state, video_sink)

IS_WIN = sys.platform == "win32"


# ---------------------------------------------------------------- Encoder / Quellen
def pick_encoder(choice: str) -> str:
    # NVENC zuerst: im Test 340 fps (GTX 750 Ti) gegen 18-40 fps mit VAAPI auf einer RX 570
    order = {"auto": ["nvenc", "qsv", "va", "mf", "x264"], }.get(choice, [choice])
    elements = {"va": "vah264enc", "nvenc": "nvh264enc", "qsv": "qsvh264enc", "mf": "mfh264enc", "x264": "x264enc"}
    for enc in order:
        if has_element(elements[enc]):
            return enc
    raise SystemExit(f"Kein H.264-Encoder gefunden (probiert: {', '.join(order)})")


def encoder_chain(enc: str, bitrate: int, fps: int) -> str:
    gop = fps * 2
    if enc == "va":
        return (f"vapostproc ! video/x-raw(memory:VAMemory),format=NV12 ! "
                f"vah264enc bitrate={bitrate} key-int-max={gop} rate-control=cbr target-usage=7 b-frames=0")
    if enc == "nvenc":
        # NVENC nimmt BGRx direkt -> keine Farbumwandlung auf der CPU
        return f"nvh264enc bitrate={bitrate} gop-size={gop} rc-mode=cbr preset=low-latency-hq zerolatency=true bframes=0"
    if enc == "qsv":
        return (f"videoconvert ! video/x-raw,format=NV12 ! "
                f"qsvh264enc bitrate={bitrate} gop-size={gop} rate-control=cbr target-usage=7 low-latency=true")
    if enc == "mf":
        return (f"videoconvert ! video/x-raw,format=NV12 ! "
                f"mfh264enc bitrate={bitrate} gop-size={gop} rc-mode=cbr low-latency=true bframes=0")
    return (f"videoconvert ! video/x-raw,format=I420 ! "
            f"x264enc tune=zerolatency speed-preset=ultrafast bitrate={bitrate} key-int-max={gop}")


def default_audio_source() -> str | None:
    if IS_WIN:
        return "wasapi2src loopback=true low-latency=true"
    try:
        sink = subprocess.run(["pactl", "get-default-sink"], capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        sink = ""
    if not sink:
        return None
    return f'pulsesrc device="{sink}.monitor" do-timestamp=true buffer-time=20000 latency-time=10000'


def find_pipewire_node(name: str) -> bool:
    """True, wenn ein PipeWire-Node mit diesem Namen existiert (z.B. 'gamescope')."""
    try:
        out = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    try:
        return any(o.get("type") == "PipeWire:Interface:Node" and o.get("info", {}).get("props", {}).get("node.name") == name
                   for o in json.loads(out or "[]"))
    except (ValueError, AttributeError):
        # pw-dump (z.B. PipeWire 1.4.2) gibt bei manchen Geraeten ungueltiges JSON aus
        # (namenlose Parameter "[ ],") - dann direkt im Text nach dem Namen suchen.
        return re.search(r'"node\.name":\s*' + re.escape(json.dumps(name)), out or "") is not None


def test_source(w: int, h: int, fps: int, layout: str) -> str:
    """Testbild: jeder Slot bekommt ein anderes Muster + Slot-Nummer + Uhrzeit."""
    cols, rows = LAYOUTS[layout]
    cw, ch = w // cols, h // rows
    patterns = ["ball", "smpte", "circular", "pinwheel"]
    caps = f"video/x-raw,format=BGRx,width={cw},height={ch},framerate={fps}/1"
    pads, srcs = [], []
    for i in range(cols * rows):
        x, y = (i % cols) * cw, (i // cols) * ch
        pads.append(f"sink_{i}::xpos={x} sink_{i}::ypos={y}")
        srcs.append(f"videotestsrc is-live=true pattern={patterns[i % 4]} ! {caps} ! "
                    f'timeoverlay text="SPIELER {i + 1}  " font-desc="Sans Bold 48" ! comp.sink_{i}')
    return (" ".join(srcs) + f" compositor name=comp {' '.join(pads)} ! "
            f"video/x-raw,format=BGRx,width={w},height={h},framerate={fps}/1")


# ---------------------------------------------------------------- Eingaben der Gaeste
class InputServer(threading.Thread):
    """Lobby + Eingaben: vergibt freie Plaetze an Gaeste und setzt ihre Pakete in virtuelle Controller um."""

    TIMEOUT = 3.0        # so lange ohne Pakete -> Controller neutral
    RELEASE = 30.0       # so lange ohne Pakete -> Platz wird wieder frei
    PAD_RETRY = 10.0     # Controller liess sich nicht anlegen -> so lange bis zum naechsten Versuch

    def __init__(self, port: int, guest_slots: list[int], srt_pass: dict[int, str], on_overview=None):
        super().__init__(daemon=True)
        self.on_overview = on_overview      # Funktion(slot, an) bei F9 eines Gasts
        self.overview: dict[int, bool] = {}
        self.port = port
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", port))
        self.sock.settimeout(0.5)
        self.guest_slots = guest_slots
        self.srt_pass = srt_pass             # slot -> SRT-Passwort, bekommt nur der Gast auf diesem Platz
        self.clients: dict[int, dict] = {}   # slot -> {"token", "addr", "seen"}
        self.pads: dict[int, dict] = {}
        self.pad_failed: dict[int, float] = {}   # slot -> Zeitpunkt des letzten Fehlversuchs

    def _make_writer(self):
        if IS_WIN:
            from backend_windows import PadWriter
            return PadWriter()
        from backend_linux import PadWriter, create_pad
        return PadWriter(create_pad())

    def _assign(self, wanted: int, token: int, addr, now: float) -> int | None:
        for slot, c in self.clients.items():
            if c["token"] == token:      # derselbe Gast fragt erneut (Paket verloren / Neustart)
                c["addr"], c["seen"] = addr, now
                return slot
        free = [s for s in self.guest_slots if s not in self.clients]
        if not free:
            return None
        slot = wanted if wanted in free else free[0]
        self.clients[slot] = {"token": token, "addr": addr, "seen": now}
        print(f"[host] Spieler {slot} tritt bei ({addr[0]}) - Video auf SRT-Port {self.port + slot}")
        return slot

    def _pad(self, slot: int, now: float) -> dict | None:
        """Virtuellen Controller fuer den Platz holen oder anlegen. None, wenn das (gerade) nicht geht."""
        pad = self.pads.get(slot)
        if pad is not None:
            return pad
        if now - self.pad_failed.get(slot, -self.PAD_RETRY) < self.PAD_RETRY:
            return None
        try:
            writer = self._make_writer()
        except Exception as e:       # z.B. keine Rechte auf /dev/uinput
            self.pad_failed[slot] = now
            hint = "" if IS_WIN else (" - fehlen Rechte auf /dev/uinput? Abhilfe: sudo usermod -aG input $USER, "
                                      "dann ab- und wieder anmelden")
            hint += f" (neuer Versuch in {self.PAD_RETRY:.0f} s)"
            print(f"[host] FEHLER: Controller fuer Spieler {slot} laesst sich nicht anlegen: {e}{hint}", flush=True)
            return None
        self.pad_failed.pop(slot, None)
        print(f"[host] Controller fuer Spieler {slot} erstellt")
        pad = self.pads[slot] = {"writer": writer, "seq": -1, "seen": 0, "active": False}
        return pad

    def run(self) -> None:
        while True:
            try:
                self._step()
            except Exception as e:           # die Lobby darf nie still sterben
                print(f"[host] Fehler in der Lobby: {type(e).__name__}: {e}", flush=True)
                time.sleep(0.5)

    def _step(self) -> None:
        try:
            data, addr = self.sock.recvfrom(256)
        except socket.timeout:
            data = None
        except OSError:
            return
        now = time.monotonic()
        if data:
            self._packet(data, addr, now)
        self._expire(now)

    def _packet(self, data: bytes, addr, now: float) -> None:
        if data[:4] == OLD_JOIN:
            self.sock.sendto(VERSION_MISMATCH, addr)
            return
        join = unpack_join(data)
        if join:
            slot = self._assign(join[0], join[1], addr, now)
            self.sock.sendto(pack_accept(slot, self.port + slot, self.srt_pass[slot]) if slot else FULL, addr)
            return
        leave = unpack_leave(data)
        if leave:
            client = self.clients.get(leave[0])
            if client and client["token"] == leave[1]:
                self._release(leave[0])
            return
        parsed = unpack_state(data)
        if parsed:
            slot, token, seq, state, overview = parsed
            client = self.clients.get(slot)
            if client is None or not hmac.compare_digest(client["token"].to_bytes(8, "little"),
                                                         token.to_bytes(8, "little")):
                return  # nicht beigetreten / falsches Kennwort (anderer Gast)
            client["addr"], client["seen"] = addr, now
            pad = self._pad(slot, now)
            if pad is None:
                return
            if not pad["active"]:
                print(f"[host] Spieler {slot} steuert jetzt")
                pad["active"] = True
            # Alte (vertauschte) Pakete verwerfen; nach Neustart des Gasts faengt seq bei 0 an
            if seq > pad["seq"] or seq < 100 or now - pad["seen"] > 1.0:
                pad["seq"] = seq
                pad["writer"].write(state)
                if self.on_overview and overview != self.overview.get(slot, False):
                    self.overview[slot] = overview
                    self.on_overview(slot, overview)
            pad["seen"] = now

    def _expire(self, now: float) -> None:
        for slot, pad in self.pads.items():
            if pad["active"] and now - pad["seen"] > self.TIMEOUT:
                print(f"[host] Spieler {slot}: keine Eingaben mehr - Controller neutral")
                pad["writer"].write(NEUTRAL)
                pad["active"] = False
        for slot in [s for s, c in self.clients.items() if now - c["seen"] > self.RELEASE]:
            self._release(slot)

    def _release(self, slot: int) -> None:
        print(f"[host] Spieler {slot} hat das Spiel verlassen - Platz frei")
        del self.clients[slot]
        pad = self.pads.get(slot)
        if pad and pad["active"]:
            pad["writer"].write(NEUTRAL)
            pad["active"] = False
        if self.on_overview and self.overview.pop(slot, False):
            self.on_overview(slot, False)

    def goodbye(self) -> None:
        """Allen Gaesten sagen, dass das Spiel vorbei ist (mehrfach, UDP kann Pakete verlieren)."""
        for _ in range(3):
            for c in list(self.clients.values()):
                try:
                    self.sock.sendto(END, c["addr"])
                except OSError:
                    pass
            time.sleep(0.05)


# ---------------------------------------------------------------- Pipeline bauen
def build_pipeline(args, source: str, width: int, height: int, enc: str, audio: str | None) -> str:
    # Festes Format vor dem Zuschneiden, sonst scheitert videocrop beim Aushandeln der Groesse
    size_caps = f",width={width},height={height}" if width else ""
    parts = [f"{source} ! videoconvert ! capsfilter name=srccaps caps=video/x-raw,format=BGRx{size_caps} ! "
             f"queue max-size-buffers=1 leaky=downstream ! tee name=vt allow-not-linked=true"]
    if audio:
        parts.append(f"{audio} ! audioconvert ! audioresample ! audio/x-raw,rate=48000,channels=2 ! "
                     f"opusenc bitrate=128000 frame-size=10 audio-type=restricted-lowdelay ! tee name=at allow-not-linked=true")
    cols, rows = LAYOUTS[args.layout]
    # Skalieren nur in der Uebersicht (F9) noetig; mit mehreren Threads schafft 4K -> 1080p sonst keine 60 fps
    scale = f"videoscale method=bilinear n-threads={min(8, os.cpu_count() or 2)} add-borders=true"
    cell = (f" caps=video/x-raw,width={width // cols},height={height // rows},pixel-aspect-ratio=1/1" if width else "")
    for slot in args.serve:
        c = crop_for(args.layout, slot, width, height) if width else {"left": 0, "right": 0, "top": 0, "bottom": 0}
        port = args.port + slot
        parts.append(
            f"vt. ! queue max-size-buffers=1 leaky=downstream ! "
            f"videocrop name=crop{slot} left={c['left']} right={c['right']} top={c['top']} bottom={c['bottom']} ! "
            f"{scale} name=scale{slot} ! capsfilter name=cell{slot}{cell} ! "
            f"{encoder_chain(enc, args.bitrate, args.fps)} ! h264parse name=parse{slot} config-interval=-1 ! queue ! mux{slot}. "
            f"mpegtsmux name=mux{slot} alignment=7 latency=0 ! "
            f'srtsink uri="srt://:{port}?mode=listener" latency={args.srt_latency} '
            f"passphrase={args.srt_pass[slot]} pbkeylen=16 wait-for-connection=false sync=false async=false")
        if audio:
            parts.append(f"at. ! queue max-size-time=100000000 leaky=downstream ! mux{slot}.")
        if width:
            print(f"[host] Spieler {slot}: Ausschnitt {width - c['left'] - c['right']}x{height - c['top'] - c['bottom']}"
                  f" bei ({c['left']},{c['top']}) -> SRT-Port {port}")
    if args.local:
        c = crop_for(args.layout, args.local, width, height) if width else {"left": 0, "right": 0, "top": 0, "bottom": 0}
        parts.append(
            f"vt. ! queue max-size-buffers=1 leaky=downstream ! "
            f"videocrop name=crop{args.local} left={c['left']} right={c['right']} top={c['top']} bottom={c['bottom']} ! "
            f"{scale} ! capsfilter name=cell{args.local}{cell} ! {video_sink(args.windowed)}")
    return " ".join(parts)


def attach_stats(gst_pipe, slots: list[int], interval: float = 5.0) -> None:
    """Gibt regelmaessig aus, wie viele Bilder aufgenommen und pro Spieler kodiert werden."""
    from common import Gst
    counts = {"Quelle": 0}
    def counter(key):
        def cb(_pad, _info):
            counts[key] += 1
            return Gst.PadProbeReturn.OK
        return cb
    gst_pipe.get_by_name("srccaps").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, counter("Quelle"))
    for slot in slots:
        el = gst_pipe.get_by_name(f"parse{slot}")
        if el:
            counts[f"Spieler {slot}"] = 0
            el.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, counter(f"Spieler {slot}"))

    def loop():
        last = dict(counts)
        while True:
            time.sleep(interval)
            now = dict(counts)
            print("[host] fps: " + ", ".join(f"{k} {(now[k] - last[k]) / interval:.0f}" for k in now), flush=True)
            last = now
    threading.Thread(target=loop, daemon=True).start()


class ViewControl:
    """Was jeder Spieler sieht: seinen Ausschnitt oder (F9) das ganze Spielbild, verkleinert auf dieselbe Groesse.
    Der Encoder bekommt immer dieselbe Bildgroesse, nur der Zuschnitt aendert sich."""

    def __init__(self, args, slots: list[int], size: tuple[int, int] | None):
        self.args, self.slots, self.size = args, slots, size
        self.pipe = None
        self.overview: set[int] = set()
        self.lock = threading.Lock()

    def attach(self, gst_pipe) -> None:
        from common import Gst
        self.pipe = gst_pipe
        if self.size:
            return
        # Bildgroesse erst beim Start bekannt (gamescope/Fenster): beim ersten CAPS-Event setzen

        def on_event(_pad, info):
            ev = info.get_event()
            if ev.type == Gst.EventType.CAPS:
                st = ev.parse_caps().get_structure(0)
                ok_w, w = st.get_int("width")
                ok_h, h = st.get_int("height")
                if ok_w and ok_h and (w, h) != self.size:
                    self.size = (w, h)
                    print(f"[host] Bildgroesse erkannt: {w}x{h}")
                    self.apply_all(report=True)
            return Gst.PadProbeReturn.OK
        gst_pipe.get_by_name("srccaps").get_static_pad("src").add_probe(Gst.PadProbeType.EVENT_DOWNSTREAM, on_event)

    def apply_all(self, report: bool = False) -> None:
        with self.lock:
            for slot in self.slots:
                self._apply(slot, report)

    def _apply(self, slot: int, report: bool = False) -> None:
        from common import Gst
        if not self.pipe or not self.size:
            return
        w, h = self.size
        cols, rows = LAYOUTS[self.args.layout]
        caps = Gst.Caps.from_string(f"video/x-raw,width={w // cols},height={h // rows},pixel-aspect-ratio=1/1")
        cell = self.pipe.get_by_name(f"cell{slot}")
        if cell and not cell.get_property("caps").is_equal(caps):
            cell.set_property("caps", caps)
        if slot in self.overview:
            c = {"left": 0, "right": 0, "top": 0, "bottom": 0}
        else:
            c = crop_for(self.args.layout, slot, w, h)
        crop = self.pipe.get_by_name(f"crop{slot}")
        for k, v in c.items():
            crop.set_property(k, v)
        if report:
            where = f"SRT-Port {self.args.port + slot}" if slot in self.args.serve else "lokal"
            print(f"[host] Spieler {slot}: Ausschnitt {w - c['left'] - c['right']}x{h - c['top'] - c['bottom']}"
                  f" bei ({c['left']},{c['top']}) -> {where}")

    def set_overview(self, slot: int, on: bool) -> None:
        with self.lock:
            if on:
                self.overview.add(slot)
            else:
                self.overview.discard(slot)
            self._apply(slot)
        print(f"[host] Spieler {slot}: {'Uebersicht (ganzes Bild)' if on else 'eigenes Bild'}", flush=True)

    def toggle(self, slot: int) -> None:
        self.set_overview(slot, slot not in self.overview)



def main() -> None:
    ap = argparse.ArgumentParser(description="splitplay Host: Spiel zuschneiden und an Mitspieler streamen")
    ap.add_argument("--players", type=int, default=2, choices=[2, 3, 4], help="Anzahl Spieler inkl. Host (Standard: 2)")
    ap.add_argument("--layout", choices=LAYOUTS,
                    help="2h = nebeneinander, 2v = uebereinander, 4 = Viertel (Standard: 2h bei 2 Spielern, sonst 4)")
    ap.add_argument("--no-play", action="store_true", help="Host spielt nicht mit (alle Plaetze fuer Gaeste)")
    ap.add_argument("--source", choices=["auto", "gamescope", "portal", "test", "screen"], default="auto",
                    help="auto = gamescope wenn es laeuft, sonst Fenster auswaehlen (Linux) bzw. Bildschirm (Windows)")
    ap.add_argument("--monitor", type=int, default=0, help="Windows: Monitor-Index fuer --source screen")
    ap.add_argument("--size", help="Groesse des aufgenommenen Bilds erzwingen, z.B. 3840x2160")
    ap.add_argument("--fps", type=int, default=60)
    ap.add_argument("--bitrate", type=int, default=12000, help="kbit/s pro Gast (Standard: 12000)")
    ap.add_argument("--encoder", default="auto", choices=["auto", "va", "nvenc", "qsv", "mf", "x264"])
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--srt-latency", type=int, default=60, help="ms Puffer gegen Paketverluste (Standard: 60)")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--windowed", action="store_true", help="Eigene Ansicht im Fenster statt Vollbild")
    ap.add_argument("--remember", action="store_true",
                    help="Fenster-Auswahl merken (unter KDE bei Fenstern unzuverlaessig, daher aus)")
    ap.add_argument("--stats", action="store_true", help="Alle 5 s Bildraten ausgeben")
    ap.add_argument("-c", "--config", type=Path, default=config_path(), help="Tastenbelegung (Standard: eigene aus dem Fenster, sonst kb2pad/config.toml)")
    ap.add_argument("-d", "--device", action="append", help="Linux: nur dieses Eingabegeraet fuer den Host lesen")
    ap.add_argument("--active", action="store_true", help="Host-Tastatur sofort als Controller nutzen")
    ap.add_argument("--relay", help="Relay-Server (HOST[:PORT]) fuer Beitritts-Codes, z.B. meinserver.de:47850")
    ap.add_argument("--no-direct", action="store_true", help="Mit --relay: alles ueber den Relay (kein Hole Punching)")
    args = ap.parse_args()
    signal.signal(signal.SIGINT, signal.default_int_handler)  # auch wenn im Hintergrund gestartet

    args.layout = args.layout or default_layout(args.players)
    cols, rows = LAYOUTS[args.layout]
    if args.players > cols * rows:
        raise SystemExit(f"Layout {args.layout} hat nur {cols * rows} Plaetze")
    all_slots = list(range(1, args.players + 1))
    args.local = None if args.no_play else 1
    args.serve = [s for s in all_slots if s != args.local]
    # Eigenes SRT-Passwort pro Platz: das Bild eines Spielers sieht nur, wer diesem Platz beigetreten ist
    args.srt_pass = {s: new_srt_passphrase() for s in args.serve}
    if not IS_WIN and not os.access("/dev/uinput", os.W_OK):
        print("[host] WARNUNG: keine Schreibrechte auf /dev/uinput - Mitspieler koennen nicht steuern. "
              "Abhilfe: sudo usermod -aG input $USER, dann ab- und wieder anmelden.", flush=True)

    width = height = None
    if args.size:
        width, height = map(int, args.size.lower().split("x"))

    if args.source == "auto":
        if IS_WIN:
            args.source = "screen"
        elif find_pipewire_node("gamescope"):
            args.source = "gamescope"
        else:
            args.source = "portal"

    keep_alive = []
    if args.source == "test":
        if not width:
            width, height = 1920 * cols, 1080 * rows
        source = test_source(width, height, args.fps, args.layout)
    elif args.source == "gamescope":
        if not find_pipewire_node("gamescope"):
            print("[host] Warte auf gamescope - Spiel in Steam starten (Startoptionen siehe README) ...")
            try:
                while not find_pipewire_node("gamescope"):
                    time.sleep(1)
            except KeyboardInterrupt:
                raise SystemExit(0)
        print("[host] Quelle: gamescope (Spiel laeuft unsichtbar)")
        source = (f"pipewiresrc target-object=gamescope do-timestamp=true keepalive-time=1000 always-copy=true ! "
                  f"video/x-raw ! videorate drop-only=true ! video/x-raw,framerate={args.fps}/1")
    elif args.source == "portal":
        if IS_WIN or not HAVE_GI:
            raise SystemExit("--source portal braucht Linux mit PyGObject. Unter Windows: --source screen")
        from portal import ScreenCast
        print("[host] Bitte im Dialog das Spielfenster auswaehlen ...")
        sc = ScreenCast()
        fd, node, size = sc.start(remember=args.remember)
        keep_alive.append(sc)
        if not width and size:
            width, height = size
        source = (f"pipewiresrc fd={fd} path={node} do-timestamp=true keepalive-time=1000 always-copy=true ! "
                  f"video/x-raw ! videorate drop-only=true ! video/x-raw,framerate={args.fps}/1")
    else:
        if not width:
            raise SystemExit("--source screen braucht --size BREITExHOEHE")
        source = f"d3d11screencapturesrc monitor-index={args.monitor} show-cursor=false ! d3d11download ! video/x-raw"

    enc = pick_encoder(args.encoder)
    audio = None if args.no_audio else default_audio_source()
    print(f"[host] {args.players} Spieler, Layout {args.layout}, Encoder {enc}, Ton {'an' if audio else 'aus'}")

    slots = all_slots if args.local else args.serve
    view = ViewControl(args, slots, (width, height) if width else None)
    try:
        server = InputServer(args.port, args.serve, args.srt_pass, on_overview=view.set_overview)
    except OSError as e:
        raise SystemExit(f"[host] UDP-Port {args.port} laesst sich nicht oeffnen ({e}). Laeuft splitplay schon?")
    server.start()
    print(f"[host] Mitspieler koennen beitreten:  python3 splitplay/guest.py <DEINE-IP>   (UDP-Port {args.port})")
    tunnel = None
    if args.relay:
        from tunnel import TunnelHost, parse_relay
        try:
            tunnel = TunnelHost(parse_relay(args.relay), args.port, direct=not args.no_direct,
                                log=lambda m: print(m.replace("[tunnel]", "[host]"), flush=True))
            tunnel.start()
            if tunnel.code_ready.wait(8):      # den Code selbst meldet der Tunnel
                print(f"[host] Mitspieler geben den Code ein (Relay {args.relay})", flush=True)
            else:
                print(f"[host] Relay {args.relay} antwortet nicht - Beitritt nur per IP moeglich", flush=True)
        except (OSError, ValueError) as e:
            print(f"[host] Relay {args.relay} nicht erreichbar ({e}) - Beitritt nur per IP moeglich", flush=True)

    def on_built(gst_pipe):
        view.attach(gst_pipe)
        if args.stats:
            attach_stats(gst_pipe, args.serve)
    pipe = Pipeline(build_pipeline(args, source, width, height, enc, audio), "host", on_built=on_built)
    pipe.start()

    def watch_pipe():
        pipe.done.wait()
        if pipe.error:
            print(f"[host] Fehler: {pipe.error}")
        os.kill(os.getpid(), signal.SIGINT)
    threading.Thread(target=watch_pipe, daemon=True).start()

    if args.source == "gamescope":
        def watch_gamescope():
            # pipewiresrc meldet keinen Fehler, wenn gamescope verschwindet - selbst nachsehen
            misses = 0
            while not pipe.done.is_set():
                time.sleep(2)
                misses = 0 if find_pipewire_node("gamescope") else misses + 1
                if misses >= 2:
                    print("[host] gamescope ist weg (Spiel beendet) - Host wird beendet")
                    os.kill(os.getpid(), signal.SIGINT)
                    return
        threading.Thread(target=watch_gamescope, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: os.kill(os.getpid(), signal.SIGINT))
    print("[host] Laeuft. Strg+C zum Beenden.")

    try:
        if args.local:
            from core import Config
            cfg = Config.load(args.config)
            if args.active:
                cfg.start_active = True
            backend = __import__("backend_windows" if IS_WIN else "backend_linux")
            print("[host] Du bist Spieler 1 - F8 schaltet deine Tastatur auf Controller, F9 zeigt das ganze Spielbild")
            try:
                backend.run(cfg, args.device, on_special=lambda _n: view.toggle(args.local))   # blockiert bis Strg+C
            except SystemExit as e:
                print(f"[host] {e}")
                print("[host] Du kannst so nicht mitspielen, die Gaeste schon. Linux: "
                      "sudo usermod -aG input $USER  und danach ab- und wieder anmelden.")
                while not pipe.done.wait(0.5):
                    pass
        else:
            while not pipe.done.wait(0.5):
                pass
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)   # beim Aufraeumen nicht nochmal unterbrechen
        server.goodbye()
        pipe.stop()
        for pad in server.pads.values():
            pad["writer"].write(NEUTRAL)
    if pipe.error:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
