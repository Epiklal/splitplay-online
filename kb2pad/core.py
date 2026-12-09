"""Plattformunabhaengiger Kern: Config laden und Tasten -> Controller-Zustand umrechnen."""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib  # type: ignore


# Tastenname -> (Linux evdev-Codename, Windows Virtual-Key-Code)
# Linux-Namen beziehen sich auf die physische Position (US-Layout),
# Windows-VK-Codes auf das eingestellte Layout. Bei deutscher Tastatur
# sind daher nur Y/Z vertauscht (Linux: "Y" = Taste rechts neben T).
KEYS: dict[str, tuple[str, int | None]] = {}

for _c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    KEYS[_c] = (f"KEY_{_c}", ord(_c))
for _d in "0123456789":
    KEYS[_d] = (f"KEY_{_d}", ord(_d))
for _i in range(1, 25):
    KEYS[f"F{_i}"] = (f"KEY_F{_i}", 0x6F + _i)
for _i in range(10):
    KEYS[f"KP{_i}"] = (f"KEY_KP{_i}", 0x60 + _i)

KEYS.update({
    "SPACE": ("KEY_SPACE", 0x20),
    "ENTER": ("KEY_ENTER", 0x0D),
    "ESC": ("KEY_ESC", 0x1B),
    "TAB": ("KEY_TAB", 0x09),
    "BACKSPACE": ("KEY_BACKSPACE", 0x08),
    "CAPSLOCK": ("KEY_CAPSLOCK", 0x14),
    "LEFTSHIFT": ("KEY_LEFTSHIFT", 0xA0),
    "RIGHTSHIFT": ("KEY_RIGHTSHIFT", 0xA1),
    "LEFTCTRL": ("KEY_LEFTCTRL", 0xA2),
    "RIGHTCTRL": ("KEY_RIGHTCTRL", 0xA3),
    "LEFTALT": ("KEY_LEFTALT", 0xA4),
    "RIGHTALT": ("KEY_RIGHTALT", 0xA5),
    "UP": ("KEY_UP", 0x26),
    "DOWN": ("KEY_DOWN", 0x28),
    "LEFT": ("KEY_LEFT", 0x25),
    "RIGHT": ("KEY_RIGHT", 0x27),
    "INSERT": ("KEY_INSERT", 0x2D),
    "DELETE": ("KEY_DELETE", 0x2E),
    "HOME": ("KEY_HOME", 0x24),
    "END": ("KEY_END", 0x23),
    "PAGEUP": ("KEY_PAGEUP", 0x21),
    "PAGEDOWN": ("KEY_PAGEDOWN", 0x22),
    "SCROLLLOCK": ("KEY_SCROLLLOCK", 0x91),
    "PAUSE": ("KEY_PAUSE", 0x13),
    "KPENTER": ("KEY_KPENTER", None),
    "KPPLUS": ("KEY_KPPLUS", 0x6B),
    "KPMINUS": ("KEY_KPMINUS", 0x6D),
    # Maustasten
    "MOUSE_LEFT": ("BTN_LEFT", None),
    "MOUSE_RIGHT": ("BTN_RIGHT", None),
    "MOUSE_MIDDLE": ("BTN_MIDDLE", None),
    "MOUSE_SIDE": ("BTN_SIDE", None),    # Daumentaste hinten
    "MOUSE_EXTRA": ("BTN_EXTRA", None),  # Daumentaste vorne
})

BUTTONS = ["a", "b", "x", "y", "lb", "rb", "back", "start", "guide", "ls", "rs",
           "dpad_up", "dpad_down", "dpad_left", "dpad_right"]
TRIGGERS = ["lt", "rt"]
STICK_DIRS = [f"{s}_{d}" for s in ("left", "right") for d in ("up", "down", "left", "right")]
ACTIONS = BUTTONS + TRIGGERS + STICK_DIRS


