#!/bin/sh
# Baut das Debian/Ubuntu-Paket:  packaging/build-deb.sh [VERSION] [AUSGABE-ORDNER]
# Ohne VERSION wird sie aus git abgeleitet (z.B. 0.0.0+git7bbdc35).
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(dirname "$HERE")
VERSION=${1:-0.0.0+git$(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo local)}
OUT=${2:-$ROOT/dist}

STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
LIB="$STAGE/usr/lib/splitplay"

mkdir -p "$LIB/splitplay/assets" "$LIB/kb2pad" "$STAGE/usr/bin" "$STAGE/DEBIAN" \
         "$STAGE/usr/share/applications" "$STAGE/usr/share/icons/hicolor/256x256/apps" \
         "$STAGE/usr/lib/udev/rules.d" "$STAGE/usr/share/doc/splitplay"

cp "$ROOT"/splitplay/*.py "$ROOT/splitplay/splitplay-run" "$ROOT/splitplay/splitplay-relay.service" "$LIB/splitplay/"
cp "$ROOT"/splitplay/assets/* "$LIB/splitplay/assets/"
cp "$ROOT"/kb2pad/*.py "$ROOT/kb2pad/config.toml" "$LIB/kb2pad/"
chmod 755 "$LIB/splitplay/splitplay-run"

cat > "$STAGE/usr/bin/splitplay" <<'SH'
#!/bin/sh
exec python3 /usr/lib/splitplay/splitplay/launcher.py "$@"
SH
chmod 755 "$STAGE/usr/bin/splitplay"

cp "$HERE/splitplay.desktop" "$STAGE/usr/share/applications/"
cp "$ROOT/splitplay/assets/splitplay.png" "$STAGE/usr/share/icons/hicolor/256x256/apps/"
cp "$HERE/60-splitplay-uinput.rules" "$STAGE/usr/lib/udev/rules.d/"
cp "$ROOT/LICENSE" "$STAGE/usr/share/doc/splitplay/copyright"

# Paketquelle gleich mit einrichten, damit "apt upgrade" kuenftige Versionen holt
if [ -f "$HERE/splitplay-archive.gpg" ]; then
    # (postinst legt /etc/apt/sources.list.d/splitplay.sources daraus an, falls sie fehlt - kein conffile,
    #  damit es keine Rueckfrage gibt, wenn jemand die Quelle vorher von Hand eingetragen hat)
    mkdir -p "$STAGE/usr/share/keyrings" "$STAGE/usr/share/splitplay"
    cp "$HERE/splitplay-archive.gpg" "$STAGE/usr/share/keyrings/splitplay-archive.gpg"
    cp "$HERE/splitplay.sources" "$STAGE/usr/share/splitplay/splitplay.sources"
fi

SIZE=$(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)
sed -e "s/@VERSION@/$VERSION/" -e "s/@SIZE@/$SIZE/" "$HERE/debian/control" > "$STAGE/DEBIAN/control"
install -m 755 "$HERE/debian/postinst" "$STAGE/DEBIAN/postinst"
install -m 755 "$HERE/debian/postrm" "$STAGE/DEBIAN/postrm"

find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE/usr" -type f -exec chmod go-w {} +
find "$STAGE/usr" -type f ! -perm -u+x -exec chmod 644 {} +

mkdir -p "$OUT"
DEB="$OUT/splitplay_${VERSION}_all.deb"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$DEB" >/dev/null
echo "$DEB"
