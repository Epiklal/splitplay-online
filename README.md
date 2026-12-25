# splitplay

**Lokale Splitscreen-Spiele online spielen – jeder mit eigenem Vollbild und eigener Tastatur + Maus.**

*Play local split-screen games online: every player gets their own full-screen view and uses keyboard + mouse. Up to 4 players, Linux host, Linux/Windows guests. Documentation is in German.*

---

Viele Koop-Spiele auf Steam können nur Splitscreen. Mit Steam Remote Play Together sehen dann alle das geteilte, verkleinerte Bild, und nur einer kann die Tastatur benutzen.

splitplay macht daraus ein Gefühl wie bei einem normalen Online-Spiel:

- **Jeder hat sein eigenes Vollbild.** Das Spiel läuft beim Host unsichtbar in hoher Auflösung (z.B. 3840×2160 für 4 Spieler), und jeder Spieler bekommt nur sein Viertel in Full HD.
- **Jeder spielt mit Tastatur + Maus.** Sie werden zu einem virtuellen Xbox-Controller, das Spiel sieht 4 Controller.
- **Mitspieler brauchen das Spiel nicht,** nur splitplay.
- **Beitreten per IP oder per Code** (`KATZE-MOND-4821`), auch ohne Portfreigabe.
- **Spiele-Starter** mit deiner Steam-Bibliothek: Splitscreen-Spiele werden erkannt, ein Klick startet alles.

![Schema: Das geteilte Spielbild vom Host wird auf vier Bildschirme verteilt](docs/bilder/schema.gif)

| | |
|---|---|
| **Host** | Linux mit Steam und gamescope |
| **Mitspieler** | Linux oder Windows |
| **Spieler** | 2–4 (inkl. Host) |
| **Bild** | H.264, 60 fps, 720p/900p/1080p pro Spieler |

## Schnellstart

### 1. Installieren