@dataclass
class MouseCfg:
    enabled: bool = True
    full_speed: float = 1500.0          # Mauszaehler/Sekunde fuer vollen Stick-Ausschlag
    deadzone_compensation: float = 0.20  # Spiele ignorieren kleine Ausschlaege -> ueberspringen
    smoothing: float = 0.5               # 0 = keine Glaettung, 0.9 = stark geglaettet
    invert_y: bool = False


@dataclass
class Config:
    toggle_key: str = "F8"
    overview_key: str | None = "F9"   # splitplay: ganzes Spielbild zeigen (an/aus)
    start_active: bool = False
    tick_rate: float = 125.0
    modifier_key: str | None = "LEFTALT"
    modifier_scale: float = 0.5
    mapping: dict[str, list[str]] = field(default_factory=dict)  # Aktion -> Tasten
    mouse: MouseCfg = field(default_factory=MouseCfg)

    @staticmethod
    def load(path: Path) -> "Config":
        with open(path, "rb") as f:
            raw = tomllib.load(f)
        general = raw.get("general", {})
        cfg = Config(
            toggle_key=general.get("toggle_key", "F8").upper(),
            overview_key=(general.get("overview_key", "F9") or "").upper() or None,
            start_active=bool(general.get("start_active", False)),
            tick_rate=float(general.get("tick_rate", 125)),
            modifier_key=(general.get("modifier_key") or "").upper() or None,
            modifier_scale=float(general.get("modifier_scale", 0.5)),
        )
        m = raw.get("mouse", {})
        cfg.mouse = MouseCfg(
            enabled=bool(m.get("enabled", True)),
            full_speed=float(m.get("full_speed", 1500)),
            deadzone_compensation=float(m.get("deadzone_compensation", 0.2)),
            smoothing=float(m.get("smoothing", 0.5)),
            invert_y=bool(m.get("invert_y", False)),
        )
        for action, keys in raw.get("mapping", {}).items():
            if action not in ACTIONS:
                raise ValueError(f"Unbekannte Aktion in [mapping]: {action!r}. Erlaubt: {', '.join(ACTIONS)}")
            if isinstance(keys, str):
                keys = [keys]
            keys = [k.upper() for k in keys]
            for k in keys:
                if k not in KEYS:
                    raise ValueError(f"Unbekannte Taste {k!r} fuer {action!r}")
            cfg.mapping[action] = keys
        for k in filter(None, [cfg.toggle_key, cfg.modifier_key, cfg.overview_key]):
            if k not in KEYS:
                raise ValueError(f"Unbekannte Taste {k!r} in [general]")
        return cfg


@dataclass
class PadState:
    buttons: frozenset[str] = frozenset()
    lt: float = 0.0
    rt: float = 0.0
    lx: float = 0.0
    ly: float = 0.0   # positiv = oben
    rx: float = 0.0
    ry: float = 0.0   # positiv = oben


NEUTRAL = PadState()


def _clamp_vec(x: float, y: float) -> tuple[float, float]:
    mag = math.hypot(x, y)
    if mag > 1.0:
        return x / mag, y / mag
    return x, y


