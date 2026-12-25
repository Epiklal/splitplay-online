"""Steam-Bibliothek lesen: installierte Spiele, Splitscreen-Kategorien, Startoptionen.

Alles lokal aus den Steam-Dateien, ohne Internetanfragen:
  steamapps/libraryfolders.vdf      -> Bibliotheksordner
  steamapps/appmanifest_*.acf       -> installierte Spiele
  appcache/appinfo/appinfo_*.vdf (binaer, frueher appcache/appinfo.vdf)
                                    -> Store-Kategorien (Splitscreen, Remote Play Together ...)
  userdata/<id>/config/localconfig.vdf -> Startoptionen pro Spiel
"""

from __future__ import annotations

import os
import re
import shutil
import struct
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

# Steam-Store-Kategorien (category_<id> in appinfo)
CAT_SPLITSCREEN = {24, 37, 39}       # Shared/Split Screen, Split Screen PvP, Split Screen Co-op
CAT_RPT = 44                          # Remote Play Together
CAT_CONTROLLER = {18, 28}             # teilweise / volle Controller-Unterstuetzung
CAT_NAMES = {24: "Splitscreen", 37: "Splitscreen PvP", 39: "Splitscreen Koop",
             44: "Remote Play Together", 18: "Controller teilweise", 28: "Controller"}

# Keine Spiele: Proton, Laufzeitumgebungen, Redistributables ...
_TOOL_NAME = re.compile(r"^(Proton|Steam Linux Runtime|Legacy Steam Runtime|Steamworks Common|SteamVR)", re.I)
_TOOL_IDS = {228980, 1070560, 1391110, 1628350, 1493710, 1826330, 2180100, 3658110, 4183110}

STEAMID64_BASE = 76561197960265728


# ---------------------------------------------------------------- Text-VDF
def vdf_loads(text: str) -> dict:
    """Minimaler Parser fuer Valves Text-KeyValues ("key" "value" / "key" { ... })."""
    tokens = re.findall(r'"((?:[^"\\]|\\.)*)"|([{}])', text)
    stack: list[dict] = [{}]
    key = None
    for s, brace in tokens:
        if brace == "{":
            new: dict = {}
            stack[-1][key] = new
            stack.append(new)
            key = None
        elif brace == "}":
            stack.pop()
        elif key is None:
            key = s
        else:
            stack[-1][key] = s.replace('\\"', '"').replace("\\\\", "\\")
            key = None
    return stack[0]


def vdf_dumps(d: dict, indent: int = 0) -> str:
    out = []
    tab = "\t" * indent
    for k, v in d.items():
        if isinstance(v, dict):
            out.append(f'{tab}"{k}"\n{tab}{{\n{vdf_dumps(v, indent + 1)}{tab}}}\n')
        else:
            esc = str(v).replace("\\", "\\\\").replace('"', '\\"')
            out.append(f'{tab}"{k}"\t\t"{esc}"\n')
    return "".join(out)


def _ci_get(d: dict, key: str, default=None):
    """Steam schreibt Schluessel mal gross, mal klein (Software/Valve/Steam vs. software/valve/steam)."""
    if key in d:
        return d[key]
    low = key.lower()
    for k, v in d.items():
        if k.lower() == low:
            return v
    return default


def _ci_child(d: dict, key: str) -> dict:
    """Unterabschnitt holen oder anlegen (Gross-/Kleinschreibung egal)."""
    for k, v in d.items():
        if k.lower() == key.lower() and isinstance(v, dict):
            return v
    d[key] = {}
    return d[key]


# ---------------------------------------------------------------- Steam finden
def find_steam_root() -> Path | None:
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                return Path(winreg.QueryValueEx(k, "SteamPath")[0])
        except OSError:
            p = Path(r"C:\Program Files (x86)\Steam")
            return p if p.exists() else None
    home = Path.home()
    for p in (home / ".local/share/Steam", home / ".steam/steam", home / ".steam/root",
              home / ".var/app/com.valvesoftware.Steam/.local/share/Steam"):
        if (p / "steamapps").is_dir():
            return p.resolve()
    return None


