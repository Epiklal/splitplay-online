"""Tunnel fuer Beitritts-Codes: verbindet Host und Gast ueber einen splitplay-Relay.

Beide Seiten versuchen zuerst eine direkte Verbindung (Hole Punching, auch im selben Heimnetz).
Bis das klappt - oder wenn es nie klappt - laufen die Pakete ueber den Relay.

host.py und guest.py merken davon nichts: Sie reden mit lokalen UDP-Ports (127.0.0.1),
der Tunnel verpackt die Pakete mit Gast-ID + Kanal (= Port-Abstand zum Basis-Port des Hosts).
"""

from __future__ import annotations

import secrets
import selectors
import socket
import struct
import threading
import time

from relay import (DEFAULT_RELAY_PORT, T_CODE, T_DATA, T_ERR, T_JOIN, T_NEWPEER, T_PEER, T_PING, T_PUNCH,
                   T_PUNCHACK, T_REG, normalize_code, pack, pack_addrs, unpack, unpack_addrs)

PUNCH_TIME = 6.0       # so lange nach dem Kennenlernen Hole-Punching-Pakete senden
PUNCH_EVERY = 0.25
PING_EVERY = 1.5       # Lebenszeichen auf dem direkten Weg
DIRECT_TIMEOUT = 6.0   # so lange nichts direkt empfangen -> zurueck auf den Relay
PEER_TIMEOUT = 60.0


def parse_relay(text: str) -> tuple[str, int]:
    host, _, port = text.strip().rpartition(":") if ":" in text else (text.strip(), "", "")
    return socket.gethostbyname(host), int(port) if port else DEFAULT_RELAY_PORT


STUN_SERVERS = [("stun.cloudflare.com", 3478), ("stun.l.google.com", 19302)]


def stun_public_addr(sock: socket.socket, timeout: float = 1.5) -> tuple[str, int] | None:
    """Oeffentliche Adresse dieses Sockets per STUN (RFC 5389) erfragen.
    Gesendet wird nur eine leere Anfrage "wie lautet meine Adresse?"."""
    old = sock.gettimeout()
    try:
        for host, port in STUN_SERVERS:
            try:
                server = (socket.gethostbyname(host), port)
            except OSError:
                continue
            tid = secrets.token_bytes(12)
            req = struct.pack("!HHI", 0x0001, 0, 0x2112A442) + tid
            sock.settimeout(timeout)
            for _ in range(2):
                try:
                    sock.sendto(req, server)
                    while True:
                        data, frm = sock.recvfrom(2048)
                        if frm == server and len(data) >= 20 and data[8:20] == tid:
                            break
                except OSError:
                    continue
                pos = 20
                while pos + 4 <= len(data):
                    atype, alen = struct.unpack("!HH", data[pos:pos + 4])
                    val = data[pos + 4:pos + 4 + alen]
                    if atype in (0x0020, 0x8020) and len(val) >= 8 and val[1] == 1:   # XOR-MAPPED-ADDRESS
                        p = struct.unpack("!H", val[2:4])[0] ^ 0x2112
                        ip = bytes(a ^ b for a, b in zip(val[4:8], struct.pack("!I", 0x2112A442)))
                        return socket.inet_ntoa(ip), p
                    if atype == 0x0001 and len(val) >= 8 and val[1] == 1:              # MAPPED-ADDRESS
                        return socket.inet_ntoa(val[4:8]), struct.unpack("!H", val[2:4])[0]
                    pos += 4 + alen + (-alen % 4)
        return None
    finally:
        sock.settimeout(old)


