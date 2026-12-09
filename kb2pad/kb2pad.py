#!/usr/bin/env python3
"""kb2pad - macht aus Tastatur + Maus einen virtuellen Xbox-Controller.

Gedacht fuer Steam Remote Play Together: Jeder Gast startet kb2pad bei sich,
Steam leitet den virtuellen Controller zum Host weiter und das Spiel sieht
pro Spieler einen eigenen Controller.
"""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import Config  # noqa: E402

DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.toml"


def main() -> None:
    ap = argparse.ArgumentParser(description="Tastatur + Maus -> virtueller Xbox-Controller")
    ap.add_argument("-c", "--config", type=Path, default=DEFAULT_CONFIG, help="Pfad zur Config (Standard: config.toml)")
    ap.add_argument("-d", "--device", action="append", help="Linux: nur dieses Geraet lesen (mehrfach moeglich, z.B. /dev/input/by-id/...-event-kbd)")
    ap.add_argument("--list-devices", action="store_true", help="Linux: Tastaturen/Maeuse auflisten")
    ap.add_argument("--active", action="store_true", help="Sofort aktiv starten (Tastatur wird direkt abgefangen)")
    ap.add_argument("--toggle", help="Umschalttaste ueberschreiben, z.B. F8")
    ap.add_argument("--debug", action="store_true", help="Gedrueckte Tasten anzeigen (hilft beim Config-Schreiben)")
    args = ap.parse_args()

    # SIGTERM wie Strg+C behandeln, damit Tastatur sauber freigegeben wird
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))

    if sys.platform.startswith("linux"):
        import backend_linux as backend
        if args.list_devices:
            for dev, kind in backend.list_input_devices():
                print(f"{kind:15} {dev.path:20} {dev.name}")
            return
    elif sys.platform == "win32":
        import backend_windows as backend
        if args.list_devices:
            print("Unter Windows werden immer alle Tastaturen/Maeuse gelesen.")
            return
    else:
        raise SystemExit(f"Plattform {sys.platform} wird nicht unterstuetzt")

    cfg = Config.load(args.config)
    if args.active:
        cfg.start_active = True
    if args.toggle:
        cfg.toggle_key = args.toggle.upper()

    print(f"[kb2pad] Config: {args.config}")
    backend.run(cfg, args.device, debug=args.debug)


if __name__ == "__main__":
    main()