**Debian, Ubuntu, Linux Mint & Co. (apt):** einmal die [Paketquelle](https://epiklal.github.io/apt) eintragen, dann installieren:
```bash
curl -fsSL https://epiklal.github.io/apt/epiklal-archive-keyring.gpg | sudo tee /usr/share/keyrings/epiklal-archive-keyring.gpg >/dev/null
```
```bash
curl -fsSL https://epiklal.github.io/apt/epiklal.sources | sudo tee /etc/apt/sources.list.d/epiklal.sources >/dev/null
```
```bash
sudo apt update && sudo apt install splitplay
```
Das installiert alles, was splitplay braucht, legt den Startmenü-Eintrag an und trägt dich in die Gruppe `input` ein
(für Tastatur + Maus als Controller – danach einmal ab- und wieder anmelden).
Updates kommen ab dann mit `sudo apt upgrade`. Entfernen: `sudo apt remove splitplay`.
Über dieselbe Quelle gibt es auch meine anderen Projekte (lintask, multitheme, jellyfin-client-lite).
Ohne `curl`: die `.deb`-Datei unter [Releases](https://github.com/Epiklal/splitplay-online/releases) herunterladen und
`sudo apt install ./splitplay_*.deb` – die Paketquelle wird dabei automatisch eingetragen.
gamescope braucht nur der Host; ist es nicht in deinen Paketquellen (Debian 13), siehe [Handbuch](docs/HANDBUCH.md#gamescope-installieren).

**Andere Linux-Systeme (Fedora, Arch …):**
```bash
git clone https://github.com/Epiklal/splitplay-online.git
cd splitplay-online
./install.sh --deps     # installiert fehlende Pakete (apt, dnf oder pacman) und legt den Startmenü-Eintrag an
```
Ohne `--deps` zeigt `./install.sh` nur an, was fehlt, und legt den Startmenü-Eintrag an.
Damit splitplay die Tastatur lesen darf, einmal `sudo usermod -aG input $USER` und neu anmelden.
Entfernen: `./install.sh --uninstall`.

**Windows (nur Mitspieler):**
1. [Python 3](https://www.python.org/downloads/) installieren, dabei „Add python.exe to PATH“ anhaken.
2. [GStreamer](https://gstreamer.freedesktop.org/download/) installieren (MSVC 64-bit, „Complete“).
3. splitplay herunterladen („Code“ → „Download ZIP“), entpacken und **`install-windows.bat`** doppelklicken.
   Das installiert den Rest und legt splitplay ins Startmenü.

### 2. Starten

**splitplay** im Startmenü öffnen (Linux im Terminal auch: `splitplay`).

**Host („Spiel starten“):** Spiel wählen, Spieleranzahl und Bildqualität einstellen, **Spielen**.
Beim ersten Mal trägt splitplay sich in die Steam-Startoptionen des Spiels ein, Steam startet dafür einmal kurz neu.
Startest du das Spiel normal über Steam, läuft es weiterhin ganz normal.

![Reiter „Spiel starten“ mit Spieleliste, Spieleranzahl und Bildqualität](docs/bilder/starten.png)

**Mitspieler („Beitreten“):** IP oder Beitritts-Code des Hosts eingeben, **Beitreten**.

![Reiter „Beitreten“ mit Beitritts-Code und Relay-Server](docs/bilder/beitreten.png)

### 3. Spielen

| Taste | Was |
|---|---|
| **F8** | Tastatur + Maus als Controller an/aus (aus = normal für Chat, Alt+Tab) |
| **F9** | Übersicht: ganzes Spielbild mit allen Spielern / zurück zum eigenen Bild |

Die Belegung (WASD, Maus = Kamera, Leertaste = A, …) lässt sich im Reiter **Tasten** ändern.

![Reiter „Tasten“ mit der Belegung für Bewegung und Kamera](docs/bilder/tasten.png)

Beendet der Host das Spiel, schließt sich splitplay bei allen Mitspielern von selbst.

## Verbindung

| Art | Host braucht | Mitspieler gibt ein |
|---|---|---|
| **VPN** ([Tailscale](https://tailscale.com), ZeroTier) | beide im selben VPN, oder bei Tailscale den PC teilen | VPN-IP des Hosts |
| **Portfreigabe** | UDP **47800–47804** im Router auf den Host-PC | öffentliche IP des Hosts |
| **Beitritts-Code** | einen [Relay-Server](docs/HANDBUCH.md#relay-server-selbst-hosten) | Code + Relay-Adresse |

Beim Beitritts-Code versuchen Host und Mitspieler zuerst, sich **direkt** zu verbinden (Hole Punching, klappt bei den meisten Heimroutern). Nur wenn das nicht geht, laufen die Daten über den Relay. Den Relay hostet man selbst: eine Python-Datei, ein UDP-Port, auch hinter CGNAT über playit.gg.

**Bandbreite:** ~12 Mbit/s Upload beim Host pro Mitspieler (einstellbar).

## Welche Spiele?

Splitscreen-Spiele mit Controller-Unterstützung. Der Starter zeigt nur Spiele mit der Steam-Kategorie „Geteilter Bildschirm/Splitscreen“, „Alle Spiele zeigen“ zeigt den Rest.

Getestet: **My Little Universe** (Proton) mit 4 Spielern. Jeder Stream zeigt genau einen Spieler.

Spiele mit Anti-Cheat (Easy Anti-Cheat, BattlEye) können virtuelle Controller ablehnen. Für kompetitive Online-Spiele ist splitplay nicht gedacht.

## Leistung

4 Spieler in 1080p heißt, das Spiel rendert in 4K. Ruckelt es, „Bild pro Spieler“ auf 900p oder 720p stellen.

Beispiel RX 570, My Little Universe, 4 Spieler: 1080p ~31 fps, **720p 60 fps**.

Zum Kodieren nimmt splitplay automatisch das Schnellste, was da ist (NVENC, VAAPI, QSV, x264).

## Stand

| | |
|---|---|
| ✅ | 4 Spieler mit Testbild und mit echtem Spiel (lokal), 60 fps pro Stream |
| ✅ | Mitspieler-Laptop im Heimnetz: IP, Code direkt und Code über Relay, jeweils 60 fps |
| ✅ | Relay hinter CGNAT über playit.gg |
| ⏳ | Zwei echte Haushalte über das Internet |
| ⏳ | Windows-Mitspieler, Ton beim Mitspieler |
| ❌ | Windows als Host (kein gamescope) |

## Probleme?

- **„Keine Tastatur/Maus gefunden“ (Linux):** `sudo usermod -aG input $USER`, dann ab- und wieder anmelden.
- **Schwarzes Bild bei mehreren Grafikkarten:** siehe [Handbuch](docs/HANDBUCH.md#mehrere-grafikkarten).
- **`nvh264enc` fehlt trotz NVIDIA-Karte:** GStreamer-Cache löschen: `rm ~/.cache/gstreamer-1.0/registry.x86_64.bin`
- **Mitspieler hört sich selbst im Discord-Call:** Der Host schickt den PC-Ton mit. `--no-audio` oder Discord auf ein anderes Ausgabegerät.
- **Mehr Details:** Log im Starter unten, oder `~/.cache/splitplay/launcher.log`. `SPLITPLAY_DEBUG=1` zeigt die GStreamer-Pipeline.

Alles Weitere – Kommandozeile, Optionen, Relay hosten, Technik – im **[Handbuch](docs/HANDBUCH.md)**.

## Lizenz

[GPL-3.0](LICENSE) © 2026 Epiklal

splitplay ist unabhängig und steht in keiner Verbindung zu Valve oder Steam.
