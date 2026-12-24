#!/usr/bin/env python3
"""splitplay guest - tritt dem Spiel eines Hosts bei, zeigt den eigenen Bildausschnitt
im Vollbild und schickt Tastatur + Maus als Controller zum Host.

Beispiel:
    python3 splitplay/guest.py 100.64.0.5
"""

from __future__ import annotations

import argparse
import os
import signal
import socket
import sys
import threading
import time
from pathlib import Path

from common import (DEFAULT_PORT, config_path, END, FULL, NEUTRAL, ROOT, VERSION_MISMATCH, Gst, Pipeline, has_element,
                    new_token, pack_join, pack_leave, pack_state, unpack_accept, video_sink)

IS_WIN = sys.platform == "win32"


class NetWriter:
    """Ersatz fuer den lokalen virtuellen Controller: schickt den Zustand an den Host."""

    def __init__(self, sock: socket.socket, addr, slot: int, token: int):
        self.addr = addr
        self.slot = slot
        self.token = token
        self.seq = 0
        self.sock = sock
        self.overview = False   # F9: ganzes Spielbild statt eigenem Ausschnitt

    def toggle_overview(self, _name=None) -> None:
        self.overview = not self.overview
        print(f"[gast] {'Uebersicht: ganzes Spielbild' if self.overview else 'Eigenes Bild'}  (F9 zum Umschalten)", flush=True)

    def write(self, state) -> None:
        self.seq += 1
        try:
            self.sock.sendto(pack_state(self.slot, self.token, self.seq, state, self.overview), self.addr)
        except OSError:
            pass  # Netz kurz weg - naechster Tick versucht es wieder

    def leave(self) -> None:
        """Platz beim Host freigeben, sonst bleibt er 30 s belegt (mehrfach, UDP kann Pakete verlieren)."""
        for _ in range(3):
            try:
                self.sock.sendto(pack_leave(self.slot, self.token), self.addr)
            except OSError:
                pass
            time.sleep(0.05)


def pick_decoder(choice: str) -> str:
    hw = ["d3d11h264dec", "nvh264dec"] if IS_WIN else ["vah264dec", "nvh264dec"]
    candidates = {"auto": hw + ["avdec_h264"], "hw": hw, "sw": ["avdec_h264"]}[choice]
    for dec in candidates:
        if has_element(dec):
            return dec
    raise SystemExit("Kein H.264-Decoder gefunden - ist GStreamer (inkl. libav-Plugin) installiert?")


def join(sock: socket.socket, addr, wanted_slot: int, token: int, timeout: float = 20.0) -> tuple[int, int, str]:
    """Beim Host anmelden. Gibt (slot, srt_port, srt_passwort) zurueck."""
    sock.settimeout(0.5)
    deadline = time.monotonic() + timeout
    print(f"[gast] Trete bei {addr[0]}:{addr[1]} bei ...")
    while time.monotonic() < deadline:
        sock.sendto(pack_join(wanted_slot, token), addr)
        try:
            data, _ = sock.recvfrom(64)
        except (socket.timeout, ConnectionResetError):
            continue
        if data == FULL:
            raise SystemExit("[gast] Das Spiel ist voll.")
        if data == VERSION_MISMATCH:
            raise SystemExit("[gast] Host und Gast haben verschiedene splitplay-Versionen - bitte beide aktualisieren.")
        acc = unpack_accept(data)
        if acc:
            sock.settimeout(None)
            return acc
    raise SystemExit("[gast] Host antwortet nicht. Laeuft host.py? Stimmt die IP? (UDP-Port freigegeben / Tailscale?)")


def build_pipeline(args, dec: str, host_ip: str, srt_port: int, passphrase: str) -> str:
    desc = (f'srtsrc uri="srt://{host_ip}:{srt_port}?mode=caller" latency={args.srt_latency} '
            f"passphrase={passphrase} pbkeylen=16 wait-for-connection=true ! "
            f"tsdemux name=d latency=0 "
            f"d. ! queue max-size-time=0 max-size-bytes=0 max-size-buffers=0 ! h264parse name=vparse ! {dec} ! queue max-size-buffers=1 leaky=downstream ! "
            f"{video_sink(args.windowed)}")
    if not args.no_audio:
        desc += " d. ! queue ! opusdec plc=true ! audioconvert ! audioresample ! autoaudiosink sync=false"
    return desc


