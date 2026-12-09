#!/bin/sh
# Baut das Debian-Quellpaket (fuer mentors.debian.net) und prueft es mit lintian - in einem
# Debian-unstable-Container, unabhaengig vom eigenen System.
#
#   DEBFULLNAME="Vorname Nachname" DEBEMAIL="du@example.org" ITP=1234567 packaging/build-debian-source.sh [VERSION]
#
# VERSION muss als Tag vX.Y.Z auf GitHub existieren (Standard: neuester Tag).
# Ergebnis in dist/debian/: .dsc, .orig.tar.gz, .debian.tar.xz, .changes, .deb und lintian.txt
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$HERE")
VERSION=${1:-$(git -C "$ROOT" describe --tags --abbrev=0 | sed 's/^v//')}
NAME=${DEBFULLNAME:-Epiklal}
MAIL=${DEBEMAIL:-$(git -C "$ROOT" config user.email)}
ITP=${ITP:-0000000}
OUT="$ROOT/dist/debian"
rm -rf "$OUT"; mkdir -p "$OUT"

# Original-Quellen genau so, wie GitHub sie fuer den Tag ausliefert
git -C "$ROOT" archive --format=tar.gz --prefix="splitplay-$VERSION/" "v$VERSION" > "$OUT/splitplay_$VERSION.orig.tar.gz"
cp -r "$HERE/debian-official/debian" "$OUT/debian"
sed -i "s|@MAINTAINER@|$NAME <$MAIL>|; s|@ITP@|$ITP|" "$OUT/debian/control" "$OUT/debian/changelog"
sed -i "1s/([^)]*)/($VERSION-1)/" "$OUT/debian/changelog"

docker run --rm -v "$OUT:/b" -w /b -e HOST_UID="$(id -u)" debian:sid sh -ec '
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq >/dev/null
    apt-get install -y -qq --no-install-recommends build-essential debhelper dh-python python3 lintian \
        dpkg-dev fakeroot appstream desktop-file-utils >/dev/null
    tar xf splitplay_*.orig.tar.gz
    cd splitplay-*/ && rm -rf debian && cp -r ../debian debian
    dpkg-buildpackage -us -uc -sa >../build.log 2>&1 || { tail -30 ../build.log; exit 1; }
    cd ..
    lintian --info --display-info --pedantic --tag-display-limit 0 ./*.changes > lintian.txt 2>&1 || true
    appstreamcli validate --no-net splitplay-*/debian/io.github.epiklal.splitplay.metainfo.xml >> lintian.txt 2>&1 || true
    desktop-file-validate splitplay-*/debian/splitplay.desktop >> lintian.txt 2>&1 || true
    rm -rf splitplay-*/ debian
    chown -R "$HOST_UID" /b
'
ls -1 "$OUT"
echo "--- lintian:"; cat "$OUT/lintian.txt"