class Mapper:
    """Haelt den Tastenzustand und rechnet ihn pro Tick in einen PadState um."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.key_to_actions: dict[str, list[str]] = {}
        for action, keys in cfg.mapping.items():
            for k in keys:
                self.key_to_actions.setdefault(k, []).append(action)
        self.held: set[str] = set()
        self.active = cfg.start_active
        self._mdx = 0.0
        self._mdy = 0.0
        self._mstick = (0.0, 0.0)

    def handles(self, key: str) -> bool:
        """True, wenn die Taste im aktiven Modus abgefangen werden soll."""
        return key in self.key_to_actions or key == self.cfg.modifier_key

    def on_key(self, key: str, pressed: bool) -> None:
        if pressed:
            self.held.add(key)
        else:
            self.held.discard(key)

    def on_mouse_move(self, dx: float, dy: float) -> None:
        self._mdx += dx
        self._mdy += dy

    def set_active(self, active: bool) -> None:
        self.active = active
        self.held.clear()
        self._mdx = self._mdy = 0.0
        self._mstick = (0.0, 0.0)

    def _action_on(self, action: str) -> bool:
        return any(k in self.held for k in self.cfg.mapping.get(action, ()))

    def _key_stick(self, side: str) -> tuple[float, float]:
        x = float(self._action_on(f"{side}_right")) - float(self._action_on(f"{side}_left"))
        y = float(self._action_on(f"{side}_up")) - float(self._action_on(f"{side}_down"))
        mag = math.hypot(x, y)
        if mag > 0:
            x, y = x / mag, y / mag
        return x, y

    def tick(self, dt: float) -> PadState:
        if not self.active:
            return NEUTRAL

        scale = self.cfg.modifier_scale if (self.cfg.modifier_key and self.cfg.modifier_key in self.held) else 1.0

        lx, ly = self._key_stick("left")
        lx, ly = lx * scale, ly * scale

        rx, ry = self._key_stick("right")
        mc = self.cfg.mouse
        if mc.enabled and dt > 0:
            tx = self._mdx / dt / mc.full_speed
            ty = -self._mdy / dt / mc.full_speed  # Maus runter = Stick runter
            if mc.invert_y:
                ty = -ty
            tx, ty = _clamp_vec(tx, ty)
            s = mc.smoothing
            sx = self._mstick[0] * s + tx * (1 - s)
            sy = self._mstick[1] * s + ty * (1 - s)
            if math.hypot(sx, sy) < 0.01:
                sx = sy = 0.0
            self._mstick = (sx, sy)
            self._mdx = self._mdy = 0.0
            if rx == 0 and ry == 0:
                mag = math.hypot(sx, sy)
                if mag > 0:
                    dz = mc.deadzone_compensation
                    new_mag = min(1.0, dz + (1 - dz) * mag)
                    rx, ry = sx / mag * new_mag, sy / mag * new_mag

        buttons = frozenset(b for b in BUTTONS if self._action_on(b))
        return PadState(
            buttons=buttons,
            lt=1.0 if self._action_on("lt") else 0.0,
            rt=1.0 if self._action_on("rt") else 0.0,
            lx=lx, ly=ly, rx=rx, ry=ry,
        )


# ---------------------------------------------------------------- Speichern
def _toml_val(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(round(v, 4)) if isinstance(v, float) else str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_val(x) for x in v) + "]"
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def dump_config(cfg: Config) -> str:
    """Config als TOML-Text (gleiches Format wie config.toml)."""
    lines = ["# kb2pad / splitplay - eigene Tastenbelegung (vom splitplay-Fenster gespeichert)", "",
             "[general]",
             f"toggle_key = {_toml_val(cfg.toggle_key)}"]
    if cfg.overview_key:
        lines.append(f"overview_key = {_toml_val(cfg.overview_key)}")
    lines += [f"start_active = {_toml_val(cfg.start_active)}",
              f"tick_rate = {_toml_val(cfg.tick_rate)}",
              f"modifier_key = {_toml_val(cfg.modifier_key or '')}",
              f"modifier_scale = {_toml_val(cfg.modifier_scale)}",
              "", "[mouse]",
              f"enabled = {_toml_val(cfg.mouse.enabled)}",
              f"full_speed = {_toml_val(cfg.mouse.full_speed)}",
              f"deadzone_compensation = {_toml_val(cfg.mouse.deadzone_compensation)}",
              f"smoothing = {_toml_val(cfg.mouse.smoothing)}",
              f"invert_y = {_toml_val(cfg.mouse.invert_y)}",
              "", "[mapping]"]
    for action in ACTIONS:
        keys = cfg.mapping.get(action)
        if keys:
            lines.append(f"{action} = {_toml_val(keys[0] if len(keys) == 1 else keys)}")
    return "\n".join(lines) + "\n"


def save_config(cfg: Config, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(dump_config(cfg), encoding="utf-8")
    Config.load(tmp)           # pruefen, dass es wieder ladbar ist
    tmp.replace(path)