def lan_ip() -> str | None:
    """Eigene Adresse im Heimnetz (es wird dabei nichts gesendet)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return None


def _is_private(ip: str) -> bool:
    a, b = (int(x) for x in ip.split(".")[:2])
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)


class _Path:
    """Weg zu einer Gegenstelle: direkt (wenn bestaetigt) oder ueber den Relay."""

    def __init__(self):
        self.candidates: list[tuple[str, int]] = []
        self.direct = None
        self.last_direct = 0.0
        self.last_ping = 0.0
        self.last_punch = 0.0
        self.punch_until = 0.0
        self.seen = time.monotonic()

    def target(self, relay, now):
        if self.direct and now - self.last_direct < DIRECT_TIMEOUT:
            return self.direct
        return relay


class _TunnelBase(threading.Thread):
    def __init__(self, relay: tuple[str, int], direct: bool, log):
        super().__init__(daemon=True)
        self.relay = relay
        self.allow_direct = direct
        self.log = log
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", 0))
        self.sel = selectors.DefaultSelector()
        self.sel.register(self.sock, selectors.EVENT_READ, None)
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.public = None
        if direct:
            # Eigene Internet-Adresse selbst ermitteln: der Relay sieht sie nicht immer richtig
            # (z.B. wenn er hinter playit.gg oder einem anderen Tunnel laeuft)
            self.public = stun_public_addr(self.sock)
            if self.public:
                log(f"[tunnel] Eigene Internet-Adresse (STUN): {self.public[0]}:{self.public[1]}")

    def local_candidates(self) -> list[tuple[str, int]]:
        out = [self.public] if self.public else []
        ip = lan_ip()
        if ip:
            out.append((ip, self.sock.getsockname()[1]))
        return out

    def send(self, data: bytes, addr) -> None:
        try:
            self.sock.sendto(data, addr)
        except OSError:
            pass

    def _punch(self, gid: bytes, path: _Path, now: float) -> None:
        if not self.allow_direct:
            return
        if now < path.punch_until and now - path.last_punch >= PUNCH_EVERY and not path.direct:
            path.last_punch = now
            for c in path.candidates:
                self.send(pack(T_PUNCH, gid), c)
        if path.direct:
            if now - path.last_ping >= PING_EVERY:
                path.last_ping = now
                self.send(pack(T_PING, gid), path.direct)
            if now - path.last_direct > DIRECT_TIMEOUT:
                self.log("[tunnel] Direkte Verbindung verloren - weiter ueber den Relay")
                path.direct = None

    def _direct_packet(self, t: int, gid: bytes, addr, path: _Path, now: float) -> None:
        """PUNCH/PUNCHACK/PING von der Gegenstelle direkt empfangen."""
        if not self.allow_direct:
            return
        if path.direct != addr:
            # Kurzer Weg im Heimnetz schlaegt den Umweg ueber die Internet-Adresse
            current_ok = path.direct and now - path.last_direct < DIRECT_TIMEOUT
            if current_ok and _is_private(path.direct[0]) and not _is_private(addr[0]):
                if t == T_PUNCH:
                    self.send(pack(T_PUNCHACK, gid), addr)
                return
            path.direct = addr
            self.log(f"[tunnel] Direkte Verbindung steht ({addr[0]}) - Relay wird nicht mehr gebraucht")
        path.last_direct = now
        if t == T_PUNCH:
            self.send(pack(T_PUNCHACK, gid), addr)

    def stop(self) -> None:
        self.stop_event.set()


class TunnelHost(_TunnelBase):
    """Host-Seite: meldet sich am Relay an, bekommt den Code und leitet Gaeste an lokale Ports weiter."""

    def __init__(self, relay: tuple[str, int], base_port: int, direct: bool = True, log=print):
        super().__init__(relay, direct, log)
        self.base = base_port
        self.token = secrets.token_bytes(8)
        self.code: str | None = None
        self.code_ready = threading.Event()
        self.peers: dict[bytes, _Path] = {}
        self.locals: dict[tuple[bytes, int], socket.socket] = {}

    def _register(self) -> None:
        self.send(pack(T_REG, self.token + struct.pack("!H", self.base) + pack_addrs(self.local_candidates())),
                  self.relay)

    def _local(self, gid: bytes, ch: int) -> socket.socket:
        s = self.locals.get((gid, ch))
        if s is None:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.bind(("127.0.0.1", 0))
            s.connect(("127.0.0.1", self.base + ch))
            self.locals[(gid, ch)] = s
            self.sel.register(s, selectors.EVENT_READ, (gid, ch))
        return s

    def _drop_peer(self, gid: bytes) -> None:
        self.peers.pop(gid, None)
        for key in [k for k in self.locals if k[0] == gid]:
            s = self.locals.pop(key)
            self.sel.unregister(s)
            s.close()

    def run(self) -> None:
        last_reg = 0.0
        while not self.stop_event.is_set():
            now = time.monotonic()
            if now - last_reg >= (3.0 if self.code else 0.5):
                last_reg = now
                self._register()
            for key, _ in self.sel.select(timeout=0.05):
                if key.data is None:
                    try:
                        data, addr = self.sock.recvfrom(2048)
                    except OSError:
                        continue
                    try:
                        self._on_packet(data, addr, time.monotonic())
                    except Exception as e:      # kaputtes Paket: verwerfen, Tunnel laeuft weiter
                        self.log(f"[tunnel] Kaputtes Paket von {addr[0]} verworfen ({type(e).__name__})")
                else:
                    gid, ch = key.data
                    try:
                        payload = key.fileobj.recv(2048)
                    except OSError:
                        continue
                    path = self.peers.get(gid)
                    if path:
                        self.send(pack(T_DATA, gid + struct.pack("!H", ch) + payload),
                                  path.target(self.relay, time.monotonic()))
            now = time.monotonic()
            for gid, path in list(self.peers.items()):
                self._punch(gid, path, now)
                if now - path.seen > PEER_TIMEOUT:
                    self._drop_peer(gid)

    def _on_packet(self, data: bytes, addr, now: float) -> None:
        msg = unpack(data)
        if not msg:
            return
        t, body = msg
        if addr == self.relay:
            if t == T_CODE:
                code = body.decode("ascii", "replace")
                if code != self.code:
                    # auch spaeter noch melden: Relay erst jetzt erreichbar oder neu gestartet
                    if self.code:
                        self.log("[tunnel] Der Relay hat einen neuen Code vergeben, der alte gilt nicht mehr")
                    self.log(f"[tunnel] Beitritts-Code: {code}")
                    self.code = code
                    self.code_ready.set()
                return
            if t == T_NEWPEER and len(body) >= 9:
                gid = body[:8]
                cands, _ = unpack_addrs(body[8:])
                path = self.peers.setdefault(gid, _Path())
                path.candidates = cands
                path.punch_until = now + PUNCH_TIME
                path.seen = now
                return
        if len(body) < 8:
            return
        gid = body[:8]
        path = self.peers.get(gid)
        if path is None:
            return
        path.seen = now
        if t == T_DATA and len(body) >= 10:
            if addr != self.relay:
                path.last_direct = now
            ch = struct.unpack("!H", body[8:10])[0]
            if ch > 64:
                return
            try:
                self._local(gid, ch).send(body[10:])
            except OSError:
                pass
        elif t in (T_PUNCH, T_PUNCHACK, T_PING) and addr != self.relay:
            self._direct_packet(t, gid, addr, path, now)


class TunnelGuest(_TunnelBase):
    """Gast-Seite: tritt mit dem Code bei und stellt lokale Ports fuer guest.py bereit."""

    def __init__(self, relay: tuple[str, int], code: str, direct: bool = True, log=print):
        super().__init__(relay, direct, log)
        self.code = normalize_code(code)
        self.gid = secrets.token_bytes(8)
        self.path = _Path()
        self.host_base: int | None = None
        self.error: str | None = None
        self.ready = threading.Event()
        self.host_heard = False       # schon ein Paket vom Host bekommen?
        self.chan: dict[int, socket.socket] = {}
        self.app_addr: dict[int, tuple] = {}

    def _join(self) -> None:
        c = self.code.encode()
        self.send(pack(T_JOIN, bytes([len(c)]) + c + self.gid + pack_addrs(self.local_candidates())), self.relay)

    def connect(self, timeout: float = 15.0) -> None:
        self.start()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not self.ready.is_set():
            self._join()
            self.ready.wait(0.5)
        if self.error:
            raise ConnectionError(self.error)
        if not self.ready.is_set():
            raise ConnectionError("Relay antwortet nicht. Stimmt die Relay-Adresse? Laeuft relay.py?")

    def local_port(self, ch: int) -> int:
        with self.lock:
            s = self.chan.get(ch)
            if s is None:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.bind(("127.0.0.1", 0))
                self.chan[ch] = s
                self.sel.register(s, selectors.EVENT_READ, ch)
            return s.getsockname()[1]

    def run(self) -> None:
        last_ping = last_join = 0.0
        while not self.stop_event.is_set():
            with self.lock:
                events = self.sel.select(timeout=0.05)
            for key, _ in events:
                if key.data is None:
                    try:
                        data, addr = self.sock.recvfrom(2048)
                    except OSError:
                        continue
                    try:
                        self._on_packet(data, addr, time.monotonic())
                    except Exception as e:      # kaputtes Paket: verwerfen, Tunnel laeuft weiter
                        self.log(f"[tunnel] Kaputtes Paket von {addr[0]} verworfen ({type(e).__name__})")
                else:
                    ch = key.data
                    try:
                        payload, app = key.fileobj.recvfrom(2048)
                    except OSError:
                        continue
                    self.app_addr[ch] = app
                    self.send(pack(T_DATA, self.gid + struct.pack("!H", ch) + payload),
                              self.path.target(self.relay, time.monotonic()))
            now = time.monotonic()
            if self.ready.is_set():
                if not self.host_heard and not self.error and now - last_join >= 1.0:
                    # Die Meldung des Relays an den Host kann verloren gehen - wiederholen, bis er sich meldet
                    last_join = now
                    self._join()
                if now - last_ping >= 2.0:
                    last_ping = now
                    self.send(pack(T_PING, self.gid), self.relay)   # haelt den Platz beim Relay
                self._punch(self.gid, self.path, now)

    def _on_packet(self, data: bytes, addr, now: float) -> None:
        msg = unpack(data)
        if not msg:
            return
        t, body = msg
        if addr == self.relay:
            if t == T_ERR:
                self.error = body.decode("utf-8", "replace")
                self.ready.set()
                return
            if t == T_PEER and body[:8] == self.gid and len(body) >= 11:
                self.host_base = struct.unpack("!H", body[8:10])[0]
                self.path.candidates, _ = unpack_addrs(body[10:])
                if not self.ready.is_set():
                    self.path.punch_until = now + PUNCH_TIME
                self.ready.set()
                return
        if body[:8] != self.gid:
            return
        self.host_heard = True
        if t == T_DATA and len(body) >= 10:
            if addr != self.relay:
                self.path.last_direct = now
            ch = struct.unpack("!H", body[8:10])[0]
            s, app = self.chan.get(ch), self.app_addr.get(ch)
            if s and app:
                try:
                    s.sendto(body[10:], app)
                except OSError:
                    pass
        elif t in (T_PUNCH, T_PUNCHACK, T_PING) and addr != self.relay:
            self._direct_packet(t, self.gid, addr, self.path, now)