def library_folders(root: Path) -> list[Path]:
    folders = [root]
    f = root / "steamapps" / "libraryfolders.vdf"
    if f.exists():
        data = _ci_get(vdf_loads(f.read_text(encoding="utf-8", errors="replace")), "libraryfolders", {})
        for v in data.values():
            if isinstance(v, dict) and v.get("path"):
                p = Path(v["path"])
                if p.resolve() not in [x.resolve() for x in folders] and (p / "steamapps").is_dir():
                    folders.append(p)
    return folders


def current_user(root: Path) -> str | None:
    """Account-ID (Ordnername in userdata) des zuletzt angemeldeten Steam-Kontos."""
    f = root / "config" / "loginusers.vdf"
    users = []
    if f.exists():
        data = _ci_get(vdf_loads(f.read_text(encoding="utf-8", errors="replace")), "users", {})
        for sid, info in data.items():
            if not sid.isdigit():
                continue
            recent = str(_ci_get(info, "MostRecent", "0")) == "1"
            ts = int(_ci_get(info, "Timestamp", "0") or 0)
            users.append((recent, ts, str(int(sid) - STEAMID64_BASE)))
    users = [u for u in users if (root / "userdata" / u[2]).is_dir()]
    if users:
        return max(users)[2]
    dirs = [d for d in (root / "userdata").glob("*") if d.name.isdigit() and d.name != "0"]
    return max(dirs, key=lambda d: d.stat().st_mtime).name if dirs else None


# ---------------------------------------------------------------- appinfo (binaer)
def read_appinfo_categories(root: Path, wanted: set[int] | None = None) -> dict[int, set[int]]:
    """appid -> Menge der Store-Kategorie-IDs.

    Neuere Steam-Versionen verteilen die Daten auf appcache/appinfo/appinfo_00.vdf bis _ff.vdf, aeltere haben
    nur appcache/appinfo.vdf. Liegt beides da, gilt der Ordner: die alte Datei kann ein Rest von frueher sein."""
    cache = root / "appcache"
    result: dict[int, set[int]] = {}
    for f in [cache / "appinfo.vdf", *sorted((cache / "appinfo").glob("appinfo_*.vdf"))]:
        try:
            data = f.read_bytes()
        except OSError:            # gibt es nicht, oder Steam tauscht die Datei gerade aus
            continue
        try:
            for appid, start, end, strings in _appinfo_apps(data):
                if wanted is not None and appid not in wanted:
                    continue
                try:
                    result[appid] = _store_categories(_parse_binkv(data, start, end, strings))
                except (struct.error, IndexError, ValueError):     # nur dieses Spiel ist unlesbar
                    pass
        except struct.error:       # leer oder abgeschnitten, z.B. weil Steam die Datei gerade neu schreibt
            pass
    return result


def _appinfo_apps(data: bytes) -> Iterator[tuple[int, int, int, list[str] | None]]:
    """Liefert pro App (appid, Anfang, Ende, Zeichenketten-Tabelle) der KeyValues in data.
    Unbekannte Formate liefern nichts, abgeschnittene Daten enden mit struct.error."""
    magic = struct.unpack_from("<I", data, 0)[0]
    if magic == 0x0756442A:
        # Kopf (11 x uint32): Magic, Universum, Nummer der Datei, Anzahl Dateien, Anzahl Apps, Bytes der App-Tabelle,
        #   Anzahl Zeichenketten, Bytes der Zeichenketten, Bytes der Daten, zwei Werte unbekannter Bedeutung
        # App-Tabelle: appid, Position in den Daten, Groesse, Laenge der Metadaten, Metadaten (64 Bytes, selten mehr)
        # Daten pro App: SHA1 der KeyValues (20 Bytes), KeyValues
        count, table_size, _, strings_size = struct.unpack_from("<4I", data, 16)
        pos = 44
        strings_off = pos + table_size
        data_off = strings_off + strings_size
        strings = _split_strings(data[strings_off:data_off])
        for _ in range(count):
            appid, off, size, meta_size = struct.unpack_from("<4I", data, pos)
            pos += 16 + meta_size
            yield appid, data_off + off + 20, data_off + off + size, strings
    elif magic in (0x07564428, 0x07564429):
        strings = None
        pos = 8
        if magic == 0x07564429:
            strings_off = struct.unpack_from("<q", data, 8)[0]
            count = struct.unpack_from("<I", data, strings_off)[0]
            strings = _split_strings(data[strings_off + 4:])[:count]
            pos = 16
        while True:
            appid, size = struct.unpack_from("<II", data, pos)
            if appid == 0:
                return
            start = pos + 8
            pos = start + size
            # davor: state, updated, token, sha1, change, bin-sha1
            yield appid, start + 4 + 4 + 8 + 20 + 4 + 20, pos, strings


