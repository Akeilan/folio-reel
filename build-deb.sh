#!/bin/sh
# Builds bpss-video_<version>_all.deb from this tree: the Python app (app/) and the icon set (share/).
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(sed -n 's/^Version: //p' "$HERE/packaging/DEBIAN/control")"
APPV="$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$HERE/app/bpss_video/__init__.py")"
[ "$VERSION" = "$APPV" ] || { echo "version mismatch: control $VERSION, app $APPV"; exit 1; }
OUT="${1:-$HERE}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -a "$HERE/packaging/root/." "$STAGE/"
mkdir -p "$STAGE/usr/lib/bpss-video" "$STAGE/usr/share/bpss-video"
cp -a "$HERE/app/bpss_video" "$STAGE/usr/lib/bpss-video/"
find "$STAGE/usr/lib/bpss-video" -name '__pycache__' -prune -exec rm -rf {} +
cp -a "$HERE/share/iconset" "$STAGE/usr/share/bpss-video/"
mkdir -p "$STAGE/usr/share/doc/bpss-video"
cp "$HERE/NOTICE" "$STAGE/usr/share/doc/bpss-video/NOTICE"
mkdir -p "$STAGE/DEBIAN"
cp "$HERE/packaging/DEBIAN/"* "$STAGE/DEBIAN/"
chmod 755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm" "$STAGE/DEBIAN/postrm"
SIZE="$(du -sk "$STAGE" | cut -f1)"
sed -i "s/^Installed-Size: .*/Installed-Size: $SIZE/" "$STAGE/DEBIAN/control"
dpkg-deb --root-owner-group --build -Zxz "$STAGE" "$OUT/bpss-video_${VERSION}_all.deb"
echo "Built $OUT/bpss-video_${VERSION}_all.deb"
