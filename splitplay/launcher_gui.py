"""splitplay - Fenster (Tkinter, läuft unter Linux und Windows ohne Zusatzpakete)."""

from __future__ import annotations

import os
import queue
import signal
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import launcher
import steamlib

LOG_FILE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "splitplay" / "launcher.log"
UI, MONO = "TkDefaultFont", "TkFixedFont"
BG, PANEL, FG, MUTED, ACCENT, ACCENT_HI = "#16181d", "#20232b", "#e8e8ec", "#8a8f9c", "#4f8cff", "#6aa0ff"


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.proc: subprocess.Popen | None = None
        self.proc_kind = ""
        self.starting = False       # Spiel wird gerade vorbereitet (Steam-Neustart), noch kein Prozess da
        self.q: queue.Queue = queue.Queue()
        self.settings = launcher.load_settings()
        self.games: list[steamlib.Game] = []

        global UI, MONO
        from tkinter import font as tkfont
        UI = tkfont.nametofont("TkDefaultFont").actual("family")
        MONO = tkfont.nametofont("TkFixedFont").actual("family")
        for fam in ("Noto Sans", "Cantarell", "DejaVu Sans", "Segoe UI"):
            if fam in tkfont.families():
                UI = fam
                break
        root.title("splitplay")
        try:
            self._icon = tk.PhotoImage(file=str(launcher.HERE / "assets" / "splitplay.png"))
            root.iconphoto(True, self._icon)
        except tk.TclError:
            pass
        root.geometry("860x700")
        root.minsize(640, 480)
        root.configure(bg=BG)
        self._style()

        head = tk.Frame(root, bg=BG)
        head.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(head, text="splitplay", font=(UI, 20, "bold"), bg=BG, fg=FG).pack(side="left")
        tk.Label(head, text="  Splitscreen-Spiele online - jeder mit eigenem Vollbild",
                 bg=BG, fg=MUTED).pack(side="left", pady=(8, 0))

        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=18, pady=(4, 0))
        self.host_tab = ttk.Frame(nb, padding=12)
        self.join_tab = ttk.Frame(nb, padding=12)
        nb.add(self.host_tab, text="  Spiel starten  ")
        nb.add(self.join_tab, text="  Beitreten  ")
        self.keys_frame = ttk.Frame(nb, padding=12)
        nb.add(self.keys_frame, text="  Tasten  ")
        self._build_host()
        self._build_join()
        self.log = tk.Text(root, height=8, bg=PANEL, fg=FG, insertbackground=FG, relief="flat",
                           font=(MONO, 9), wrap="word", state="disabled", padx=8, pady=6)
        self.log.pack(fill="x", padx=18, pady=(8, 14))
        from keys_tab import KeysTab
        self.keys = KeysTab(self.keys_frame, self, {"BG": BG, "PANEL": PANEL, "FG": FG, "UI": UI})

        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._poll)
        self.reload_games()

    # ------------------------------------------------------------ Aussehen
    def _style(self):
        st = ttk.Style()
        st.theme_use("clam")
        st.configure(".", background=BG, foreground=FG, fieldbackground=PANEL, bordercolor=PANEL,
                     lightcolor=PANEL, darkcolor=PANEL, troughcolor=PANEL, font=(UI, 10))
        st.configure("TFrame", background=BG)
        st.configure("TNotebook", background=BG, borderwidth=0)
        st.configure("TNotebook.Tab", background=PANEL, foreground=MUTED, padding=(10, 6), borderwidth=0)
        st.map("TNotebook.Tab", background=[("selected", ACCENT)], foreground=[("selected", "white")])
        st.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=FG, rowheight=26, borderwidth=0)
        st.configure("Treeview.Heading", background=BG, foreground=MUTED, relief="flat")
        st.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "white")])
        st.configure("TEntry", padding=6, foreground=FG)
        st.configure("TCheckbutton", background=BG, foreground=FG)
        st.map("TCheckbutton", background=[("active", BG)])
        st.configure("TRadiobutton", background=BG, foreground=FG)
        st.map("TRadiobutton", background=[("active", BG)])
        st.configure("Accent.TButton", background=ACCENT, foreground="white", padding=(18, 8),
                     font=(UI, 11, "bold"), borderwidth=0)
        st.map("Accent.TButton", background=[("active", ACCENT_HI), ("disabled", PANEL)],
               foreground=[("disabled", MUTED)])
        st.configure("TButton", background=PANEL, foreground=FG, padding=(12, 6), borderwidth=0)
        st.map("TButton", background=[("active", "#2c303a")])
        st.configure("Muted.TLabel", foreground=MUTED)
        st.configure("Key.TLabel", foreground=ACCENT_HI, font=(UI, 10, "bold"))
        st.configure("Small.TButton", padding=(8, 2))
        st.configure("TCombobox", fieldbackground=PANEL, background=PANEL, foreground=FG, arrowcolor=FG)
        st.map("TCombobox", fieldbackground=[("readonly", PANEL)], foreground=[("readonly", FG)])

    # ------------------------------------------------------------ Reiter: Spiel starten
    def _build_host(self):
        t = self.host_tab
        top = ttk.Frame(t)
        top.pack(fill="x")
        self.search = tk.StringVar()
        self.search.trace_add("write", lambda *_: self.fill_list())
        ttk.Label(top, text="Suche:").pack(side="left", padx=(0, 8))
        ent = ttk.Entry(top, textvariable=self.search)
        ent.pack(side="left", fill="x", expand=True)
        ent.focus_set()
        self.show_all = tk.BooleanVar(value=False)
        ttk.Checkbutton(top, text="Alle Spiele zeigen", variable=self.show_all,
                        command=self.fill_list).pack(side="left", padx=(10, 0))

        frame = ttk.Frame(t)
        frame.pack(fill="both", expand=True, pady=8)
        # height = Mindestzeilen: mit den vorgegebenen 10 bliebe fuer das Log unten kein Platz
        self.tree = ttk.Treeview(frame, columns=("tags",), show="tree headings", selectmode="browse", height=4)
        self.tree.heading("#0", text="Spiel", anchor="w")
        self.tree.heading("tags", text="Steam-Eigenschaften", anchor="w")
        self.tree.column("#0", width=380)
        self.tree.column("tags", width=280)
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda _e: self.play())

        conn = ttk.Frame(t)
        conn.pack(fill="x", pady=(0, 8))
        self.use_relay = tk.BooleanVar(value=bool(self.settings.get("use_relay")))
        ttk.Checkbutton(conn, text="Beitritts-Code über Relay-Server:", variable=self.use_relay).pack(side="left")
        self.relay = tk.StringVar(value=self.settings.get("relay", ""))
        ttk.Entry(conn, textvariable=self.relay, width=28).pack(side="left", padx=(6, 0))
        ttk.Label(conn, style="Muted.TLabel", text="  z.B. meinserver.de:47850").pack(side="left")

        self.code_box = tk.Frame(t, bg=PANEL)
        tk.Label(self.code_box, text="Beitritts-Code:", bg=PANEL, fg=MUTED, font=(UI, 11)).pack(side="left", padx=(12, 8), pady=8)
        self.code_label = tk.Label(self.code_box, text="", bg=PANEL, fg=ACCENT_HI, font=(UI, 20, "bold"))
        self.code_label.pack(side="left", pady=4)
        ttk.Button(self.code_box, text="Kopieren", command=self.copy_code).pack(side="right", padx=12)

        bottom = ttk.Frame(t)
        bottom.pack(fill="x")
        self.bottom_bar = bottom
        ttk.Label(bottom, text="Spieler:").pack(side="left")
        self.players = tk.IntVar(value=self.settings.get("players", 2))
        for n in (2, 3, 4):
            ttk.Radiobutton(bottom, text=str(n), value=n, variable=self.players).pack(side="left", padx=4)
        ttk.Label(bottom, text="   Bild pro Spieler:").pack(side="left")
        self.quality = tk.StringVar(value=self.settings.get("quality", "1080p"))
        qbox = ttk.Combobox(bottom, textvariable=self.quality, values=list(launcher.QUALITIES), width=7,
                            state="readonly")
        qbox.pack(side="left", padx=4)
        self.play_btn = ttk.Button(bottom, text="Spielen", style="Accent.TButton", command=self.play)
        self.play_btn.pack(side="right")
        self.stop_btn = ttk.Button(bottom, text="Beenden", command=self.stop)
        self.hint = ttk.Label(t, style="Muted.TLabel", wraplength=740,
                              text="Du bist Spieler 1. Im Spiel schaltet F8 deine Tastatur auf Controller, F9 zeigt das ganze Spielbild. "
                                   "Mitspieler treten mit deiner IP oder dem Beitritts-Code bei (Reiter 'Beitreten'). "
                                   "Ruckelt es, 'Bild pro Spieler' auf 900p oder 720p stellen.")
        self.hint.pack(fill="x", pady=(8, 0))

    def reload_games(self):
        try:
            self.games = steamlib.installed_games()
        except Exception as e:  # noqa: BLE001 - Anzeige statt Absturz
            self.games = []
            self.write(f"Steam-Bibliothek konnte nicht gelesen werden: {e}")
        if not self.games:
            self.write("Keine Steam-Spiele gefunden.")
        self.fill_list()

    def fill_list(self):
        self.tree.delete(*self.tree.get_children())
        q = self.search.get().lower().strip()
        last = self.settings.get("last_game")
        for g in self.games:
            if not self.show_all.get() and not g.splitscreen:
                continue
            if q and q not in g.name.lower():
                continue
            self.tree.insert("", "end", iid=str(g.appid), text="  " + g.name, values=(", ".join(g.tags()),))
            if g.appid == last:
                self.tree.selection_set(str(g.appid))
                self.tree.see(str(g.appid))

    def selected_game(self) -> steamlib.Game | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return next((g for g in self.games if g.appid == int(sel[0])), None)

    def play(self):
        if self.proc or self.starting:
            return
        game = self.selected_game()
        if not game:
            messagebox.showinfo("splitplay", "Bitte zuerst ein Spiel auswählen.")
            return
        players = self.players.get()
        self.settings = launcher.load_settings()
        self.settings["quality"] = self.quality.get()
        self.settings["use_relay"] = self.use_relay.get()
        self.settings["relay"] = self.relay.get().strip()
        launcher.save_settings(self.settings)
        if self.use_relay.get() and not self.relay.get().strip():
            messagebox.showinfo("splitplay", "Bitte die Adresse des Relay-Servers eintragen (oder den Haken entfernen).")
            return
        try:
            launcher.check_requirements()
            launcher.install_wrapper()
        except launcher.LaunchError as e:
            messagebox.showerror("splitplay", str(e))
            return
        if not launcher.input_access_ok():
            if not messagebox.askyesno("splitplay", launcher.INPUT_HELP + "\n\nTrotzdem starten?"):
                return
        if launcher.needs_setup(game) and steamlib.steam_running():
            if steamlib.running_game():
                messagebox.showerror("splitplay", "Gerade läuft ein Spiel.\nBitte erst beenden - Steam muss für die "
                                                  f"einmalige Einrichtung von {game.name} kurz neu starten.")
                return
            if not messagebox.askyesno("splitplay",
                                       f"{game.name} wird zum ersten Mal mit splitplay gestartet.\n\n"
                                       "Dafür trägt splitplay sich in die Steam-Startoptionen ein. "
                                       "Steam muss dazu einmal kurz neu starten.\n\n"
                                       "Ohne splitplay startet das Spiel weiterhin ganz normal.\n\nWeiter?"):
                return
        self.starting = True
        self.play_btn.state(["disabled"])
        self.join_btn.state(["disabled"])
        self.write(f"--- {game.name} mit {players} Spielern ---")

        def work():
            try:
                launcher.start_game(game, players, log=lambda m: self.q.put(("log", m)))
                self.q.put(("spawn", ("host", launcher.host_command(players, launcher.load_settings()))))
            except launcher.LaunchError as e:
                self.q.put(("error", str(e)))
            except Exception as e:  # noqa: BLE001
                self.q.put(("error", f"Unerwarteter Fehler: {e}"))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------ Reiter: Beitreten
    def _build_join(self):
        t = self.join_tab
        ttk.Label(t, text="IP-Adresse oder Beitritts-Code des Hosts", font=(UI, 11, "bold")).pack(anchor="w")
        ttk.Label(t, style="Muted.TLabel", wraplength=740,
                  text="IP: z.B. die Tailscale-/ZeroTier-IP deines Freundes oder seine öffentliche IP bei Portfreigabe. "
                       "Code: z.B. KATZE-MOND-4821, dafür unten den Relay-Server eintragen. "
                       "Du brauchst das Spiel nicht, nur splitplay.").pack(anchor="w", pady=(2, 8))
        row = ttk.Frame(t)
        row.pack(fill="x")
        self.host_ip = tk.StringVar(value=self.settings.get("last_host", ""))
        e = ttk.Entry(row, textvariable=self.host_ip)
        e.pack(side="left", fill="x", expand=True)
        e.bind("<Return>", lambda _e: self.join())
        self.join_btn = ttk.Button(row, text="Beitreten", style="Accent.TButton", command=self.join)
        self.join_btn.pack(side="left", padx=(10, 0))
        rrow = ttk.Frame(t)
        rrow.pack(fill="x", pady=(8, 0))
        ttk.Label(rrow, text="Relay-Server (nur bei Code):").pack(side="left")
        ttk.Entry(rrow, textvariable=self.relay, width=28).pack(side="left", padx=(8, 0))
        ttk.Label(t, style="Muted.TLabel", wraplength=740,
                  text="Dein Bild erscheint im Vollbild. F8 schaltet deine Tastatur auf Controller, "
                       "F8 nochmal gibt sie zurück an den Desktop. F9 zeigt das ganze Spielbild "
                       "(alle Spieler), F9 nochmal dein eigenes. Beendet der Host das Spiel, "
                       "schließt sich splitplay von selbst.").pack(anchor="w", pady=(12, 0))
        self.join_stop = ttk.Button(t, text="Verbindung trennen", command=self.stop)

    def join(self):
        if self.proc or self.starting:
            return
        host = self.host_ip.get().strip()
        if not host:
            messagebox.showinfo("splitplay", "Bitte die IP-Adresse oder den Beitritts-Code des Hosts eingeben.")
            return
        self.settings = launcher.load_settings()
        self.settings["last_host"] = host
        launcher.save_settings(self.settings)
        if not launcher.input_access_ok():
            if not messagebox.askyesno("splitplay", launcher.INPUT_HELP + "\n\nTrotzdem beitreten?"):
                return
        self.settings["relay"] = self.relay.get().strip()
        launcher.save_settings(self.settings)
        try:
            cmd = launcher.guest_command(host, self.settings)
        except launcher.LaunchError as e:
            messagebox.showinfo("splitplay", f"{e}\n\nTrag ihn unter 'Relay-Server' ein (bekommst du vom Host).")
            return
        self.write(f"--- Trete {host} bei ---")
        self.spawn("guest", cmd)

    # ------------------------------------------------------------ Prozesse
    def spawn(self, kind: str, cmd: list[str]):
        kw = {}
        self.starting = False
        if sys.platform == "win32":
            kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                     bufsize=1, **kw)
        self.proc_kind = kind
        self.play_btn.state(["disabled"])
        self.join_btn.state(["disabled"])
        if kind == "host":
            self.stop_btn.pack(side="right", padx=(0, 10))
        else:
            self.join_stop.pack(anchor="w", pady=(12, 0))
        proc = self.proc

        def reader():
            for line in proc.stdout:
                self.q.put(("log", line.rstrip()))
            proc.wait()
            self.q.put(("exit", proc.returncode))
        threading.Thread(target=reader, daemon=True).start()

    def stop(self):
        proc = self.proc        # kann waehrend des Dialogs von selbst enden (dann ist self.proc None)
        if not proc:
            return
        if self.proc_kind == "host":
            if messagebox.askyesno("splitplay", "Spiel auch beenden?\n\nDas Spiel läuft unsichtbar weiter, "
                                                "solange es nicht beendet wird. Nicht gespeicherter Fortschritt "
                                                "geht beim Beenden verloren."):
                launcher.stop_gamescope()
        try:
            if sys.platform == "win32":
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                proc.send_signal(signal.SIGINT)
        except OSError:
            pass

    def _finished(self, code):
        self.write(f"--- beendet{'' if not code else f' (Code {code})'} ---")
        self.proc = None
        self.play_btn.state(["!disabled"])
        self.join_btn.state(["!disabled"])
        self.stop_btn.pack_forget()
        self.join_stop.pack_forget()
        self.code_box.pack_forget()

    def _poll(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "log":
                    self.write(data)
                    if "Beitritts-Code:" in data:
                        self.show_code(data.split("Beitritts-Code:", 1)[1].strip())
                elif kind == "error":
                    self.write(f"Fehler: {data}")
                    messagebox.showerror("splitplay", data)
                    self.starting = False
                    self.play_btn.state(["!disabled"])
                    self.join_btn.state(["!disabled"])
                elif kind == "spawn":
                    self.spawn(*data)
                elif kind == "exit":
                    self._finished(data)
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def show_code(self, code: str):
        self.code_label.configure(text=code)
        self.code_box.pack(fill="x", pady=(0, 8), before=self.bottom_bar)

    def copy_code(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.code_label.cget("text"))
        self.write(f"Code {self.code_label.cget('text')} kopiert")

    def write(self, text: str):
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(time.strftime("%H:%M:%S ") + text + "\n")
        except OSError:
            pass
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def on_close(self):
        if getattr(self, "keys", None) and self.keys.dirty:
            if messagebox.askyesno("splitplay", "Die Tastenbelegung ist noch nicht gespeichert. Jetzt speichern?"):
                self.keys.save()
        proc = self.proc
        if proc:
            if not messagebox.askyesno("splitplay", "splitplay läuft noch. Trotzdem schließen?"):
                return
            self.stop()
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        self.root.destroy()


def run_gui():
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"\n===== splitplay gestartet {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    root = tk.Tk(className="splitplay")
    App(root)
    root.mainloop()


if __name__ == "__main__":
    run_gui()