def _split_strings(raw: bytes) -> list[str]:
    # Der Rest hinter dem letzten Nullbyte zaehlt nicht: aus category_39 wuerde sonst abgeschnitten category_3
    return [s.decode("utf-8", "replace") for s in raw.split(b"\x00")[:-1]]


def _store_categories(kv: dict) -> set[int]:
    node = _ci_get(kv, "appinfo", kv)
    for key in ("common", "category"):
        node = _ci_get(node, key) if isinstance(node, dict) else None
    if not isinstance(node, dict):
        return set()
    return {int(m.group(1)) for m in (re.match(r"category_(\d+)", k) for k in node) if m}


def _parse_binkv(data: bytes, pos: int, end: int, strings: list[str] | None) -> dict:
    root: dict = {}
    stack = [root]
    while pos < end and stack:
        t = data[pos]
        pos += 1
        if t == 0x08:
            stack.pop()
            if len(stack) == 0:
                break
            continue
        if strings is not None:
            key = strings[struct.unpack_from("<I", data, pos)[0]]
            pos += 4
        else:
            z = data.index(b"\x00", pos)
            key = data[pos:z].decode("utf-8", "replace")
            pos = z + 1
        if t == 0x00:
            new: dict = {}
            stack[-1][key] = new
            stack.append(new)
        elif t == 0x01:
            z = data.index(b"\x00", pos)
            stack[-1][key] = data[pos:z].decode("utf-8", "replace")
            pos = z + 1
        elif t in (0x02, 0x04, 0x06):
            stack[-1][key] = struct.unpack_from("<i", data, pos)[0]
            pos += 4
        elif t == 0x03:
            stack[-1][key] = struct.unpack_from("<f", data, pos)[0]
            pos += 4
        elif t in (0x07, 0x0A):
            stack[-1][key] = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        else:
            raise struct.error(f"unbekannter Typ {t}")
    return root


# ---------------------------------------------------------------- Spiele
@dataclass
class Game:
    appid: int
    name: str
    install_dir: Path
    categories: set[int] = field(default_factory=set)
    last_played: int = 0

    @property
    def splitscreen(self) -> bool:
        return bool(self.categories & CAT_SPLITSCREEN)

    @property
    def remote_play_together(self) -> bool:
        return CAT_RPT in self.categories

    @property
    def controller(self) -> bool:
        return bool(self.categories & CAT_CONTROLLER)

    def tags(self) -> list[str]:
        out = []
        if self.splitscreen:
            out.append("Splitscreen")
        if self.remote_play_together:
            out.append("Remote Play Together")
        if self.controller:
            out.append("Controller")
        return out


def installed_games(root: Path | None = None) -> list[Game]:
    root = root or find_steam_root()
    if not root:
        return []
    games: dict[int, Game] = {}
    for lib in library_folders(root):
        for acf in (lib / "steamapps").glob("appmanifest_*.acf"):
            try:
                st = _ci_get(vdf_loads(acf.read_text(encoding="utf-8", errors="replace")), "AppState", {})
                appid = int(st.get("appid", 0))
                name = st.get("name", f"App {appid}")
                last_played = int(st.get("LastPlayed", 0) or 0)
            except (OSError, ValueError):
                continue
            if not appid or appid in _TOOL_IDS or _TOOL_NAME.match(name):
                continue
            games[appid] = Game(appid, name, lib / "steamapps" / "common" / st.get("installdir", ""),
                                last_played=last_played)
    cats = read_appinfo_categories(root, set(games))
    for appid, g in games.items():
        g.categories = cats.get(appid, set())
    return sorted(games.values(), key=lambda g: g.name.lower())


# ---------------------------------------------------------------- Startoptionen
def localconfig_path(root: Path, user: str | None = None) -> Path | None:
    user = user or current_user(root)
    if not user:
        return None
    p = root / "userdata" / user / "config" / "localconfig.vdf"
    return p if p.exists() else None


def _apps_section(cfg: dict) -> dict:
    node = _ci_child(cfg, "UserLocalConfigStore")
    for k in ("Software", "Valve", "Steam"):
        node = _ci_child(node, k)
    return _ci_child(node, "apps")


