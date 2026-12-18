#!/usr/bin/env python
"""从 concept-c-1024.png 母版生成多尺寸 PNG 与 .ico（Windows 兼容优先）。

为什么要自己拼 ico：
  Windows 的 shell 对「整包都是 PNG 压缩帧」的 ico 支持并不稳定，
  快捷方式图标尤其容易解析失败并回退到宿主 exe 的图标（electron.exe）。
  所以 <=128 的帧一律写成传统 32bpp DIB（含 AND 掩码），只有 256 用 PNG，
  和绝大多数商业软件的 ico 结构一致。

用法：
  ./.venv/Scripts/python.exe design/icons/make-ico.py
产物：
  design/icons/concept-c-{512..16}.png   各尺寸
  design/icons/concept-c.ico             7 帧
  desktop/build/icon-c2.ico              给快捷方式 / 打包用（内容相同）
  desktop/build/icon-{128,256,512}.png   窗口图标、任务栏
"""

from __future__ import annotations

import io
import shutil
import struct
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
MASTER = HERE / "concept-c-1024.png"
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)
PNG_SIZES = (512, 256, 128, 64, 48, 32, 16)
DIB_MAX = 128  # 这个尺寸及以下用 DIB 帧


def dib_frame(im: Image.Image) -> bytes:
    """32bpp BGRA 的 BITMAPINFOHEADER 帧，行序自下而上，尾随 1bpp AND 掩码。"""
    w, h = im.size
    px = im.load()
    rows = []
    for y in range(h - 1, -1, -1):
        row = bytearray()
        for x in range(w):
            r, g, b, a = px[x, y]
            row += bytes((b, g, r, a))
        rows.append(bytes(row))
    xor = b"".join(rows)
    mask_stride = ((w + 31) // 32) * 4
    and_mask = b"\x00" * (mask_stride * h)
    header = struct.pack(
        "<IiiHHIIiiII",
        40, w, h * 2, 1, 32, 0, len(xor) + len(and_mask), 0, 0, 0, 0,
    )
    return header + xor + and_mask


def build_ico(master: Image.Image) -> bytes:
    blobs: list[tuple[int, bytes]] = []
    for size in ICO_SIZES:
        frame = master.resize((size, size), Image.LANCZOS)
        if size <= DIB_MAX:
            blobs.append((size, dib_frame(frame)))
        else:
            buf = io.BytesIO()
            frame.save(buf, format="PNG", optimize=True)
            blobs.append((size, buf.getvalue()))

    head = struct.pack("<HHH", 0, 1, len(blobs))
    offset = 6 + 16 * len(blobs)
    entries = b""
    data = b""
    for size, blob in blobs:
        entries += struct.pack(
            "<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(blob), offset + len(data)
        )
        data += blob
    return head + entries + data


def main() -> None:
    master = Image.open(MASTER).convert("RGBA")
    if master.size != (1024, 1024):
        raise SystemExit(f"母版尺寸不对: {master.size}")

    for size in PNG_SIZES:
        master.resize((size, size), Image.LANCZOS).save(HERE / f"concept-c-{size}.png")

    ico = build_ico(master)
    (HERE / "concept-c.ico").write_bytes(ico)

    build = ROOT / "desktop" / "build"
    build.mkdir(parents=True, exist_ok=True)
    # 注意文件名：Explorer 按「路径」缓存 .lnk 的图标，覆盖同名文件不生效，
    # 所以每次图形有实质变化就换一个文件名（icon.ico → icon-c.ico → icon-c2.ico）。
    (build / "icon-c2.ico").write_bytes(ico)
    for size in (128, 256, 512):
        shutil.copyfile(HERE / f"concept-c-{size}.png", build / f"icon-{size}.png")

    print(f"ok: {len(PNG_SIZES)} 个 PNG + ico {len(ico)} 字节")


if __name__ == "__main__":
    main()
