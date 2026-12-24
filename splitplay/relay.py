#!/usr/bin/env python3
"""splitplay relay - Vermittlungs-Server fuer Beitritts-Codes. Selbst hosten, nur Python 3 noetig.

    python3 relay.py                 # lauscht auf UDP 47850
    python3 relay.py --port 5000

Was er macht:
  1. Ein Host meldet sich an und bekommt einen Code (z.B. KATZE-MOND-4821).
  2. Ein Gast fragt mit dem Code nach. Beide bekommen die Adresse des anderen und
     versuchen, sich direkt zu verbinden (Hole Punching).
  3. Klappt das nicht, leitet der Relay die Pakete weiter (~12 Mbit/s pro Gast).

Im Router/der Firewall des Servers muss nur dieser eine UDP-Port offen sein.
"""

from __future__ import annotations

import argparse
import secrets
import socket
import struct
import time
from collections import Counter

MAGIC = b"SPR1"
T_REG, T_CODE, T_JOIN, T_PEER, T_NEWPEER, T_ERR, T_DATA, T_PUNCH, T_PUNCHACK, T_PING = range(1, 11)
DEFAULT_RELAY_PORT = 47850

WORDS = ("APFEL BIRNE KATZE HUND MAUS ADLER BAER FUCHS WOLF IGEL HASE LUCHS OTTER DACHS ELCH PANDA "
         "TIGER LOEWE ZEBRA KOALA WAL HAI ROBBE PINGU EULE RABE SPATZ FALKE KRAKE QUALLE KREBS "
         "MOND STERN SONNE KOMET WOLKE BLITZ REGEN SCHNEE NEBEL STURM BERG INSEL WALD FLUSS "
         "BLUME ROSE TULPE KAKTUS PILZ EICHE TANNE BIRKE KIRSCHE MELONE KIWI MANGO NUSS KEKS "
         "PIZZA TORTE WAFFEL BREZEL").split()


# ---------------------------------------------------------------- Kodierung (gemeinsam mit tunnel.py)
def pack(t: int, body: bytes = b"") -> bytes:
    return MAGIC + bytes([t]) + body


def unpack(data: bytes) -> tuple[int, bytes] | None:
    if len(data) >= 5 and data[:4] == MAGIC:
        return data[4], data[5:]
    return None


def pack_addrs(addrs: list[tuple[str, int]]) -> bytes:
    out = bytes([len(addrs)])
    for ip, port in addrs:
        out += socket.inet_aton(ip) + struct.pack("!H", port)
    return out


