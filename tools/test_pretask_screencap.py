# -*- coding: utf-8 -*-
"""pretask_landscape screencap 帧解析、PNG 兜底与失败诊断离线单元测试（零第三方依赖）。"""

from __future__ import annotations

from pathlib import Path
import struct
import sys
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import pretask_landscape  # noqa: E402


def _make_raw_frame(w: int, h: int, fmt: int, header_size: int = 12, fill_byte: int = 0x80) -> bytes:
    if header_size == 12:
        header = struct.pack("<III", w, h, fmt)
    elif header_size == 16:
        header = struct.pack("<IIII", w, h, fmt, 0)
    else:
        raise ValueError(f"unsupported header_size={header_size}")
    per_pixel = {1: 4, 2: 4, 3: 3, 4: 2, 5: 4}[fmt]
    payload = bytes([fill_byte]) * (w * h * per_pixel)
    return header + payload


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _encode_png(
    w: int,
    h: int,
    color_type: int,
    rows: list[bytes],
    filter_types: list[int] | None = None,
) -> bytes:
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[color_type]
    stride = w * bpp
    if filter_types is None:
        filter_types = [0] * h
    raw = bytearray()
    prev = bytes(stride)
    for y in range(h):
        row = rows[y]
        ftype = filter_types[y] % 5
        raw.append(ftype)
        if ftype == 0:
            raw.extend(row)
        elif ftype == 1:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                raw.append((row[i] - left) & 0xFF)
        elif ftype == 2:
            for i in range(stride):
                raw.append((row[i] - prev[i]) & 0xFF)
        elif ftype == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                raw.append((row[i] - ((left + prev[i]) >> 1)) & 0xFF)
        elif ftype == 4:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                raw.append((row[i] - _paeth(left, up, up_left)) & 0xFF)
        prev = row

    ihdr = struct.pack(">IIBBBBB", w, h, 8, color_type, 0, 0, 0)
    idat = zlib.compress(bytes(raw))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def test_raw_12b_formats_1_3_4_5():
    for fmt in (1, 3, 4, 5):
        data = _make_raw_frame(16, 9, fmt, header_size=12, fill_byte=0x80)
        res = pretask_landscape.analyze_frame(data)
        assert res is not None, f"fmt={fmt} failed"
        assert res["w"] == 16 and res["h"] == 9
        assert res["fill"] == 1.0
        assert res["bbox_w"] == 16 and res["bbox_h"] == 9


def test_raw_16b_android13_header():
    data = _make_raw_frame(128, 72, fmt=1, header_size=16, fill_byte=0x80)
    res = pretask_landscape.analyze_frame(data)
    assert res is not None
    assert res["w"] == 128 and res["h"] == 72
    assert res["fill"] == 1.0


def test_png_non_black_and_all_filters():
    # 16:9 (16x9) RGBA (color_type=6), 覆盖 filter 0..4
    w, h = 16, 9
    rows = []
    for y in range(h):
        row = bytearray()
        for x in range(w):
            # 交替颜色保证 Sub/Up/Average/Paeth 都有非零差值
            row.extend([(40 + x * 5) & 0xFF, (60 + y * 7) & 0xFF, (80 + x + y) & 0xFF, 255])
        rows.append(bytes(row))
    png = _encode_png(w, h, color_type=6, rows=rows, filter_types=[0, 1, 2, 3, 4, 0, 1, 2, 3])
    res = pretask_landscape.analyze_frame(png)
    assert res is not None
    assert res["w"] == 16 and res["h"] == 9
    assert res["fill"] == 1.0
    assert res["bbox_w"] == 16 and res["bbox_h"] == 9

    # RGB (color_type=2), Gray (color_type=0), Gray+Alpha (color_type=4)
    for color_type, bpp in ((2, 3), (0, 1), (4, 2)):
        c_rows = [bytes([100] * (w * bpp)) for _ in range(h)]
        c_png = _encode_png(w, h, color_type=color_type, rows=c_rows, filter_types=[0, 1, 2, 3, 4, 1, 2, 3, 4])
        c_res = pretask_landscape.analyze_frame(c_png)
        assert c_res is not None and c_res["w"] == 16 and c_res["h"] == 9 and c_res["fill"] == 1.0