def get_launch_options(root: Path, appid: int) -> str:
    p = localconfig_path(root)
    if not p:
        return ""
    cfg = vdf_loads(p.read_text(encoding="utf-8", errors="replace"))
    app = _ci_get(_apps_section(cfg), str(appid), {})
    return _ci_get(app, "LaunchOptions", "") if isinstance(app, dict) else ""


def set_launch_options(root: Path, appid: int, options: str) -> Path:
    """Schreibt die Startoptionen. Steam darf dabei NICHT laufen (es ueberschreibt die Datei sonst).
    Legt vorher eine Sicherung localconfig.vdf.splitplay.bak an."""
    p = localconfig_path(root)
    if not p:
        raise RuntimeError("localconfig.vdf nicht gefunden - war Steam schon einmal angemeldet?")
    # surrogateescape: ungueltige Bytes (z.B. in Freundesnamen) unveraendert zurueckschreiben
    text = p.read_text(encoding="utf-8", errors="surrogateescape")
    bak = p.with_name(p.name + ".splitplay.bak")
    if not bak.exists():
        shutil.copy2(p, bak)
    cfg = vdf_loads(text)
    apps = _apps_section(cfg)
    app = apps.setdefault(str(appid), {})
    if not isinstance(app, dict):
        app = apps[str(appid)] = {}
    key = next((k for k in app if k.lower() == "launchoptions"), "LaunchOptions")
    app[key] = options
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(vdf_dumps(cfg), encoding="utf-8", errors="surrogateescape")
    shutil.copymode(p, tmp)
    os.replace(tmp, p)
    return p


def with_wrapper(options: str, wrapper: str) -> str:
    """Setzt den splitplay-Wrapper vor %command% (bestehende Optionen bleiben erhalten)."""
    q = f'"{wrapper}"' if " " in wrapper else wrapper
    if wrapper in options:
        return options
    if "%command%" in options:
        return options.replace("%command%", f"{q} %command%", 1)
    return f"{q} %command% {options}".strip()


def without_wrapper(options: str, wrapper: str) -> str:
    q = f'"{wrapper}"' if " " in wrapper else wrapper
    out = options.replace(f"{q} %command%", "%command%").strip()
    return "" if out == "%command%" else out


# ---------------------------------------------------------------- Steam steuern
def steam_running() -> bool:
    if sys.platform == "win32":
        import subprocess
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq steam.exe"], capture_output=True, text=True).stdout
        return "steam.exe" in out.lower()
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                comm = Path(f"/proc/{pid}/comm").read_text().strip()
            except OSError:
                continue
            if comm in ("steam", "steamwebhelper"):
                return True
    return False


def running_game() -> int | None:
    """AppId eines gerade laufenden Steam-Spiels (Linux: ueber den reaper-Prozess)."""
    if sys.platform == "win32":
        return None
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\x00")
            except OSError:
                continue
            if cmd and cmd[0].endswith(b"/reaper"):
                for a in cmd:
                    if a.startswith(b"AppId="):
                        return int(a[6:])
    return None


def _steam_cmd() -> list[str]:
    if shutil.which("steam"):
        return ["steam"]
    if Path.home().joinpath(".var/app/com.valvesoftware.Steam").exists() and shutil.which("flatpak"):
        return ["flatpak", "run", "com.valvesoftware.Steam"]
    return ["steam"]


def shutdown_steam(timeout: float = 60) -> bool:
    import subprocess
    subprocess.Popen(_steam_cmd() + ["-shutdown"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(1)
        if not steam_running():
            time.sleep(2)   # Steam schreibt beim Beenden noch Dateien
            return True
    return False


def start_steam() -> None:
    import subprocess
    subprocess.Popen(_steam_cmd() + ["-silent"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def launch_game(appid: int) -> None:
    import subprocess
    subprocess.Popen(_steam_cmd() + [f"steam://rungameid/{appid}"], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


if __name__ == "__main__":
    r = find_steam_root()
    print("Steam:", r, "Konto:", r and current_user(r))
    for g in installed_games(r):
        mark = "*" if g.splitscreen else " "
        print(f"{mark} {g.appid:>8}  {g.name:<45} {', '.join(g.tags())}")
