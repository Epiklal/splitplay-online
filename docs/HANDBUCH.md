# splitplay – Handbuch

Alles, was über den Schnellstart in der [README](../README.md) hinausgeht.

- [Ohne Fenster (Kommandozeile)](#ohne-fenster-kommandozeile)
- [Host-Optionen](#host-optionen)
- [Von Hand starten (ohne Starter)](#von-hand-starten-ohne-starter)
- [Mehrere Grafikkarten](#mehrere-grafikkarten)
- [gamescope installieren](#gamescope-installieren)
- [Relay-Server selbst hosten](#relay-server-selbst-hosten)
- [Ohne gamescope: sichtbares Fenster aufnehmen](#ohne-gamescope-sichtbares-fenster-aufnehmen)
- [kb2pad allein mit Steam Remote Play Together](#kb2pad-allein-mit-steam-remote-play-together)
- [Wie splitplay intern funktioniert](#wie-splitplay-intern-funktioniert)

---

## Ohne Fenster (Kommandozeile)

```bash
python3 splitplay/launcher.py games                     # Splitscreen-Spiele auflisten (--all: alle)
python3 splitplay/launcher.py play "My Little Universe" --players 4 --quality 720p
python3 splitplay/launcher.py join 100.64.0.5           # per IP
python3 splitplay/launcher.py join KATZE-MOND-4821           # per Code (Relay aus den Einstellungen)
python3 splitplay/launcher.py remove "My Little Universe"   # Startoption wieder entfernen
```

Direkt, ohne Starter:
```bash
python3 splitplay/host.py --players 4 [--relay meinserver.de:47850]
python3 splitplay/guest.py <IP-des-Hosts>
python3 splitplay/guest.py KATZE-MOND-4821 --relay meinserver.de:47850
```

## Host-Optionen

| Option | Wofür |
|---|---|
| `--players 2/3/4` | Anzahl Spieler inkl. Host |
| `--layout 2h / 2v / 4` | Aufteilung: nebeneinander / übereinander / Viertel. Standard: 2h bei 2 Spielern, sonst 4. **Prüfen, wie das Spiel teilt!** |
| `--no-play` | Host spielt nicht mit, alle Plätze gehen an Gäste |
| `--bitrate 12000` | kbit/s pro Gast. Bei schwachem Upload kleiner, z.B. 6000 |
| `--srt-latency 60` | ms Puffer gegen Paketverluste. Bei guter Leitung 30–40, bei wackliger 100+ |
| `--relay HOST[:PORT]` | Beitritts-Code über einen Relay-Server |
| `--no-direct` | mit `--relay`: kein Hole Punching, alles über den Relay |
| `--source test` | Testbild statt Spiel, zum Ausprobieren der Verbindung |
| `--source portal` | Statt gamescope ein sichtbares Fenster aufnehmen (Linux, Auswahldialog) |
| `--no-audio` | Ton nicht mitschicken |
| `--stats` | Bildraten alle 5 s anzeigen |

`SPLITPLAY_DEBUG=1` vor den Befehl setzen zeigt die komplette GStreamer-Pipeline und genauere Fehler.

## Von Hand starten (ohne Starter)

1. **Spiel beim Host in gamescope starten** (Steam → Spiel → Eigenschaften → Startoptionen):
   ```
   gamescope --backend headless -W 3840 -H 2160 -w 3840 -h 2160 -r 60 -- %command%
   ```
   Für 2 Spieler nebeneinander: `-W 3840 -H 1080 -w 3840 -h 1080`.
   Achtung: Mit dieser Startoption läuft das Spiel immer unsichtbar. Der Starter benutzt stattdessen den
   Wrapper `splitplay-run`, der gamescope nur einschaltet, wenn splitplay das Spiel startet.
2. **Host starten.** Das geht auch vor dem Spiel: Der Host wartet auf gamescope und beendet sich, wenn das Spiel geschlossen wird.
   ```bash
   python3 splitplay/host.py --players 4
   ```
3. **Mitspieler treten bei:** `python3 splitplay/guest.py <IP-des-Hosts>`. Jeder bekommt den nächsten freien Platz. Sind alle belegt, kommt „Das Spiel ist voll.“

## Mehrere Grafikkarten

gamescope **und** das Spiel müssen auf derselben Grafikkarte laufen, sonst bleibt das Bild schwarz.
Mit dem proprietären NVIDIA-Treiber hat gamescope im Test gar kein Bild geliefert (GTX 750 Ti).
Der Starter wählt automatisch AMD/Intel vor NVIDIA und setzt alles Nötige. Von Hand (ID aus `vulkaninfo --summary`, vendorID:deviceID):

```
MESA_VK_DEVICE_SELECT=1002:67df MESA_VK_DEVICE_SELECT_FORCE_DEFAULT_DEVICE=1 DRI_PRIME=1002:67df gamescope --backend headless --prefer-vk-device 1002:67df -W 3840 -H 2160 -w 3840 -h 2160 -r 60 -- %command%
```

Nicht `DXVK_FILTER_DEVICE_NAME` benutzen: Damit hat DXVK im Test gar keine Karte mehr gefunden.

Fester Wert im Starter: in `~/.config/splitplay/launcher.json` `"gpu": "1002:67df"` eintragen.

## gamescope installieren

- **Arch / Manjaro / SteamOS:** `sudo pacman -S gamescope`
- **Fedora / Bazzite / Nobara:** `sudo dnf install gamescope` (bei Bazzite schon dabei)
- **Ubuntu 24.04+:** `sudo apt install gamescope`
- **Debian 13:** gamescope liegt in `trixie-backports`, Bereich **contrib**.
  ```bash
  grep -rl trixie-backports /etc/apt/sources.list /etc/apt/sources.list.d/   # Datei finden
  sudo sed -i 's/trixie-backports main$/trixie-backports main contrib/' /etc/apt/sources.list.d/trixie-backports.list
  sudo apt update && sudo apt install -t trixie-backports gamescope
  ```
  Bei `.sources`-Dateien (deb822) die Zeile `Components: main` auf `Components: main contrib` ändern.

## Relay-Server selbst hosten

Der Relay vermittelt Beitritts-Codes. Er ist eine einzelne Python-Datei ohne Abhängigkeiten ([splitplay/relay.py](../splitplay/relay.py)) und braucht nur **einen UDP-Port** (Standard 47850).

```bash
python3 relay.py                 # zum Ausprobieren
python3 relay.py --port 5000     # anderer Port
```

Als Dienst mit systemd (Vorlage: [splitplay/splitplay-relay.service](../splitplay/splitplay-relay.service)):
```bash
sudo cp splitplay/relay.py /opt/splitplay-relay.py
sudo cp splitplay/splitplay-relay.service /etc/systemd/system/
sudo systemctl enable --now splitplay-relay
sudo ufw allow 47850/udp
```

**Wo hosten?**
- **VPS mit eigener IPv4** (ab ~4 €/Monat): am zuverlässigsten.
- **Heimserver mit Portfreigabe:** UDP 47850 im Router weiterleiten. Mit dynamischer IP zusätzlich DynDNS einrichten.
- **Heimserver ohne öffentliche IPv4** (CGNAT, DS-Lite): Portfreigabe geht nicht, und ein Cloudflare-Tunnel kann kein UDP. Lösung **playit.gg** (kostenlos, kann UDP):
  ```bash
  curl -fsSL https://playit-cloud.github.io/ppa/key.gpg | sudo gpg --dearmor -o /etc/apt/trusted.gpg.d/playit.gpg
  echo "deb [signed-by=/etc/apt/trusted.gpg.d/playit.gpg] https://playit-cloud.github.io/ppa/data ./" | sudo tee /etc/apt/sources.list.d/playit-cloud.list
  sudo apt update && sudo apt install playit
  sudo playit setup        # zeigt einen Link zum Verknüpfen mit deinem playit-Konto
  ```
  Dann auf playit.gg einen **UDP-Tunnel** auf `127.0.0.1:47850` anlegen. Die angezeigte Adresse (z.B. `xyz.joinmc.link:12345`) ist die Relay-Adresse.
- **Eigene Domain:** einen **CNAME** (z.B. `relay.deinedomain.de` → VPS oder playit-Adresse). Bei Cloudflare unbedingt **„Nur DNS“** (graue Wolke), sonst kommt kein UDP durch.

**Was der Relay weiß:** nur die Codes laufender Spiele (30 s nach dem Ende vergessen) und die Adressen der Teilnehmer. Er speichert nichts auf der Festplatte und leitet Pakete nur innerhalb einer Sitzung weiter.

**Bandbreite:** Klappt die direkte Verbindung, läuft fast nichts über den Relay. Sonst ~12 Mbit/s rein und raus pro Mitspieler.

**STUN:** Hinter playit oder ähnlichen Tunneln sieht der Relay nicht die echten Adressen der Spieler. Deshalb fragt splitplay die eigene Internet-Adresse per STUN ab (Cloudflare, Ersatz Google). Gesendet wird nur die Anfrage „wie lautet meine Adresse?“.

## Ohne gamescope: sichtbares Fenster aufnehmen

Mit `--source portal` nimmt der Host ein Fenster auf (Linux, über den Bildschirmfreigabe-Dialog). Nachteile:
- Das Fenster muss sichtbar sein und darf seine Größe nicht ändern, sonst bricht die Aufnahme ab.
- Unity-Spiele unter Proton begrenzen das Fenster auf die Monitorgröße. Abhilfe: virtueller Wine-Desktop in `steamapps/compatdata/<AppId>/pfx/user.reg` (nur bei beendetem Spiel):
  ```
  [Software\\Wine\\Explorer]
  "Desktop"="Default"

  [Software\\Wine\\Explorer\\Desktops]
  "Default"="3840x1080"
  ```
  Dazu die Startoptionen `-screen-width 3840 -screen-height 1080 -screen-fullscreen 0 -popupwindow`.

## kb2pad allein mit Steam Remote Play Together

`kb2pad` (Tastatur + Maus → virtueller Xbox-Controller) funktioniert auch ohne splitplay, zum Beispiel mit Steam Remote Play Together. Dann sieht allerdings jeder das ganze, verkleinerte Splitscreen-Bild.

```bash
python3 kb2pad/kb2pad.py            # F8 schaltet um
python3 kb2pad/kb2pad.py --debug    # zeigt den Namen jeder gedrückten Taste
python3 kb2pad/kb2pad.py --list-devices
```

1. Der Host startet das Spiel und lädt den Freund über das Steam-Overlay ein.
2. Der Host erlaubt dem Gast **Controller**. Tastatur/Maus für den Gast am besten **aus**, sonst kommen Eingaben doppelt an.
3. Der Gast startet kb2pad und drückt im Spiel F8.

Windows braucht für einen lokalen virtuellen Controller den [ViGEmBus-Treiber](https://github.com/nefarius/ViGEmBus/releases) und `pip install vgamepad`.

## Wie splitplay intern funktioniert

```
Host:  gamescope (unsichtbar, z.B. 3840x2160) ─► PipeWire ─► zuschneiden ┬─► Viertel 1 ─► Vollbild beim Host
                                                                         ├─► Viertel 2 ─► H.264 ─► SRT ─► Gast 2
                                                                         ├─► Viertel 3 ─► H.264 ─► SRT ─► Gast 3
                                                                         └─► Viertel 4 ─► H.264 ─► SRT ─► Gast 4
       virtuelle Controller 1-4 ◄── kb2pad (Host) / UDP ◄── kb2pad (Gäste)
```

- **Spiel starten:** Der Starter trägt `splitplay-run %command%` in die Steam-Startoptionen ein. Ohne splitplay startet das Spiel normal. Mit splitplay legt der Starter vorher eine Sitzungsdatei an, und der Wrapper startet das Spiel in `gamescope --backend headless`.
- **Bild:** GStreamer nimmt gamescopes PipeWire-Ausgabe auf, schneidet pro Spieler aus (`videocrop`) und kodiert H.264 (NVENC, VAAPI, QSV, Media Foundation oder x264 – das Schnellste wird gewählt). Übertragen wird per SRT in MPEG-TS, Ton als Opus.
- **F9-Übersicht:** Statt des Ausschnitts wird das ganze Bild auf dieselbe Größe verkleinert. Der Encoder merkt davon nichts.
- **Eingaben:** Gäste schicken ihren Controller-Zustand ~125× pro Sekunde per UDP. Der Host setzt ihn in virtuelle Xbox-360-Controller um (Linux uinput, Windows ViGEmBus).
- **Ports:** UDP 47800 (Beitreten + Eingaben), SRT 47801–47804 (Video pro Spieler), Relay 47850.
- **Schutz:** Jeder Gast bekommt beim Beitreten ein eigenes SRT-Passwort (Video verschlüsselt, nur für seinen Platz) und schickt ein geheimes Kennwort mit jedem Controller-Paket, sodass niemand fremde Plätze steuern kann. Der Relay lässt pro Absender nur etwa einen falschen Code pro Sekunde zu (hinter playit.gg für alle zusammen). Host und Gäste brauchen deshalb dieselbe splitplay-Version.
- **Beitritts-Code:** `tunnel.py` verpackt alle Pakete mit Gast-ID und Kanal. Direkter Weg per Hole Punching (STUN + Heimnetz-Adressen), sonst über `relay.py`.

## Neue Version veröffentlichen (apt-Paket)

Ein Versions-Tag baut automatisch das `.deb`, legt es in die apt-Paketquelle (GitHub Pages, Branch `gh-pages`) und an ein GitHub-Release:
```bash
git tag v1.0.1 && git push origin v1.0.1
```
Lokal bauen und ansehen: `packaging/build-deb.sh 1.0.1` (Ergebnis in `dist/`). Signiert wird mit dem Secret `APT_SIGNING_KEY`;
der öffentliche Schlüssel liegt in `packaging/splitplay-archive.gpg`.