def test_png_all_black_fails_preflight_as_black_frame():
    w, h = 16, 9
    black_rows = [bytes([0] * (w * 4)) for _ in range(h)]
    png = _encode_png(w, h, color_type=6, rows=black_rows)
    res = pretask_landscape.preflight_once(png)
    assert res["ok"] is False
    assert "全黑" in res["reason"]
    assert res["w"] == 16 and res["h"] == 9


def test_png_with_adb_daemon_prefix_noise():
    w, h = 16, 9
    rows = [bytes([120] * (w * 3)) for _ in range(h)]
    png = _encode_png(w, h, color_type=2, rows=rows)
    noisy = b"* daemon not running; starting now at tcp:5037\n* daemon started successfully\n" + png
    res = pretask_landscape.analyze_frame(noisy)
    assert res is not None
    assert res["w"] == 16 and res["h"] == 9 and res["fill"] == 1.0


def test_preflight_fallback_to_png_when_raw_corrupted_or_truncated():
    w, h = 128, 72
    rows = [bytes([120] * (w * 4)) for _ in range(h)]
    valid_png = _encode_png(w, h, color_type=6, rows=rows)
    calls = []

    def fake_screencap(png: bool = False):
        calls.append(png)
        if not png:
            # raw 混入杂音且被截断
            pretask_landscape._set_last_diag(b"garbage_raw_header_truncated", "adb warn", "raw")
            return b"garbage_raw_header_truncated"
        pretask_landscape._set_last_diag(valid_png, "", "png")
        return valid_png

    with (
        patch.object(pretask_landscape, "get_orientation", return_value=1),
        patch.object(pretask_landscape, "screencap", side_effect=fake_screencap),
        patch.object(pretask_landscape, "log", lambda *_a, **_k: None),
    ):
        res = pretask_landscape.preflight(retries=1, interval=0)
    assert res["ok"] is True
    assert res["w"] == 128 and res["h"] == 72
    assert calls == [False, True]


def test_all_fail_outputs_diagnostics_without_misleading_aspect_hint():
    logs: list[str] = []

    def fake_screencap(png: bool = False):
        if not png:
            payload = b"BADRAW_NO_FRAME_DATA_1234"
            pretask_landscape._set_last_diag(payload, "raw stderr line", "raw")
            return payload
        payload = b"BADPNG_STILL_BROKEN_5678"
        pretask_landscape._set_last_diag(payload, "png stderr line", "png")
        return payload

    with (
        patch.object(pretask_landscape, "adb_path", return_value="adb.exe"),
        patch.object(pretask_landscape, "adb_serial", return_value="mock-serial"),
        patch.object(pretask_landscape, "run_adb", return_value=(0, "device\n", "")),
        patch.object(pretask_landscape, "verify_device_identity", return_value=True),
        patch.object(pretask_landscape, "get_orientation", return_value=1),
        patch.object(pretask_landscape, "screencap", side_effect=fake_screencap),
        patch.object(pretask_landscape.device_judge, "get_orientation", return_value=1),
        patch.object(pretask_landscape.time, "sleep", lambda *_a, **_k: None),
        patch.object(pretask_landscape, "log", logs.append),
        patch.object(pretask_landscape.sys, "argv", ["pretask_landscape.py", "--check"]),
    ):
        code = pretask_landscape.main()

    assert code == pretask_landscape.EXIT_PREFLIGHT
    joined = "\n".join(logs)
    assert "NonexNone" not in joined
    assert "未知（帧未解析）" in joined
    assert "bytes=24" in joined
    assert "head_hex=" in joined
    assert "把模拟器分辨率切到 16:9 档位" not in joined
    assert "检查模拟器渲染状态" in joined


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("PRETASK_SCREENCAP_OK (%d tests)" % len(tests))
