"""Windows: Tastatur/Maus per Low-Level-Hook (pynput) lesen, virtuellen Xbox-360-Controller per ViGEmBus (vgamepad).

Voraussetzungen:
  - ViGEmBus-Treiber: https://github.com/nefarius/ViGEmBus/releases
  - pip install pynput vgamepad
"""

from __future__ import annotations

import ctypes
import threading
import time

from pynput import keyboard, mouse
try:
    import vgamepad as vg
except ImportError:  # Gast braucht kein ViGEmBus
    vg = None

from core import KEYS, NEUTRAL, Config, Mapper, PadState

XB = vg.XUSB_BUTTON if vg else None
BTN = {} if vg is None else {
    "a": XB.XUSB_GAMEPAD_A, "b": XB.XUSB_GAMEPAD_B, "x": XB.XUSB_GAMEPAD_X, "y": XB.XUSB_GAMEPAD_Y,
    "lb": XB.XUSB_GAMEPAD_LEFT_SHOULDER, "rb": XB.XUSB_GAMEPAD_RIGHT_SHOULDER,
    "back": XB.XUSB_GAMEPAD_BACK, "start": XB.XUSB_GAMEPAD_START, "guide": XB.XUSB_GAMEPAD_GUIDE,
    "ls": XB.XUSB_GAMEPAD_LEFT_THUMB, "rs": XB.XUSB_GAMEPAD_RIGHT_THUMB,
    "dpad_up": XB.XUSB_GAMEPAD_DPAD_UP, "dpad_down": XB.XUSB_GAMEPAD_DPAD_DOWN,
    "dpad_left": XB.XUSB_GAMEPAD_DPAD_LEFT, "dpad_right": XB.XUSB_GAMEPAD_DPAD_RIGHT,
}

VK_TO_NAME = {vk: name for name, (_, vk) in KEYS.items() if vk is not None}

WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP = 0x100, 0x101, 0x104, 0x105
WM_MOUSEMOVE = 0x200
MOUSE_MSG = {
    0x201: ("MOUSE_LEFT", True), 0x202: ("MOUSE_LEFT", False),
    0x204: ("MOUSE_RIGHT", True), 0x205: ("MOUSE_RIGHT", False),
    0x207: ("MOUSE_MIDDLE", True), 0x208: ("MOUSE_MIDDLE", False),
}
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x20B, 0x20C


class _Point(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


def _cursor_pos() -> tuple[int, int]:
    p = _Point()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(p))
    return p.x, p.y


class PadWriter:
    def __init__(self):
        self.pad = vg.VX360Gamepad()
        self.last: PadState | None = None

    def write(self, s: PadState) -> None:
        if s == self.last:
            return
        for name, b in BTN.items():
            if name in s.buttons:
                self.pad.press_button(button=b)
            else:
                self.pad.release_button(button=b)
        self.pad.left_trigger_float(value_float=s.lt)
        self.pad.right_trigger_float(value_float=s.rt)
        self.pad.left_joystick_float(x_value_float=s.lx, y_value_float=s.ly)
        self.pad.right_joystick_float(x_value_float=s.rx, y_value_float=s.ry)
        self.pad.update()
        self.last = s


def run(cfg: Config, device_paths: list[str] | None, debug: bool = False, writer=None, on_special=None) -> None:
    """writer: Objekt mit write(PadState). None = lokalen virtuellen Controller erzeugen."""
    if device_paths:
        print("  Hinweis: --device wird unter Windows ignoriert (alle Tastaturen/Maeuse werden gelesen).")
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

    mapper = Mapper(cfg)
    local_pad = writer is None
    if local_pad:
        writer = PadWriter()
    lock = threading.Lock()
    toggle = cfg.toggle_key
    anchor = [0, 0]

    def set_active(on: bool) -> None:
        with lock:
            mapper.set_active(on)
            if on:
                anchor[0], anchor[1] = _cursor_pos()
        writer.write(NEUTRAL)
        print(f"[kb2pad] {'AKTIV - Tastatur steuert den Controller' if on else 'AUS - Tastatur normal'}  ({toggle} zum Umschalten)", flush=True)

    def kb_filter(msg, data):
        if data.flags & 0x10:  # LLKHF_INJECTED: kuenstliche Eingaben ignorieren
            return True
        name = VK_TO_NAME.get(data.vkCode)
        if name is None:
            return True
        down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
        if msg not in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
            return True
        if debug:
            print(f"  taste {name} {'runter' if down else 'hoch'}")
        if name == toggle:
            if not down:
                threading.Thread(target=set_active, args=(not mapper.active,), daemon=True).start()
            return True
        if on_special and name == cfg.overview_key:
            if not down:
                threading.Thread(target=on_special, args=("overview",), daemon=True).start()
            if mapper.active:
                kb_listener.suppress_event()
            return True
        if mapper.active and mapper.handles(name):
            with lock:
                mapper.on_key(name, down)
            kb_listener.suppress_event()
        return True

    def mouse_filter(msg, data):
        if not mapper.active or data.flags & 0x01:  # LLMHF_INJECTED
            return True
        if msg == WM_MOUSEMOVE:
            if cfg.mouse.enabled:
                with lock:
                    mapper.on_mouse_move(data.pt.x - anchor[0], data.pt.y - anchor[1])
                ms_listener.suppress_event()  # Cursor bleibt stehen, naechstes Delta wieder relativ zum Anker
            return True
        if msg in MOUSE_MSG:
            name, down = MOUSE_MSG[msg]
        elif msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            name = "MOUSE_SIDE" if (data.mouseData >> 16) == 1 else "MOUSE_EXTRA"
            down = msg == WM_XBUTTONDOWN
        else:
            return True
        if mapper.handles(name):
            with lock:
                mapper.on_key(name, down)
            ms_listener.suppress_event()
        return True

    kb_listener = keyboard.Listener(win32_event_filter=kb_filter)
    ms_listener = mouse.Listener(win32_event_filter=mouse_filter)
    kb_listener.start()
    ms_listener.start()

    if local_pad:
        print("[kb2pad] Virtueller Xbox-360-Controller erstellt (ViGEmBus)")
    set_active(cfg.start_active)

    period = 1.0 / cfg.tick_rate
    last = time.monotonic()
    try:
        while True:
            time.sleep(max(0.0, period - (time.monotonic() - last)))
            now = time.monotonic()
            with lock:
                state = mapper.tick(now - last)
            writer.write(state)
            last = now
    except KeyboardInterrupt:
        pass
    finally:
        kb_listener.stop()
        ms_listener.stop()
        writer.write(NEUTRAL)
        print("[kb2pad] beendet")
