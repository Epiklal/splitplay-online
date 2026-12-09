# splitplay in Debian bringen

Dieser Ordner enthält die Paketierung nach den Debian-Regeln (für die offiziellen Paketquellen).
Das Paket unter `packaging/build-deb.sh` ist davon getrennt: Es ist für die eigene Paketquelle und darf
Dinge, die Debian nicht erlaubt (Gruppe `input` automatisch setzen, eigene Paketquelle eintragen).

## 1. Absicht ankündigen (ITP)

E-Mail an `submit@bugs.debian.org`, als reiner Text:

```
Subject: ITP: splitplay -- play local split-screen games online, each player full-screen
Package: wnpp
Severity: wishlist
Owner: Vorname Nachname <deine@adresse>

* Package name    : splitplay
  Version         : 1.0.0
  Upstream Contact: https://github.com/Epiklal/splitplay-online/issues
* URL             : https://github.com/Epiklal/splitplay-online
* License         : GPL-3
  Programming Lang: Python
  Description     : play local split-screen games online, each player full-screen

splitplay lets friends play local split-screen games from Steam over the
internet. Every player receives only their own part of the picture in full
screen and plays with keyboard and mouse, which become a virtual game
controller on the host. I am the upstream author and will maintain the
package; I am looking for a sponsor.
```

Die Antwort enthält eine Fehlernummer (z.B. `#1234567`) – das ist die ITP-Nummer.

## 2. Quellpaket bauen und prüfen

```bash
DEBFULLNAME="Vorname Nachname" DEBEMAIL="deine@adresse" ITP=1234567 packaging/build-debian-source.sh
```

Baut in einem Debian-unstable-Container (Docker) und legt alles in `dist/debian/`, inklusive `lintian.txt`.
Die E-Mail-Adresse muss echt sein: Debian schickt Fehlerberichte dorthin.

## 3. Signieren und auf mentors.debian.net hochladen

Konto auf <https://mentors.debian.net> anlegen und dort den eigenen GPG-Schlüssel hinterlegen, dann:

```bash
cd dist/debian
debsign -k DEINE-SCHLUESSEL-ID splitplay_1.0.0-1_source.changes   # vorher: dpkg-genchanges -S
dput mentors splitplay_1.0.0-1_source.changes
```

## 4. Sponsor suchen

Auf mentors.debian.net einen „RFS“ (Request for Sponsorship) erstellen – die Seite erzeugt den Text, der als
Fehlerbericht gegen das Pseudo-Paket `sponsorship-requests` geschickt wird. Fragen der Sponsoren beantworten,
Änderungen einarbeiten, neu hochladen. Hilfreich: Debian Games Team (<https://wiki.debian.org/Games/Team>).
