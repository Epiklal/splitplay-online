"""Linux: Tastatur/Maus per evdev lesen, virtuellen Xbox-360-Controller per uinput erzeugen."""

from __future__ import annotations

import select
import time

import evdev
from evdev import AbsInfo, InputDevice, UInput
from evdev import ecodes as e

from core import KEYS, NEUTRAL, Config, Mapper, PadState

PAD_NAME = "Microsoft X-Box 360 pad"

BTN_CODES = {
    "a": e.BTN_A, "b": e.BTN_B, "x": e.BTN_X, "y": e.BTN_Y,
    "lb": e.BTN_TL, "rb": e.BTN_TR, "back": e.BTN_SELECT, "start": e.BTN_START,
    "guide": e.BTN_MODE, "ls": e.BTN_THUMBL, "rs": e.BTN_THUMBR,
}

# evdev-Code -> unser Tastenname
CODE_TO_NAME: dict[int, str] = {}
for _name, (_ev, _vk) in KEYS.items():
    _code = e.ecodes.get(_ev)
    if isinstance(_code, int):
        CODE_TO_NAME[_code] = _name


def _is_keyboard(dev: InputDevice) -> bool:
    keys = dev.capabilities().get(e.EV_KEY, [])
    return e.KEY_A in keys and e.KEY_SPACE in keys


def _is_mouse(dev: InputDevice) -> bool:
    caps = dev.capabilities()
    return e.REL_X in caps.get(e.EV_REL, []) and e.BTN_LEFT in caps.get(e.EV_KEY, [])


def list_input_devices() -> list[tuple[InputDevice, str]]:
    out = []
    for path in evdev.list_devices():
        try:
            dev = InputDevice(path)
        except OSError:
            continue
        if dev.name == PAD_NAME and dev.phys == "":
            continue  # unsere eigenen virtuellen Pads
        kinds = []
        if _is_keyboard(dev):
            kinds.append("Tastatur")
        if _is_mouse(dev):
            kinds.append("Maus")
        if kinds:
            out.append((dev, "+".join(kinds)))
        else:
            dev.close()
    return out


def create_pad() -> UInput:
    stick = AbsInfo(value=0, min=-32768, max=32767, fuzz=16, flat=128, resolution=0)
    trig = AbsInfo(value=0, min=0, max=255, fuzz=0, flat=0, resolution=0)
    hat = AbsInfo(value=0, min=-1, max=1, fuzz=0, flat=0, resolution=0)
    caps = {
        e.EV_KEY: list(BTN_CODES.values()),
        e.EV_ABS: [
            (e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_RX, stick), (e.ABS_RY, stick),
            (e.ABS_Z, trig), (e.ABS_RZ, trig),
            (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat),
        ],
    }
    # Gleiche IDs wie ein echtes Xbox-360-Pad -> Steam/SDL/Spiele erkennen es sofort.
    return UInput(caps, name=PAD_NAME, vendor=0x045E, product=0x028E, version=0x110, bustype=e.BUS_USB)


def _axis(v: float) -> int:
    return max(-32768, min(32767, int(round(v * 32767))))


class PadWriter:
    def __init__(self, ui: UInput):
        self.ui = ui
        self.last: PadState | None = None

    def write(self, s: PadState) -> None:
        if s == self.last:
            return
        ui = self.ui
        for name, code in BTN_CODES.items():
            ui.write(e.EV_KEY, code, int(name in s.buttons))
        b = s.buttons
        ui.write(e.EV_ABS, e.ABS_HAT0X, int("dpad_right" in b) - int("dpad_left" in b))
        ui.write(e.EV_ABS, e.ABS_HAT0Y, int("dpad_down" in b) - int("dpad_up" in b))
        ui.write(e.EV_ABS, e.ABS_X, _axis(s.lx))
        ui.write(e.EV_ABS, e.ABS_Y, _axis(-s.ly))
        ui.write(e.EV_ABS, e.ABS_RX, _axis(s.rx))
        ui.write(e.EV_ABS, e.ABS_RY, _axis(-s.ry))
        ui.write(e.EV_ABS, e.ABS_Z, int(s.lt * 255))
        ui.write(e.EV_ABS, e.ABS_RZ, int(s.rt * 255))
        ui.syn()
        self.last = s


