#!/usr/bin/env python3
"""Render data/soundboard.svg into the app icons of the Windows and macOS builds.

    python packaging/desktop/make_icons.py --out build/desktop/icons

Writes:
    poundsad.ico    Windows: 16, 20, 24, 32, 40, 48, 64, 128 and 256 px, PNG-compressed entries
    poundsad.icns   macOS: 16 to 1024 px (16@1x ... 512@2x); made with ``iconutil`` from a
                    ``poundsad.iconset`` when it exists (macOS), else written directly
    poundsad.png    512 px, for anything else

Only PySide6 (QtSvg + QImage) and the standard library: the ICO and ICNS containers are simple
enough to write by hand (a header plus a table of PNG images), which also works on Linux.
"""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")   # no display needed

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt  # noqa: E402
from PySide6.QtGui import QGuiApplication, QImage, QPainter  # noqa: E402
from PySide6.QtSvg import QSvgRenderer  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SVG = ROOT / "data" / "soundboard.svg"

ICO_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
# iconset file name -> (pixels, ICNS chunk type). PNG chunk types, macOS 10.7+.
ICONSET = {
    "icon_16x16.png": (16, b"icp4"),
    "icon_16x16@2x.png": (32, b"ic11"),
    "icon_32x32.png": (32, b"icp5"),
    "icon_32x32@2x.png": (64, b"ic12"),
    "icon_128x128.png": (128, b"ic07"),
    "icon_128x128@2x.png": (256, b"ic13"),
    "icon_256x256.png": (256, b"ic08"),
    "icon_256x256@2x.png": (512, b"ic14"),
    "icon_512x512.png": (512, b"ic09"),
    "icon_512x512@2x.png": (1024, b"ic10"),
}


def render(renderer: QSvgRenderer, size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    return img


def png_bytes(img: QImage) -> bytes:
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    if not img.save(buf, "PNG"):
        raise RuntimeError("Qt could not encode a PNG")
    buf.close()
    return bytes(data.data())


def ico_bytes(pngs: dict[int, bytes]) -> bytes:
    """ICO container: ICONDIR + one ICONDIRENTRY per image + the PNG data (Windows Vista+)."""
    sizes = sorted(pngs)
    out = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))   # reserved, type 1 = icon, count
    offset = 6 + 16 * len(sizes)
    for s in sizes:
        data = pngs[s]
        dim = 0 if s >= 256 else s                             # 0 means 256
        out += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    for s in sizes:
        out += pngs[s]
    return bytes(out)


def icns_bytes(chunks: list[tuple[bytes, bytes]]) -> bytes:
    """ICNS container: 'icns' + total length, then (type, length incl. 8-byte header, data)."""
    body = b"".join(t + struct.pack(">I", len(d) + 8) + d for t, d in chunks)
    return b"icns" + struct.pack(">I", len(body) + 8) + body


def write(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    print(f"wrote {path} ({len(data) / 1024:.0f} KiB)")


def make_icons(out: Path, svg: Path = SVG, use_iconutil: bool | None = None) -> dict[str, Path]:
    app = QGuiApplication.instance() or QGuiApplication(sys.argv[:1])   # noqa: F841 (fonts, DPR)
    renderer = QSvgRenderer(str(svg))
    if not renderer.isValid():
        raise SystemExit(f"cannot read {svg}")
    out.mkdir(parents=True, exist_ok=True)
    cache: dict[int, bytes] = {}

    def png(size: int) -> bytes:
        if size not in cache:
            cache[size] = png_bytes(render(renderer, size))
        return cache[size]

    paths = {"ico": out / "poundsad.ico", "icns": out / "poundsad.icns", "png": out / "poundsad.png"}
    write(paths["ico"], ico_bytes({s: png(s) for s in ICO_SIZES}))
    write(paths["png"], png(512))

    if use_iconutil is None:
        use_iconutil = sys.platform == "darwin" and shutil.which("iconutil") is not None
    if use_iconutil:
        with tempfile.TemporaryDirectory() as tmp:
            iconset = Path(tmp) / "poundsad.iconset"
            iconset.mkdir()
            for name, (size, _t) in ICONSET.items():
                (iconset / name).write_bytes(png(size))
            subprocess.run(["iconutil", "-c", "icns", "-o", str(paths["icns"]), str(iconset)],
                           check=True)
        print(f"wrote {paths['icns']} (iconutil)")
    else:
        chunks = [(t, png(size)) for _n, (size, t) in ICONSET.items()]
        write(paths["icns"], icns_bytes(chunks))
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("--out", type=Path, required=True, help="output folder")
    ap.add_argument("--svg", type=Path, default=SVG, help=f"source SVG (default {SVG.relative_to(ROOT)})")
    ap.add_argument("--no-iconutil", action="store_true", help="write the .icns directly on macOS too")
    args = ap.parse_args(argv)
    make_icons(args.out.resolve(), args.svg, use_iconutil=False if args.no_iconutil else None)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
