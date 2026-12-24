#!/usr/bin/env python3
"""splitplay - Spiele-Starter.

Ohne Argumente: Fenster mit deiner Steam-Bibliothek (Spiel waehlen, Spieler waehlen, Spielen)
und einem Reiter zum Beitreten.

Kommandozeile:
    python3 splitplay/launcher.py games [--all]        Splitscreen-Spiele auflisten
    python3 splitplay/launcher.py play "My Little Universe" --players 4
    python3 splitplay/launcher.py join 100.64.0.5
    python3 splitplay/launcher.py remove <Spiel>       splitplay aus den Startoptionen entfernen
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import steamlib  # noqa: E402

IS_WIN = sys.platform == "win32"
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "splitplay"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "splitplay"
WRAPPER = DATA_DIR / "splitplay-run"
SETTINGS = CONFIG_DIR / "launcher.json"

QUALITIES = {"1080p": (1920, 1080), "900p": (1600, 900), "720p": (1280, 720)}   # Bild pro Spieler


def resolution(players: int, quality: str = "1080p") -> tuple[int, int]:
    """Gesamtgroesse, in der das Spiel rendert: 2 Spieler nebeneinander, 3-4 als Viertel."""
    w, h = QUALITIES.get(quality, QUALITIES["1080p"])
    return (2 * w, h) if players <= 2 else (2 * w, 2 * h)


class LaunchError(Exception):
    """Fehler mit verstaendlicher Meldung fuer den Nutzer."""


# ---------------------------------------------------------------- Einstellungen
def load_settings() -> dict:
    try:
        s = json.loads(SETTINGS.read_text())
    except (OSError, ValueError):
        return {}
    return s if isinstance(s, dict) else {}


def save_settings(s: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(s, indent=2, ensure_ascii=False))


# ---------------------------------------------------------------- Grafikkarte
def list_gpus() -> list[tuple[str, str]]:
    """[(vendor:device, Beschreibung)] aller Grafikkarten (Linux)."""
    names = {"1002": "AMD", "8086": "Intel", "10de": "NVIDIA"}
    out = []
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]*")):
        dev = card / "device"
        if "-" in card.name or not (dev / "vendor").exists():
            continue
        v = (dev / "vendor").read_text().strip().removeprefix("0x")
        d = (dev / "device").read_text().strip().removeprefix("0x")
        out.append((f"{v}:{d}", f"{names.get(v, v)} {d}"))
    return out


def pick_gpu(settings: dict) -> str | None:
    """Grafikkarte fuer gamescope. AMD/Intel vor NVIDIA: gamescope legt mit dem
    NVIDIA-Treiber (getestet: GTX 750 Ti) kein PipeWire-Bild an."""
    if settings.get("gpu"):
        return settings["gpu"]
    gpus = [g for g, _ in list_gpus()]
    if len(gpus) <= 1:
        return None
    for vendor in ("1002", "8086", "10de"):
        for g in gpus:
            if g.startswith(vendor):
                return g
    return None


# ---------------------------------------------------------------- Vorbereitung
def install_wrapper() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    src = HERE / "splitplay-run"
    if not WRAPPER.exists() or WRAPPER.read_bytes() != src.read_bytes():
        shutil.copy2(src, WRAPPER)
        WRAPPER.chmod(0o755)
    return WRAPPER


def check_requirements() -> None:
    if IS_WIN:
        raise LaunchError("Spiele hosten geht bisher nur unter Linux (gamescope). Beitreten geht auch unter Windows.")
    if not shutil.which("gamescope"):
        raise LaunchError("gamescope ist nicht installiert.\n"
                          "Debian/Ubuntu: sudo apt install gamescope  (Debian 13: aus trixie-backports, siehe README)\n"
                          "Arch: sudo pacman -S gamescope   Fedora: sudo dnf install gamescope")
    if not steamlib.find_steam_root():
        raise LaunchError("Steam wurde nicht gefunden.")


INPUT_HELP = ("splitplay darf deine Tastatur nicht lesen.\n\n"
              "Einmalig im Terminal eingeben:\n    sudo usermod -aG input $USER\n"
              "und danach ab- und wieder anmelden.\n\nOhne das kannst du nur zuschauen.")


def input_access_ok() -> bool:
    """Linux: Duerfen wir Tastaturen lesen (Gruppe 'input')? Unter Windows immer ja."""
    if IS_WIN:
        return True
    try:
        sys.path.insert(0, str(HERE.parent / "kb2pad"))
        import backend_linux
        return bool(backend_linux.list_input_devices())
    except Exception:  # noqa: BLE001 - evdev fehlt o.ae.
        return False


def find_game(query: str) -> steamlib.Game:
    games = steamlib.installed_games()
    if query.isdigit():
        for g in games:
            if g.appid == int(query):
                return g
    q = query.lower()
    exact = [g for g in games if g.name.lower() == q]
    part = [g for g in games if q in g.name.lower()]
    hits = exact or part
    if len(hits) == 1:
        return hits[0]
    if not hits:
        raise LaunchError(f"Kein installiertes Spiel passt zu '{query}'.")
    raise LaunchError(f"Mehrere Spiele passen zu '{query}': " + ", ".join(g.name for g in hits[:8]))


def needs_setup(game: steamlib.Game) -> bool:
    root = steamlib.find_steam_root()
    return str(WRAPPER) not in steamlib.get_launch_options(root, game.appid)


def setup_game(game: steamlib.Game, log=print, remove: bool = False) -> bool:
    """Traegt den Wrapper in die Startoptionen ein (bzw. entfernt ihn).
    Steam muss dafuer kurz beendet werden. Gibt True zurueck, wenn Steam neu gestartet werden muss."""
    root = steamlib.find_steam_root()

    def options() -> tuple[str, str]:
        old = steamlib.get_launch_options(root, game.appid)
        return old, steamlib.without_wrapper(old, str(WRAPPER)) if remove else steamlib.with_wrapper(old, str(WRAPPER))
    old, new = options()
    if new == old:
        return False
    if not steamlib.localconfig_path(root):
        raise LaunchError("Die Steam-Einstellungen (localconfig.vdf) fehlen. Bitte einmal bei Steam anmelden.")
    running = steamlib.running_game()
    if running:
        raise LaunchError("Gerade laeuft ein Spiel. Bitte erst beenden - Steam muss fuer die Einrichtung kurz neu starten.")
    was_running = steamlib.steam_running()
    if was_running:
        log("Steam wird kurz beendet ...")
        if not steamlib.shutdown_steam():
            raise LaunchError("Steam hat sich nicht beendet. Bitte Steam selbst schliessen und nochmal versuchen.")
        # Steam schreibt gerade geaenderte Startoptionen erst beim Beenden auf die Platte
        old, new = options()
    steamlib.set_launch_options(root, game.appid, new)
    log(f"Startoptionen von {game.name}: {new or '(leer)'}")
    return was_running


def write_session(players: int, settings: dict) -> None:
    w, h = resolution(players, settings.get("quality", "1080p"))
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
    gpu = pick_gpu(settings) or ""
    (runtime / "splitplay-session").write_text(
        f"width={w}\nheight={h}\nfps={settings.get('fps', 60)}\ngpu={gpu}\n"
        f"time={int(time.time())}\n")


def host_command(players: int, settings: dict, extra: list[str] | None = None) -> list[str]:
    cmd = [sys.executable, "-u", str(HERE / "host.py"), "--players", str(players), "--source", "gamescope"]
    if settings.get("bitrate"):
        cmd += ["--bitrate", str(settings["bitrate"])]
    if settings.get("use_relay") and settings.get("relay"):
        cmd += ["--relay", settings["relay"]]
    return cmd + (extra or [])


def guest_command(host: str, settings: dict, extra: list[str] | None = None) -> list[str]:
    """Gast starten - mit Relay, wenn ein Beitritts-Code statt einer IP angegeben ist."""
    from relay import looks_like_code
    cmd = [sys.executable, "-u", str(HERE / "guest.py"), host]
    if looks_like_code(host):
        if not settings.get("relay"):
            raise LaunchError("Fuer einen Beitritts-Code braucht es die Adresse des Relay-Servers.")
        cmd += ["--relay", settings["relay"]]
    return cmd + (extra or [])


def start_game(game: steamlib.Game, players: int, log=print) -> None:
    """Richtet ein (falls noetig) und startet das Spiel ueber Steam in gamescope."""
    check_requirements()
    settings = load_settings()
    install_wrapper()
    restart = setup_game(game, log) if needs_setup(game) else False
    write_session(players, settings)
    if restart:
        log("Steam startet wieder und startet das Spiel ...")
        subprocess.Popen(steamlib._steam_cmd() + ["-silent", f"steam://rungameid/{game.appid}"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        log(f"Starte {game.name} ueber Steam ...")
        steamlib.launch_game(game.appid)
    settings.update(last_game=game.appid, players=players)
    save_settings(settings)


def _is_splitplay_gamescope(pid: str) -> bool:
    """Nur das gamescope, das splitplay-run gestartet hat: markiert per Umgebungsvariable, zur Sicherheit
    (aeltere splitplay-run ohne Markierung) auch am unsichtbaren Headless-Modus erkennbar. Ein gamescope
    als Bildschirm-Oberflaeche (SteamOS-Spielmodus, Gamescope-Sitzung) hat beides nicht."""
    if Path(f"/proc/{pid}/comm").read_text().strip() not in ("gamescope", "gamescope-wl"):
        return False
    if os.stat(f"/proc/{pid}").st_uid != os.getuid():
        return False
    try:
        if b"SPLITPLAY_GAMESCOPE=1" in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
            return True
    except OSError:
        pass
    args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    return any(a == b"--backend" and b == b"headless" for a, b in zip(args, args[1:]))


def stop_gamescope() -> None:
    """Beendet das unsichtbare Spiel (gamescope schliesst es)."""
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                if _is_splitplay_gamescope(pid):
                    os.kill(int(pid), signal.SIGTERM)
            except (OSError, ProcessLookupError):
                pass


# ---------------------------------------------------------------- Kommandozeile
def cli(argv: list[str]) -> None:
    ap = argparse.ArgumentParser(prog="splitplay", description="splitplay Spiele-Starter")
    sub = ap.add_subparsers(dest="cmd")
    g = sub.add_parser("games", help="Installierte Spiele auflisten")
    g.add_argument("--all", action="store_true", help="Auch Spiele ohne Splitscreen")
    p = sub.add_parser("play", help="Spiel starten und hosten", epilog="Weitere Optionen (nach --) gehen an host.py.")
    p.add_argument("game", help="Name (oder Teil davon) oder AppId")
    p.add_argument("--players", type=int, choices=[2, 3, 4])
    p.add_argument("--quality", choices=list(QUALITIES), help="Bild pro Spieler (weniger = weniger GPU-Last)")
    j = sub.add_parser("join", help="Einem Spiel beitreten")
    j.add_argument("host")
    j.add_argument("guest_args", nargs=argparse.REMAINDER)
    r = sub.add_parser("remove", help="splitplay aus den Startoptionen eines Spiels entfernen")
    r.add_argument("game")
    # Nicht mit nargs=REMAINDER: das wuerde nach dem Spielnamen auch --players und --quality verschlucken
    extra: list[str] = []
    if argv[:1] == ["play"]:
        if "--" in argv:
            extra = argv[argv.index("--") + 1:]
            argv = argv[:argv.index("--")]
        args, rest = ap.parse_known_args(argv)
        extra = rest + extra
    else:
        args = ap.parse_args(argv)

    try:
        if args.cmd == "games":
            for gm in steamlib.installed_games():
                if args.all or gm.splitscreen:
                    print(f"{gm.appid:>8}  {gm.name:<45} {', '.join(gm.tags())}")
        elif args.cmd == "play":
            game = find_game(args.game)
            settings = load_settings()
            players = args.players or settings.get("players", 2)
            if args.quality:
                settings["quality"] = args.quality
                save_settings(settings)
            if not game.splitscreen:
                print(f"Hinweis: {game.name} hat laut Steam keinen Splitscreen - versuche es trotzdem.")
            if needs_setup(game) and steamlib.steam_running():
                if input(f"Fuer {game.name} muss Steam einmal kurz neu starten. Weiter? [J/n] ").strip().lower() not in ("", "j", "y", "ja"):
                    return
            start_game(game, players)
            os.execv(sys.executable, host_command(players, settings, extra))
        elif args.cmd == "join":
            extra = [a for a in args.guest_args if a != "--"]
            os.execv(sys.executable, guest_command(args.host, load_settings(), extra))
        elif args.cmd == "remove":
            game = find_game(args.game)
            install_wrapper()
            restart = setup_game(game, remove=True)
            if restart:
                steamlib.start_steam()
            print("Fertig.")
    except LaunchError as e:
        raise SystemExit(f"Fehler: {e}")


def main() -> None:
    if len(sys.argv) > 1:
        cli(sys.argv[1:])
    else:
        from launcher_gui import run_gui
        run_gui()


if __name__ == "__main__":
    main()