def run(cfg: Config, device_paths: list[str] | None, debug: bool = False, writer=None, on_special=None) -> None:
    """writer: Objekt mit write(PadState). None = lokalen virtuellen Controller erzeugen.
    on_special: Funktion(name), wird beim Loslassen von Sondertasten aufgerufen (z.B. "overview")."""
    if device_paths:
        devices = [InputDevice(p) for p in device_paths]
    else:
        devices = [d for d, _ in list_input_devices()]
        if not cfg.mouse.enabled:
            devices = [d for d in devices if _is_keyboard(d)]
    if not devices:
        raise SystemExit("Keine Tastatur/Maus gefunden. Bist du in der Gruppe 'input'?")

    for d in devices:
        print(f"  liest: {d.path}  {d.name}")

    mapper = Mapper(cfg)
    ui = None
    if writer is None:
        ui = create_pad()
        writer = PadWriter(ui)
    toggle = cfg.toggle_key
    grabbed = False

    def set_grab(on: bool) -> None:
        nonlocal grabbed
        if on == grabbed:
            return
        for d in devices:
            try:
                d.grab() if on else d.ungrab()
            except OSError as ex:
                print(f"  ! grab/ungrab fehlgeschlagen fuer {d.path}: {ex}")
        grabbed = on

    def set_active(on: bool) -> None:
        mapper.set_active(on)
        set_grab(on)
        writer.write(NEUTRAL)
        print(f"[kb2pad] {'AKTIV - Tastatur steuert den Controller' if on else 'AUS - Tastatur normal'}  ({toggle} zum Umschalten)", flush=True)

    if ui is not None:
        print(f"[kb2pad] Virtueller Controller erstellt: {ui.device.path if ui.device else '?'}")
    set_active(cfg.start_active)

    fds = {d.fd: d for d in devices}
    period = 1.0 / cfg.tick_rate
    last = time.monotonic()
    try:
        while True:
            timeout = max(0.0, period - (time.monotonic() - last))
            r, _, _ = select.select(list(fds), [], [], timeout)
            for fd in r:
                dev = fds[fd]
                try:
                    events = list(dev.read())
                except OSError:
                    print(f"  ! Geraet weg: {dev.path}")
                    del fds[fd]
                    devices.remove(dev)
                    if mapper.active:       # sonst bleiben gedrueckte Tasten haengen und die Maus gefangen
                        set_active(False)
                    continue
                for ev in events:
                    if ev.type == e.EV_KEY and ev.value in (0, 1):  # 2 = Auto-Repeat ignorieren
                        name = CODE_TO_NAME.get(ev.code)
                        if name is None:
                            continue
                        if debug:
                            print(f"  taste {name} {'runter' if ev.value else 'hoch'}")
                        if name == toggle:
                            # Beim Loslassen umschalten, sonst bleibt die Taste am Desktop "haengen".
                            if ev.value == 0:
                                set_active(not mapper.active)
                            continue
                        if on_special and name == cfg.overview_key:
                            if ev.value == 0:
                                on_special("overview")
                            continue
                        if mapper.active:
                            mapper.on_key(name, ev.value == 1)
                    elif ev.type == e.EV_REL and mapper.active:
                        if ev.code == e.REL_X:
                            mapper.on_mouse_move(ev.value, 0)
                        elif ev.code == e.REL_Y:
                            mapper.on_mouse_move(0, ev.value)
            now = time.monotonic()
            if now - last >= period:
                writer.write(mapper.tick(now - last))
                last = now
    except KeyboardInterrupt:
        pass
    finally:
        set_grab(False)
        writer.write(NEUTRAL)
        if ui is not None:
            ui.close()
        print("[kb2pad] beendet")
