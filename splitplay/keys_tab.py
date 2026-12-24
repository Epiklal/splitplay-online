"""Reiter "Tasten": einstellen, welche Taste welche Controller-Funktion ausloest."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from common import DEFAULT_CONFIG, USER_CONFIG, config_path
from core import ACTIONS, KEYS, Config, save_config

IS_WIN = sys.platform == "win32"

# (Ueberschrift, [(Aktion, Beschreibung)])
GROUPS = [
    ("Bewegen (linker Stick)", [
        ("left_up", "Vorwärts"), ("left_down", "Rückwärts"),
        ("left_left", "Links"), ("left_right", "Rechts"),
        ("ls", "Stick drücken"),
    ]),
    ("Kamera (rechter Stick)", [
        ("right_up", "Hoch"), ("right_down", "Runter"),
        ("right_left", "Links"), ("right_right", "Rechts"),
        ("rs", "Stick drücken"),
    ]),
    ("Knöpfe", [
        ("a", "A"), ("b", "B"),
        ("x", "X"), ("y", "Y"),
        ("lb", "LB"), ("rb", "RB"),
        ("lt", "LT"), ("rt", "RT"),
        ("start", "Start"), ("back", "Back"),
        ("guide", "Xbox-Taste"),
    ]),
    ("Steuerkreuz", [
        ("dpad_up", "Hoch"), ("dpad_down", "Runter"), ("dpad_left", "Links"), ("dpad_right", "Rechts"),
    ]),
]

SPECIAL = [  # (Attribut in Config, Beschreibung, darf leer sein)
    ("toggle_key", "Tastatur an/aus als Controller", False),
    ("overview_key", "Übersicht: ganzes Spielbild zeigen", True),
    ("modifier_key", "Gedrückt halten = langsam gehen", True),
]

NAMES = {
    "SPACE": "Leertaste", "ENTER": "Enter", "ESC": "Esc", "TAB": "Tab", "BACKSPACE": "Rücktaste",
    "CAPSLOCK": "Feststelltaste", "LEFTSHIFT": "Shift links", "RIGHTSHIFT": "Shift rechts",
    "LEFTCTRL": "Strg links", "RIGHTCTRL": "Strg rechts", "LEFTALT": "Alt", "RIGHTALT": "Alt Gr",
    "UP": "Pfeil hoch", "DOWN": "Pfeil runter", "LEFT": "Pfeil links", "RIGHT": "Pfeil rechts",
    "INSERT": "Einfg", "DELETE": "Entf", "HOME": "Pos1", "END": "Ende", "PAGEUP": "Bild hoch",
    "PAGEDOWN": "Bild runter", "MOUSE_LEFT": "Maus links", "MOUSE_RIGHT": "Maus rechts",
    "MOUSE_MIDDLE": "Mausrad-Klick", "MOUSE_SIDE": "Maus Daumen hinten", "MOUSE_EXTRA": "Maus Daumen vorne",
    "KPENTER": "Num Enter", "KPPLUS": "Num +", "KPMINUS": "Num -",
}
MOUSE_NUM = {1: "MOUSE_LEFT", 2: "MOUSE_MIDDLE", 3: "MOUSE_RIGHT", 8: "MOUSE_SIDE", 9: "MOUSE_EXTRA"}


def _german_layout() -> bool:
    """Linux-Tastennamen sind US-Positionen. Bei deutscher Tastatur sind Y und Z vertauscht."""
    if IS_WIN:
        return False
    for cmd in (["localectl", "status"], ["setxkbmap", "-query"]):
        if shutil.which(cmd[0]):
            try:
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=3).stdout
            except (OSError, subprocess.TimeoutExpired):
                continue
            for line in out.splitlines():
                if "layout" in line.lower():
                    return line.split(":", 1)[1].strip().split(",")[0] in ("de", "at", "ch")
    return os.environ.get("LANG", "").startswith("de")


GERMAN = _german_layout()


def key_label(name: str) -> str:
    if GERMAN and name in ("Y", "Z"):
        return "Z" if name == "Y" else "Y"
    if name.startswith("KP") and name[2:].isdigit():
        return f"Num {name[2:]}"
    return NAMES.get(name, name)


def keys_text(keys: list[str] | None) -> str:
    return ", ".join(key_label(k) for k in keys) if keys else "-"


def _event_to_key(event) -> str | None:
    """Tk-Tastenereignis -> kb2pad-Tastenname (über den Hardware-Code, nicht den Buchstaben)."""
    if IS_WIN:
        vk = {0x10: 0xA0, 0x11: 0xA2, 0x12: 0xA4}.get(event.keycode, event.keycode)
        return next((n for n, (_, v) in KEYS.items() if v == vk), None)
    try:
        from evdev import ecodes
    except ImportError:
        return None
    code = event.keycode - 8          # X11-Keycode = Linux-Code + 8
    for name, (evname, _) in KEYS.items():
        if ecodes.ecodes.get(evname) == code:
            return name
    return None


class KeysTab:
    def __init__(self, frame: ttk.Frame, app, colors: dict):
        self.frame, self.app, self.c = frame, app, colors
        try:
            self.cfg = Config.load(config_path())
        except Exception as e:  # noqa: BLE001 - kaputte Datei darf nicht das ganze Fenster verhindern
            self.cfg = Config.load(DEFAULT_CONFIG)
            app.write(f"Tastenbelegung {config_path()} ist fehlerhaft ({e}). Angezeigt wird die Standard-Belegung.")
            app.write("Bitte im Reiter Tasten neu speichern oder auf Standard zurücksetzen.")
        self.dirty = False
        self.rows: dict[str, ttk.Label] = {}
        self._build()

    # ------------------------------------------------------------ Aufbau
    def _build(self):
        c = self.c
        top = ttk.Frame(self.frame)
        top.pack(fill="x")
        ttk.Label(top, style="Muted.TLabel", wraplength=760,
                  text="Klick auf 'Ändern' und drücke die neue Taste oder Maustaste. '+' fügt eine zweite "
                       "Taste hinzu. Gilt für dich als Host und als Mitspieler.").pack(anchor="w")

        # scrollbare Liste
        outer = ttk.Frame(self.frame)
        outer.pack(fill="both", expand=True, pady=(8, 6))
        canvas = tk.Canvas(outer, bg=c["BG"], highlightthickness=0)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        self.inner = ttk.Frame(canvas)
        self.inner.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=self.inner, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for seq, delta in (("<Button-4>", -2), ("<Button-5>", 2)):
            canvas.bind_all(seq, lambda _e, d=delta: self._scroll(canvas, d), add="+")
        canvas.bind_all("<MouseWheel>", lambda e: self._scroll(canvas, -int(e.delta / 40)), add="+")
        self.canvas = canvas

        r = 0
        for title, items in GROUPS:
            r = self._heading(title, r)
            for action, desc in items:
                r = self._row(r, desc, action, lambda a=action: self.cfg.mapping.get(a, []), multi=True)
        r = self._heading("Sondertasten", r)
        for attr, desc, optional in SPECIAL:
            r = self._row(r, desc, attr, lambda a=attr: [getattr(self.cfg, a)] if getattr(self.cfg, a) else [],
                          multi=False, optional=optional)

        r = self._heading("Maus", r)
        self.mouse_on = tk.BooleanVar(value=self.cfg.mouse.enabled)
        ttk.Checkbutton(self.inner, text="Maus steuert die Kamera (rechter Stick)", variable=self.mouse_on,
                        command=self._mouse_changed).grid(row=r, column=0, columnspan=4, sticky="w", pady=2)
        r += 1
        ttk.Label(self.inner, text="Empfindlichkeit").grid(row=r, column=0, sticky="w")
        self.sens = tk.DoubleVar(value=round(3000 / max(self.cfg.mouse.full_speed, 1), 1))
        self.sens_label = ttk.Label(self.inner, text="")
        ttk.Scale(self.inner, from_=0.5, to=10, variable=self.sens, command=lambda _v: self._mouse_changed()
                  ).grid(row=r, column=1, sticky="we", padx=(0, 8))
        self.sens_label.grid(row=r, column=2, sticky="w")
        r += 1
        self.invert = tk.BooleanVar(value=self.cfg.mouse.invert_y)
        ttk.Checkbutton(self.inner, text="Hoch/Runter umkehren", variable=self.invert,
                        command=self._mouse_changed).grid(row=r, column=0, columnspan=4, sticky="w", pady=2)
        self.inner.columnconfigure(1, weight=1)
        self._update_sens_label()

        bottom = ttk.Frame(self.frame)
        bottom.pack(fill="x")
        self.status = ttk.Label(bottom, style="Muted.TLabel", text=self._source_text())
        self.status.pack(side="left", fill="x", expand=True)
        ttk.Button(bottom, text="Standard", command=self.reset).pack(side="right", padx=(8, 0))
        self.save_btn = ttk.Button(bottom, text="Speichern", style="Accent.TButton", command=self.save)
        self.save_btn.pack(side="right")

    def _scroll(self, canvas, delta):
        if str(self.frame.winfo_ismapped()) == "1":
            canvas.yview_scroll(delta, "units")

    def _heading(self, title: str, r: int) -> int:
        ttk.Label(self.inner, text=title, font=(self.c["UI"], 11, "bold")).grid(
            row=r, column=0, columnspan=5, sticky="w", pady=(12 if r else 0, 4))
        return r + 1

    def _row(self, r: int, desc: str, key: str, getter, multi: bool, optional: bool = True) -> int:
        ttk.Label(self.inner, text=desc).grid(row=r, column=0, sticky="w", padx=(8, 16), pady=1)
        lbl = ttk.Label(self.inner, text=keys_text(getter()), style="Key.TLabel")
        lbl.grid(row=r, column=1, sticky="w")
        self.rows[key] = (lbl, getter)
        ttk.Button(self.inner, text="Ändern", style="Small.TButton",
                   command=lambda: self.capture(key, multi, add=False)).grid(row=r, column=2, padx=2)
        if multi:
            ttk.Button(self.inner, text="+", width=3, style="Small.TButton",
                       command=lambda: self.capture(key, multi, add=True)).grid(row=r, column=3, padx=2)
        if optional:
            ttk.Button(self.inner, text="Leeren", style="Small.TButton",
                       command=lambda: self.set_keys(key, multi, [])).grid(row=r, column=4, padx=2)
        return r + 1

    # ------------------------------------------------------------ Aendern
    def capture(self, key: str, multi: bool, add: bool):
        c = self.c
        dlg = tk.Toplevel(self.frame)
        dlg.title("Taste drücken")
        dlg.configure(bg=c["BG"])
        dlg.transient(self.frame.winfo_toplevel())
        area = tk.Label(dlg, text="Drücke jetzt die Taste\noder klicke hier mit der Maustaste\n\n"
                                  "(Mausrad zum Abbrechen geht auch)",
                        bg=c["PANEL"], fg=c["FG"], font=(c["UI"], 12), width=36, height=7)
        area.pack(padx=16, pady=(16, 8))
        ttk.Button(dlg, text="Abbrechen", command=dlg.destroy).pack(pady=(0, 14))
        result = {}

        def done(name):
            if name and "name" not in result:
                result["name"] = name
                dlg.destroy()

        def on_key(e):
            name = _event_to_key(e)
            if name is None:
                area.configure(text=f"Diese Taste kennt kb2pad nicht ({e.keysym}).\nBitte eine andere drücken.")
            done(name)
            return "break"
        dlg.bind("<KeyPress>", on_key)
        area.bind("<ButtonPress>", lambda e: done(MOUSE_NUM.get(e.num)) if e.num in MOUSE_NUM else dlg.destroy())
        dlg.update_idletasks()
        dlg.grab_set()
        dlg.focus_force()
        self.frame.wait_window(dlg)
        name = result.get("name")
        if not name:
            return
        if multi and add:
            keys = [k for k in self.rows[key][1]() if k != name] + [name]
        else:
            keys = [name]
        self.set_keys(key, multi, keys)

    def set_keys(self, key: str, multi: bool, keys: list[str]):
        if multi:
            if keys:
                self.cfg.mapping[key] = keys
            else:
                self.cfg.mapping.pop(key, None)
        else:
            if not keys and key == "toggle_key":
                return
            setattr(self.cfg, key, keys[0] if keys else None)
        self.rows[key][0].configure(text=keys_text(keys))
        self._changed()

    def _mouse_changed(self):
        self.cfg.mouse.enabled = self.mouse_on.get()
        self.cfg.mouse.full_speed = round(3000 / max(self.sens.get(), 0.1))
        self.cfg.mouse.invert_y = self.invert.get()
        self._update_sens_label()
        self._changed()

    def _update_sens_label(self):
        self.sens_label.configure(text=f"{self.sens.get():.1f}")

    def _changed(self):
        self.dirty = True
        dup = self._duplicates()
        msg = "Nicht gespeichert."
        if dup:
            msg += "  Doppelt belegt: " + "; ".join(dup)
        self.status.configure(text=msg)

    def _duplicates(self) -> list[str]:
        used: dict[str, list[str]] = {}
        for action in ACTIONS:
            for k in self.cfg.mapping.get(action, []):
                used.setdefault(k, []).append(action)
        for attr, _d, _o in SPECIAL:
            k = getattr(self.cfg, attr)
            if k:
                used.setdefault(k, []).append(attr)
        # Modifier + Bewegung zusammen ist gewollt nicht; nur echte Doppelungen melden
        names = {a: d.split("  -  ")[0] for _t, items in GROUPS for a, d in items}
        names.update({a: d.split(":")[0] for a, d, _o in SPECIAL})
        return [f"{key_label(k)} ({' + '.join(names.get(x, x) for x in a)})" for k, a in used.items() if len(a) > 1]

    def _source_text(self) -> str:
        return "Eigene Belegung" if USER_CONFIG.exists() else "Standard-Belegung"

    # ------------------------------------------------------------ Speichern
    def save(self):
        try:
            save_config(self.cfg, USER_CONFIG)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("splitplay", f"Konnte nicht speichern: {e}")
            return
        self.dirty = False
        self.status.configure(text=f"Gespeichert. Gilt ab dem nächsten Spielstart.")
        self.app.write(f"Tastenbelegung gespeichert: {USER_CONFIG}")

    def reset(self):
        if not messagebox.askyesno("splitplay", "Alle Tasten auf die Standard-Belegung zurücksetzen?"):
            return
        self.cfg = Config.load(DEFAULT_CONFIG)
        for key, (lbl, getter) in self.rows.items():
            lbl.configure(text=keys_text(getter()))
        self.mouse_on.set(self.cfg.mouse.enabled)
        self.sens.set(round(3000 / max(self.cfg.mouse.full_speed, 1), 1))
        self.invert.set(self.cfg.mouse.invert_y)
        self._update_sens_label()
        if USER_CONFIG.exists():
            USER_CONFIG.unlink()
        self.dirty = False
        self.status.configure(text="Standard-Belegung wiederhergestellt.")