def main() -> None:
    ap = argparse.ArgumentParser(description="splitplay Gast: eigenen Ausschnitt anzeigen + Controller senden")
    ap.add_argument("host", help="IP/Hostname des Hosts (z.B. Tailscale-IP) oder Beitritts-Code (z.B. KATZE-MOND-4821)")
    ap.add_argument("--relay", help="Relay-Server (HOST[:PORT]), noetig beim Beitritt per Code")
    ap.add_argument("--no-direct", action="store_true", help="Mit Code: alles ueber den Relay (kein Hole Punching)")
    ap.add_argument("--slot", type=int, default=0, help="Wunsch-Platz (Standard: naechster freier)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--srt-latency", type=int, default=60)
    ap.add_argument("--decoder", choices=["auto", "hw", "sw"], default="auto")
    ap.add_argument("--windowed", action="store_true", help="Im Fenster statt Vollbild")
    ap.add_argument("--no-audio", action="store_true")
    ap.add_argument("--no-video", action="store_true", help="Nur Controller senden (z.B. zusaetzlich zu Steam Remote Play)")
    ap.add_argument("--no-input", action="store_true", help="Nur zuschauen, keine Eingaben senden")
    ap.add_argument("-c", "--config", type=Path, default=config_path(), help="Tastenbelegung (Standard: eigene aus dem Fenster, sonst kb2pad/config.toml)")
    ap.add_argument("-d", "--device", action="append", help="Linux: nur dieses Eingabegeraet lesen")
    ap.add_argument("--active", action="store_true", help="Tastatur sofort als Controller nutzen")
    args = ap.parse_args()
    signal.signal(signal.SIGINT, signal.default_int_handler)  # auch wenn im Hintergrund gestartet
    signal.signal(signal.SIGTERM, lambda *_: os.kill(os.getpid(), signal.SIGINT))

    from relay import looks_like_code
    tunnel = None
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    token = new_token()      # geheimes Kennwort: nur damit nimmt der Host Eingaben fuer unseren Platz an
    if looks_like_code(args.host):
        if not args.relay:
            raise SystemExit("[gast] Fuer einen Beitritts-Code braucht es die Relay-Adresse (--relay HOST[:PORT]).")
        from tunnel import TunnelGuest, parse_relay
        try:
            relay_addr = parse_relay(args.relay)
        except (OSError, ValueError) as e:
            raise SystemExit(f"[gast] Relay {args.relay} nicht gefunden ({e}). Stimmt die Adresse?")
        tunnel = TunnelGuest(relay_addr, args.host, direct=not args.no_direct,
                             log=lambda m: print(m.replace("[tunnel]", "[gast]"), flush=True))
        print(f"[gast] Suche Spiel {tunnel.code} ueber Relay {args.relay} ...")
        try:
            tunnel.connect()
        except ConnectionError as e:
            raise SystemExit(f"[gast] {e}")
        host_ip = "127.0.0.1"
        ctrl_addr = (host_ip, tunnel.local_port(0))
        slot, srt_port, srt_pass = join(sock, ctrl_addr, args.slot, token)
        srt_port = tunnel.local_port(srt_port - tunnel.host_base)
    else:
        try:
            host_ip = socket.gethostbyname(args.host)
        except (OSError, ValueError) as e:
            raise SystemExit(f"[gast] {args.host!r} ist keine erreichbare Adresse und kein Beitritts-Code ({e}).")
        ctrl_addr = (host_ip, args.port)
        slot, srt_port, srt_pass = join(sock, ctrl_addr, args.slot, token)
    print(f"[gast] Du bist Spieler {slot}")

    quitting = threading.Event()

    def quit_with(msg: str) -> None:
        # Mehrere Waechter koennen gleichzeitig ausloesen - nur einmal beenden
        if quitting.is_set():
            return
        quitting.set()
        print(f"[gast] {msg}", flush=True)
        os.kill(os.getpid(), signal.SIGINT)

    def listen_host():
        # Nachrichten vom Host (z.B. "Spiel beendet")
        while True:
            try:
                data, frm = sock.recvfrom(64)
            except (ConnectionResetError, OSError):
                time.sleep(0.2)
                continue
            if data == END and frm[0] == host_ip:
                quit_with("Der Host hat das Spiel beendet.")
                return
    threading.Thread(target=listen_host, daemon=True).start()

    last_frame = [0.0]

    def on_built(gst_pipe):
        parse = gst_pipe.get_by_name("vparse")
        if parse:
            def probe(_pad, _info):
                last_frame[0] = time.monotonic()
                return Gst.PadProbeReturn.OK
            parse.get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, probe)

    def watch_frames():
        # Falls die Ende-Nachricht verloren geht oder der Host abstuerzt
        while True:
            time.sleep(1)
            if last_frame[0] and time.monotonic() - last_frame[0] > 8:
                quit_with("Kein Bild mehr vom Host seit 8 s - Verbindung beendet.")
                return

    writer = NetWriter(sock, ctrl_addr, slot, token)
    pipe = None
    if not args.no_video:
        dec = pick_decoder(args.decoder)
        pipe = Pipeline(build_pipeline(args, dec, host_ip, srt_port, srt_pass), "gast", on_built=on_built)
        pipe.start()
        threading.Thread(target=watch_frames, daemon=True).start()
        print(f"[gast] Empfange Bild von {host_ip}:{srt_port} (Decoder {dec})")

    def watch_pipe():
        pipe.done.wait()
        quit_with(f"Stream-Fehler: {pipe.error}" if pipe.error else "Stream beendet")

    if pipe:
        threading.Thread(target=watch_pipe, daemon=True).start()

    try:
        if args.no_input:
            # trotzdem regelmaessig melden, damit der Host den Platz nicht freigibt
            while True:
                writer.write(NEUTRAL)
                time.sleep(1)
        else:
            from core import Config
            cfg = Config.load(args.config)
            if args.active:
                cfg.start_active = True
            if IS_WIN:
                import backend_windows as backend
            else:
                import backend_linux as backend
            try:
                print("[gast] F8 schaltet deine Tastatur auf Controller, F9 zeigt das ganze Spielbild")
                backend.run(cfg, args.device, writer=writer, on_special=writer.toggle_overview)
            except SystemExit as e:
                # z.B. keine Rechte auf die Tastatur: Bild trotzdem weiter zeigen
                print(f"[gast] {e}")
                print("[gast] Ohne Tastatur-Zugriff kannst du nur zuschauen. Linux: "
                      "sudo usermod -aG input $USER  und danach ab- und wieder anmelden.")
                while True:
                    writer.write(NEUTRAL)
                    time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        quitting.set()
        signal.signal(signal.SIGINT, signal.SIG_IGN)   # beim Aufraeumen nicht nochmal unterbrechen
        writer.leave()
        if pipe:
            pipe.stop()


if __name__ == "__main__":
    main()