def unpack_addrs(b: bytes) -> tuple[list[tuple[str, int]], bytes]:
    """Adressliste lesen. Kaputte/zu kurze Daten liefern einfach weniger Adressen statt einer Ausnahme."""
    if not b:
        return [], b""
    n = min(b[0], (len(b) - 1) // 6)
    addrs = []
    for i in range(n):
        o = 1 + i * 6
        addrs.append((socket.inet_ntoa(b[o:o + 4]), struct.unpack("!H", b[o + 4:o + 6])[0]))
    return addrs, b[1 + n * 6:]


def normalize_code(code: str) -> str:
    return code.strip().upper().replace(" ", "-").replace("Ä", "AE").replace("Ö", "OE").replace("Ü", "UE")


def looks_like_code(text: str) -> bool:
    """KATZE-MOND-4821 (neu) oder KATZE-4821 (alte Relays)."""
    *words, num = normalize_code(text).split("-")
    return 1 <= len(words) <= 2 and all(w.isalpha() for w in words) and num.isdigit() and len(num) == 4


# ---------------------------------------------------------------- Server
class Relay:
    SESSION_TIMEOUT = 30.0
    GUEST_TIMEOUT = 60.0
    MAX_SESSIONS = 1000
    MAX_GUESTS = 32      # pro Sitzung - sonst laesst sich mit einem gueltigen Code der Speicher fuellen
    # Fehlversuche beim Beitreten pro Absender-IP: im Schnitt 1 pro Sekunde, kurz bis zu 10.
    # Hinter einem Tunnel (playit.gg) kommen alle von 127.0.0.1 - dann gilt die Grenze fuer alle zusammen.
    # Bei ~41 Mio. Codes dauert Durchprobieren so im Schnitt Monate pro laufender Sitzung.
    FAIL_RATE = 1.0
    FAIL_BURST = 10.0

    def __init__(self, port: int, verbose: bool = True):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("0.0.0.0", port))
        self.sock.settimeout(1.0)
        self.port = port
        self.verbose = verbose
        self.sessions: dict[str, dict] = {}     # code -> {token, addr, locals, base, seen}
        self.by_token: dict[bytes, str] = {}
        self.guests: dict[bytes, dict] = {}     # gid -> {code, addr, seen}
        self.guest_count: Counter = Counter()   # code -> Anzahl Gaeste
        self.fail_budget: dict[str, tuple[float, float]] = {}   # ip -> (verbleibend, Zeitpunkt)
        self.forwarded = 0

    def log(self, msg: str) -> None:
        if self.verbose:
            print(time.strftime("%H:%M:%S ") + msg, flush=True)

    def new_code(self) -> str:
        while True:
            code = f"{secrets.choice(WORDS)}-{secrets.choice(WORDS)}-{secrets.randbelow(10000):04d}"
            if code not in self.sessions:
                return code

    def _budget(self, ip: str, now: float) -> float:
        left, t = self.fail_budget.get(ip, (self.FAIL_BURST, now))
        return min(self.FAIL_BURST, left + (now - t) * self.FAIL_RATE)

    def _join_allowed(self, ip: str, now: float) -> bool:
        return self._budget(ip, now) >= 1.0

    def _join_failed(self, ip: str, now: float) -> None:
        self.fail_budget[ip] = (self._budget(ip, now) - 1.0, now)

    def handle(self, data: bytes, addr, now: float) -> None:
        msg = unpack(data)
        if not msg:
            return
        t, body = msg
        if t == T_DATA and len(body) >= 10:
            gid = body[:8]
            g = self.guests.get(gid)
            if not g:
                return
            s = self.sessions.get(g["code"])
            if not s:
                return
            if addr == s["addr"]:                       # Host -> Gast
                self.sock.sendto(data, g["addr"])
            elif addr[0] == g["addr"][0]:               # Gast -> Host
                g["addr"], g["seen"] = addr, now
                self.sock.sendto(data, s["addr"])
            else:
                return
            self.forwarded += len(data)
        elif t == T_PING and len(body) >= 8:
            g = self.guests.get(body[:8])
            if g and addr[0] == g["addr"][0]:
                g["addr"], g["seen"] = addr, now
        elif t == T_REG and len(body) >= 10:
            token, base = body[:8], struct.unpack("!H", body[8:10])[0]
            locals_, _ = unpack_addrs(body[10:]) if len(body) > 10 else ([], b"")
            code = self.by_token.get(token)
            if code is None:
                if len(self.sessions) >= self.MAX_SESSIONS:
                    return
                code = self.new_code()
                self.by_token[token] = code
                self.log(f"Host {addr[0]} angemeldet: {code}")
            self.sessions[code] = {"token": token, "addr": addr, "locals": locals_, "base": base, "seen": now}
            self.sock.sendto(pack(T_CODE, code.encode()), addr)
        elif t == T_JOIN and len(body) >= 9:
            n = body[0]
            code = normalize_code(body[1:1 + n].decode("ascii", "replace"))
            gid = body[1 + n:9 + n]
            locals_, _ = unpack_addrs(body[9 + n:]) if len(body) > 9 + n else ([], b"")
            g = self.guests.get(gid)
            known = g is not None and g["code"] == code        # Wiederholung eines Gasts, der schon drin ist
            if not known and not self._join_allowed(addr[0], now):
                self.sock.sendto(pack(T_ERR, "Zu viele falsche Codes - bitte 10 Sekunden warten".encode()), addr)
                return
            s = self.sessions.get(code)
            if not s or len(gid) != 8:
                self._join_failed(addr[0], now)
                self.sock.sendto(pack(T_ERR, "Code unbekannt oder abgelaufen".encode()), addr)
                return
            new = gid not in self.guests
            if new and self.guest_count[code] >= self.MAX_GUESTS:
                self.sock.sendto(pack(T_ERR, "Zu viele Gaeste mit diesem Code - bitte eine Minute warten".encode()), addr)
                return
            self.guest_count[code] += new
            self.guests[gid] = {"code": code, "addr": addr, "seen": now}
            if new:
                self.log(f"Gast {addr[0]} tritt {code} bei")
            # Gast: Adressen des Hosts (oeffentlich + im eigenen Netz) und dessen Basis-Port
            self.sock.sendto(pack(T_PEER, gid + struct.pack("!H", s["base"]) + pack_addrs(self.candidates(s["addr"], s["locals"]))), addr)
            # Host: Adressen des Gasts
            self.sock.sendto(pack(T_NEWPEER, gid + pack_addrs(self.candidates(addr, locals_))), s["addr"])

    @staticmethod
    def candidates(seen, reported: list) -> list:
        """Gesehene Adresse + selbst gemeldete (STUN/Heimnetz). Hinter einem Tunnel (playit.gg) sieht der
        Relay nur 127.0.0.1 - die ist fuer die Gegenseite wertlos."""
        out = [] if seen[0].startswith("127.") else [seen]
        for a in reported:
            if a not in out:
                out.append(a)
        return out[:6]

    def expire(self, now: float) -> None:
        for code in [c for c, s in self.sessions.items() if now - s["seen"] > self.SESSION_TIMEOUT]:
            self.log(f"Sitzung {code} beendet")
            self.by_token.pop(self.sessions.pop(code)["token"], None)
        for gid in [g for g, v in self.guests.items()
                    if now - v["seen"] > self.GUEST_TIMEOUT or v["code"] not in self.sessions]:
            del self.guests[gid]
        self.guest_count = Counter(g["code"] for g in self.guests.values())
        for ip in [i for i in self.fail_budget if self._budget(i, now) >= self.FAIL_BURST]:
            del self.fail_budget[ip]

    def serve(self) -> None:
        self.log(f"splitplay relay laeuft auf UDP {self.port}")
        last_expire = time.monotonic()
        while True:
            try:
                data, addr = self.sock.recvfrom(2048)
            except socket.timeout:
                data = None
            except OSError:
                continue
            now = time.monotonic()
            if data:
                try:
                    self.handle(data, addr, now)
                except Exception as e:      # ein kaputtes Paket darf nie alle Sitzungen mitreissen
                    self.log(f"Kaputtes Paket von {addr[0]} verworfen ({type(e).__name__}: {e})")
            if now - last_expire > 5:
                self.expire(now)
                last_expire = now


def main() -> None:
    ap = argparse.ArgumentParser(description="splitplay relay: Beitritts-Codes + Weiterleitung")
    ap.add_argument("--port", type=int, default=DEFAULT_RELAY_PORT, help=f"UDP-Port (Standard {DEFAULT_RELAY_PORT})")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args()
    try:
        Relay(args.port, verbose=not args.quiet).serve()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
