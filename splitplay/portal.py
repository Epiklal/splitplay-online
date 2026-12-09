"""Linux: Bildschirm/Fenster ueber xdg-desktop-portal (ScreenCast) als PipeWire-Stream holen.

Funktioniert auf KDE, GNOME, Hyprland, ... (Wayland und X11). Beim ersten Mal fragt der
Desktop, welches Fenster/welcher Bildschirm geteilt werden soll. Die Auswahl wird gemerkt.
"""

from __future__ import annotations

from pathlib import Path

from gi.repository import Gio, GLib

BUS_NAME = "org.freedesktop.portal.Desktop"
OBJ_PATH = "/org/freedesktop/portal/desktop"
IFACE = "org.freedesktop.portal.ScreenCast"
TOKEN_FILE = Path.home() / ".config" / "splitplay" / "portal_restore_token"

SOURCE_MONITOR, SOURCE_WINDOW = 1, 2
CURSOR_HIDDEN, CURSOR_EMBEDDED = 1, 2


class PortalError(RuntimeError):
    pass


class ScreenCast:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self._n = 0
        self.session: str | None = None

    def _token(self) -> str:
        self._n += 1
        return f"splitplay{self._n}"

    def _request(self, method: str, params: GLib.Variant, token: str) -> dict:
        path = f"/org/freedesktop/portal/desktop/request/{self.sender}/{token}"
        loop = GLib.MainLoop()
        result: dict = {}

        def on_response(_conn, _sender, _path, _iface, _signal, args):
            code, res = args.unpack()
            result["code"] = code
            result["res"] = res
            loop.quit()

        sub = self.bus.signal_subscribe(BUS_NAME, "org.freedesktop.portal.Request", "Response", path,
                                        None, Gio.DBusSignalFlags.NO_MATCH_RULE, on_response)
        try:
            self.bus.call_sync(BUS_NAME, OBJ_PATH, IFACE, method, params, None,
                               Gio.DBusCallFlags.NONE, -1, None)
            loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
        if result["code"] == 1:
            raise PortalError(f"{method}: vom Benutzer abgebrochen")
        if result["code"] != 0:
            raise PortalError(f"{method}: Fehler (Code {result['code']})")
        return result["res"]

    def start(self, types: int = SOURCE_MONITOR | SOURCE_WINDOW, remember: bool = True) -> tuple[int, int, tuple[int, int] | None]:
        """Gibt (pipewire_fd, node_id, (breite, hoehe) oder None) zurueck."""
        t = self._token()
        res = self._request("CreateSession", GLib.Variant("(a{sv})", ({
            "handle_token": GLib.Variant("s", t),
            "session_handle_token": GLib.Variant("s", "splitplaysession"),
        },)), t)
        self.session = res["session_handle"]

        t = self._token()
        opts = {
            "handle_token": GLib.Variant("s", t),
            "types": GLib.Variant("u", types),
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", CURSOR_HIDDEN),
            "persist_mode": GLib.Variant("u", 2 if remember else 0),
        }
        if remember and TOKEN_FILE.exists():
            opts["restore_token"] = GLib.Variant("s", TOKEN_FILE.read_text().strip())
        self._request("SelectSources", GLib.Variant("(oa{sv})", (self.session, opts)), t)

        t = self._token()
        res = self._request("Start", GLib.Variant("(osa{sv})", (self.session, "", {
            "handle_token": GLib.Variant("s", t),
        })), t)
        streams = res.get("streams") or []
        if not streams:
            raise PortalError("Keine Quelle ausgewaehlt")
        node_id, props = streams[0]
        size = tuple(props["size"]) if "size" in props else None
        if remember and res.get("restore_token"):
            TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
            TOKEN_FILE.write_text(res["restore_token"])

        ret, fds = self.bus.call_with_unix_fd_list_sync(
            BUS_NAME, OBJ_PATH, IFACE, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session, {})), GLib.VariantType("(h)"),
            Gio.DBusCallFlags.NONE, -1, None, None)
        fd = fds.get(ret.unpack()[0])
        return fd, node_id, size

    @staticmethod
    def forget() -> None:
        TOKEN_FILE.unlink(missing_ok=True)
