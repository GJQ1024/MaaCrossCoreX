# -*- coding: utf-8 -*-
"""角斗场 CLEAR 通关章 ColorMatch 阈值的可复现取证（只用 numpy + PIL，不依赖 cv2）。

为什么存在：pipeline 里 「角斗场_通关章识别」 用 ColorMatch 判定本卡是否已通关，
count 阈值必须能复跑验证。旧脚本依赖 cv2，而 sandbox venv 与系统 Python 3.13
都没有可用的 cv2，等于没证据。本脚本用 PIL 读图 + numpy 复现同一条掩码：

    ColorMatch(method=4) 的通道顺序是 R,G,B（MaaFw 内部图是 BGR，
    cvtColor(BGR->RGB) 之后 lower/upper 逐通道比较），故掩码为
        (lower[0] <= R <= upper[0]) & (lower[1] <= G <= upper[1]) & (lower[2] <= B <= upper[2])

用到的几何（与 agent/jdc_route_push.py 一致）：
- 关卡卡点击点网格：x = 222 + 370c、y = 170 + 153r（3x3）
- 章 ROI 相对点击点：[150, -8, 100, 100]（JDC_CLEAR_STAMP_WINDOW）
- CLEAR 章圆心相对点击点：+190,+32，描边半径 24（live-1512 上网格搜索最优点，
  圆上命中率 0.94；用来做 POS/NEG 标注）

用法：
    python tools/probe_jdc_clear_stamp.py --dir .tmp/jdc_verify --dir "E:/MAA-screenshots/2026-11-20/角斗场"
    python tools/probe_jdc_clear_stamp.py --frames f1.png f2.png --out sandbox/clear_stamp_probe

输出：列表页门控统计、POS/NEG 计数分布（min/p1/median/max/样本数）、
分离度算式（POSmin/NEGmax、count/NEGmax、POSmin/count），以及极值窗口坐标与对照 montage。
"""

from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

APP_DIR = Path(__file__).resolve().parent.parent

# ---- 与 pipeline 节点 / agent 常量保持一致（改一处要三处一起改）----
LOWER = (0, 151, 151)
UPPER = (170, 255, 255)
DEFAULT_COUNT = 710
SLOT_X0, SLOT_DX = 222, 370
SLOT_Y0, SLOT_DY = 170, 153
# 「回合N」徽标：槽位左上角，用来判断这一帧是不是关卡列表页
BADGE_X0, BADGE_Y0 = 196, 137
BADGE_W, BADGE_H = 62, 24
BADGE_BAND = {
    "r": (85, 145),
    "g": (85, 145),
    "b": (160, 225),
    "min_chroma": 45,  # B - R 与 B - G 的下限
}
BADGE_MIN_SLOTS = 5
BADGE_MIN_FRAC = 0.15
# CLEAR 章（相对点击点）
STAMP_DX, STAMP_DY, STAMP_W, STAMP_H = 150, -8, 100, 100
RING_DX, RING_DY, RING_R = 190, 32, 24
RING_SAMPLES = 144
RING_MIN_COVERAGE = 0.75
RING_POS_COVERAGE = 0.85
RING_NEG_COVERAGE = 0.20
RING_PROBE_MIN_COUNT = 120
CLICK_DY_FROM_BADGE = 21.0


def load_rgb(path):
    """PIL 读图统一成 RGB ndarray（不经过 cv2）。"""
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"))


def color_mask(image):
    """ColorMatch 掩码：R/G/B 各自闭区间。"""
    r = image[:, :, 0].astype(np.int16)
    g = image[:, :, 1].astype(np.int16)
    b = image[:, :, 2].astype(np.int16)
    return (
        (r >= LOWER[0]) & (r <= UPPER[0])
        & (g >= LOWER[1]) & (g <= UPPER[1])
        & (b >= LOWER[2]) & (b <= UPPER[2])
    )


def badge_frac(image, x, y):
    """徽标槽位里「紫蓝底色」像素占比（判定关卡列表页用）。"""
    blk = image[y:y + BADGE_H, x:x + BADGE_W].astype(np.int16)
    if blk.size == 0:
        return 0.0
    r, g, b = blk[:, :, 0], blk[:, :, 1], blk[:, :, 2]
    band = (
        (r >= BADGE_BAND["r"][0]) & (r <= BADGE_BAND["r"][1])
        & (g >= BADGE_BAND["g"][0]) & (g <= BADGE_BAND["g"][1])
        & (b >= BADGE_BAND["b"][0]) & (b <= BADGE_BAND["b"][1])
        & ((b - r) >= BADGE_BAND["min_chroma"])
        & ((b - g) >= BADGE_BAND["min_chroma"])
    )
    return float(band.mean())


def badge_center(image, slot_x, slot_y):
    """在预期槽位 ±60px 内找「回合N」徽标，返回 (底色占比, 质心) 或 (占比, None)。

    必须「找」不能钉死：卡片会整体横向偏移（滚动/不同模式），
    而 agent 的点击点来自 OCR 读到的「回合」「标签」文字框中心，不是固定网格。
    """
    best = (0.0, slot_x)
    for dx in range(-60, 61, 2):
        x = slot_x + dx
        if x < 0 or x + BADGE_W > image.shape[1]:
            continue
        frac = badge_frac(image, x, slot_y)
        if frac > best[0]:
            best = (frac, x)
    frac, x = best
    if frac < BADGE_MIN_FRAC:
        return frac, None
    blk = image[slot_y:slot_y + BADGE_H, x:x + BADGE_W].astype(np.int16)
    r, g, b = blk[:, :, 0], blk[:, :, 1], blk[:, :, 2]
    band = (
        (r >= BADGE_BAND["r"][0]) & (r <= BADGE_BAND["r"][1])
        & (g >= BADGE_BAND["g"][0]) & (g <= BADGE_BAND["g"][1])
        & (b >= BADGE_BAND["b"][0]) & (b <= BADGE_BAND["b"][1])
        & ((b - r) >= BADGE_BAND["min_chroma"])
        & ((b - g) >= BADGE_BAND["min_chroma"])
    )
    ys, xs = np.nonzero(band)
    if xs.size == 0:
        return frac, (x + BADGE_W / 2.0, slot_y + BADGE_H / 2.0)
    return frac, (x + float(xs.mean()), slot_y + float(ys.mean()))


def slot_click_points(image):
    """9 个卡位里能读到「回合N」徽标的，按「徽标质心 + 21px」还原点击点。

    +21px 依据：实测徽标框 y=137..161（中心 149），标签框中心 y≈170。
    """
    points = []
    for r in range(3):
        for c in range(3):
            frac, center = badge_center(
                image,
                BADGE_X0 + SLOT_DX * c,
                BADGE_Y0 + SLOT_DY * r
            )
            if center is None:
                continue
            points.append((c, r, center[0], center[1] + CLICK_DY_FROM_BADGE))
    return points


def stamp_count(mask, cx, cy):
    x = cx + STAMP_DX
    y = cy + STAMP_DY
    return int(mask[y:y + STAMP_H, x:x + STAMP_W].sum())


def ring_coverage(mask, cx, cy, dx, dy, radius, samples=RING_SAMPLES):
    """圆上采样点的命中率（CLEAR 章是描边环）。"""
    hits = 0
    for i in range(samples):
        theta = 2.0 * math.pi * i / samples
        x = int(round(cx + dx + radius * math.cos(theta)))
        y = int(round(cy + dy + radius * math.sin(theta)))
        if 0 <= y < mask.shape[0] and 0 <= x < mask.shape[1] and mask[y, x]:
            hits += 1
    return hits / float(samples)


def best_ring(mask, cx, cy):
    """在窗口内搜索最像 CLEAR 章的那个环。

    为什么不能钉死 (+190,+32)：卡片布局会整体偏移（横向滚动、不同模式），
    点击点来自 OCR 的「回合N」文字中心，章的相对位置随布局一起移动。
    钉死偏移会把真章窗口误标成 NEG（实测 071136-0120 就因此报了 1447 的假负样本）。
    """
    best = (0.0, RING_DX, RING_DY, RING_R)
    # 搜索范围要比「章的理论偏移」宽得多：卡片整体偏移时
    # 章可能落在点击点 +120..+240 之间，窗口只会截到环的一部分。
    for dx in range(100, 251, 6):
        for dy in range(-30, 79, 6):
            for radius in (23, 25):
                score = ring_coverage(mask, cx, cy, dx, dy, radius, 24)
                if score > best[0]:
                    best = (score, dx, dy, radius)
    dx0, dy0, r0 = best[1], best[2], best[3]
    for dx in range(dx0 - 4, dx0 + 5):
        for dy in range(dy0 - 4, dy0 + 5):
            for radius in range(max(18, r0 - 3), r0 + 4):
                score = ring_coverage(mask, cx, cy, dx, dy, radius, 96)
                if score > best[0]:
                    best = (score, dx, dy, radius)
    return best


def iter_frames(dirs, explicit):
    seen = set()
    for path in explicit:
        p = Path(path)
        if p.is_file() and str(p) not in seen:
            seen.add(str(p))
            yield p
    for d in dirs:
        base = Path(d)
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*.png")):
            if "jdc_clear_stamp" in p.name:
                continue
            if str(p) not in seen:
                seen.add(str(p))
                yield p


def percentiles(values):
    if not values:
        return {}
    arr = np.asarray(values, dtype=np.float64)
    return {
        "n": int(arr.size),
        "min": int(arr.min()),
        "p1": float(np.percentile(arr, 1)),
        "median": float(np.median(arr)),
        "max": int(arr.max()),
    }


def save_montage(out_dir, pos_min, neg_top, scale=3):
    """把极值窗口拼成对照图，方便人眼复核标注对不对。"""
    crops = []
    for tag, row in [("POSmin", pos_min)] + [("NEG%-d" % i, r) for i, r in enumerate(neg_top)]:
        if row is None:
            continue
        image = row["image"]
        x, y = row["win"]
        crop = Image.fromarray(image[y:y + STAMP_H, x:x + STAMP_W])
        crops.append((tag + " %d @%s" % (row["count"], row["frame"].name), crop))
    if not crops:
        return None
    pad, label_h = 4, 16
    cols = min(4, len(crops))
    rows = int(math.ceil(len(crops) / float(cols)))
    cell_w = STAMP_W * scale + pad
    cell_h = STAMP_H * scale + label_h + pad
    sheet = Image.new("RGB", (cols * cell_w + pad, rows * cell_h + pad), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    for idx, (label, crop) in enumerate(crops):
        cx = pad + (idx % cols) * cell_w
        cy = pad + (idx // cols) * cell_h
        big = crop.resize((STAMP_W * scale, STAMP_H * scale), Image.NEAREST)
        sheet.paste(big, (cx, cy + label_h))
        draw.text((cx, cy + 2), label[:48], fill=(255, 220, 120))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "clear_stamp_extremes.png"
    sheet.save(path)
    return path


def run_at(frames, at_args):
    """单窗口模式：给定帧与点击点，逐窗口打印 count 与环覆盖。

    用于复现报告里点名的窗口（例如「这张卡没有 CLEAR 章，count=468」），
    不依赖自动标注。
    """
    points = []
    for item in at_args:
        x_s, y_s = item.split(",")
        points.append((int(x_s), int(y_s)))

    print("[probe] 单窗口模式：帧 %d 个，窗口 %d 个" % (len(frames), len(points)))
    print("[probe] 掩码 R[%d,%d] G[%d,%d] B[%d,%d]｜章 ROI 点击点+[%d,%d,%d,%d]"
          % (LOWER[0], UPPER[0], LOWER[1], UPPER[1], LOWER[2], UPPER[2],
             STAMP_DX, STAMP_DY, STAMP_W, STAMP_H))

    for path in frames:
        image = load_rgb(Path(path))
        mask = color_mask(image)
        for cx, cy in points:
            cnt = stamp_count(mask, cx, cy)
            if cnt >= RING_PROBE_MIN_COUNT:
                cov, ring_dx, ring_dy, ring_r = best_ring(mask, cx, cy)
            else:
                cov, ring_dx, ring_dy, ring_r = 0.0, RING_DX, RING_DY, RING_R
            print("[probe] %s @click(%d,%d) win(%d,%d) count=%d ring=%.2f dx/dy/r=(%d,%d,%d)"
                  % (Path(path).name, cx, cy, cx + STAMP_DX, cy + STAMP_DY,
                     cnt, cov, ring_dx, ring_dy, ring_r))


def run(dirs, explicit, out_dir, count=DEFAULT_COUNT, limit_frames=None):
    frames_total = 0
    list_pages = 0
    pos, neg, ambiguous = [], [], []
    for path in iter_frames(dirs, explicit):
        frames_total += 1
        if limit_frames and frames_total > limit_frames:
            break
        try:
            image = load_rgb(path)
        except Exception as exc:  # noqa: BLE001 坏帧跳过
            print("[probe] 跳过读图失败 %s：%s" % (path, exc))
            continue
        if image.ndim != 3 or image.shape[2] != 3 or image.shape[0] < 480:
            continue
        points = slot_click_points(image)
        if len(points) < BADGE_MIN_SLOTS:
            continue
        list_pages += 1
        mask = color_mask(image)
        for _c, _r, cx, cy in points:
            cx = int(round(cx))
            cy = int(round(cy))
            win = (cx + STAMP_DX, cy + STAMP_DY)
            cnt = stamp_count(mask, cx, cy)
            # 真值标注与「窗口计数」解耦：环覆盖用整帧掩码采样，
            # 窗口被截不影响标注；count 仍然只量实际发给 ColorMatch 的那个窗口。
            if cnt >= RING_PROBE_MIN_COUNT:
                cov, ring_dx, ring_dy, ring_r = best_ring(mask, cx, cy)
            else:
                cov, ring_dx, ring_dy, ring_r = 0.0, RING_DX, RING_DY, RING_R
            row = {
                "frame": path, "win": win, "count": cnt,
                "ring": cov, "ring_geo": (ring_dx, ring_dy, ring_r), "image": image,
            }
            if cov >= RING_POS_COVERAGE:
                pos.append(row)
            elif cov <= RING_NEG_COVERAGE:
                neg.append(row)
            else:
                ambiguous.append(row)

    print("[probe] 扫描帧数 %d，判定为关卡列表页 %d 帧" % (frames_total, list_pages))
    print("[probe] 掩码 R[%d,%d] G[%d,%d] B[%d,%d]｜章 ROI 点击点+[%d,%d,%d,%d]"
          % (LOWER[0], UPPER[0], LOWER[1], UPPER[1], LOWER[2], UPPER[2],
             STAMP_DX, STAMP_DY, STAMP_W, STAMP_H))
    print("[probe] 环标注：窗口内搜索最优环（基准点击点+(%.0f,%.0f) r=%.0f），"
          "圆上命中率 >=%.2f 记为 POS" % (RING_DX, RING_DY, RING_R, RING_MIN_COVERAGE))

    pos_stats = percentiles([r["count"] for r in pos])
    neg_stats = percentiles([r["count"] for r in neg])
    amb_stats = percentiles([r["count"] for r in ambiguous])
    print("[probe] POS %s" % json.dumps(pos_stats, ensure_ascii=False))
    print("[probe] 存疑（环覆盖 %.2f~%.2f，不参与分离度）：n=%d max=%s"
          % (RING_NEG_COVERAGE, RING_POS_COVERAGE, len(ambiguous),
             amb_stats.get("max") if amb_stats else None))
    print("[probe] NEG %s" % json.dumps(neg_stats, ensure_ascii=False))

    if pos and neg:
        pos_min = min(r["count"] for r in pos)
        neg_max = max(r["count"] for r in neg)
        print("[probe] 分离度 POSmin/NEGmax = %d/%d = %.3fx" % (pos_min, neg_max, pos_min / float(neg_max)))
        print("[probe] 阈值 count=%d 相对负样本 NEGmax 余量 = %.3fx" % (count, count / float(neg_max)))
        print("[probe] 阈值 count=%d 相对真章 POSmin 余量 = %.3fx" % (count, pos_min / float(count)))
        if count <= neg_max:
            print("[probe] !! count 不高于负样本最大值，会 fail-open（把没通关的卡判成已通关）")
    else:
        pos_min = neg_max = None

    def pick(rows, key, reverse=False):
        if not rows:
            return None
        ordered = sorted(rows, key=lambda r: r["count"], reverse=reverse)
        return ordered[0]

    pos_min_row = None
    if pos:
        pos_min_row = sorted(pos, key=lambda r: r["count"])[0]
        print("[probe] POS 最小窗口 %d：%s @%s ring=%.2f"
              % (pos_min_row["count"], pos_min_row["win"], pos_min_row["frame"], pos_min_row["ring"]))
        print("[probe] POS 最小窗口的环几何：dx/dy/r=%s" % (pos_min_row["ring_geo"],))
    neg_top = []
    if neg:
        neg_top = sorted(neg, key=lambda r: r["count"], reverse=True)[:6]
        for row in neg_top:
            print("[probe] NEG 高值窗口 %d：%s @%s ring=%.2f"
                  % (row["count"], row["win"], row["frame"], row["ring"]))

    if out_dir:
        path = save_montage(Path(out_dir), pos_min_row,
                            [r for r in neg_top if r["count"] >= count * 0.6])
        if path:
            print("[probe] montage：%s" % path)

    return {"pos": pos_stats, "neg": neg_stats, "pos_min": pos_min, "neg_max": neg_max}


def main(argv=None):
    parser = argparse.ArgumentParser(description="角斗场 CLEAR 章 ColorMatch 阈值离线取证（numpy+PIL）")
    parser.add_argument("--dir", action="append", default=[], help="帧目录（可重复）")
    parser.add_argument("--frames", nargs="*", default=[], help="显式帧路径")
    parser.add_argument("--at", action="append", default=[],
                        help="单窗口模式：点击点 x,y（可重复），配合 --frames 逐窗输出 count")
    parser.add_argument("--out", default="", help="montage 输出目录")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT, help="待验证的 count 阈值")
    parser.add_argument("--limit-frames", type=int, default=None, help="调试用：最多扫描多少帧")
    args = parser.parse_args(argv)
    if not args.dir and not args.frames:
        args.dir = [str(APP_DIR / ".tmp" / "jdc_verify")]
    if args.at:
        run_at(args.frames, args.at)
        return 0

    run(args.dir, args.frames, args.out, count=args.count, limit_frames=args.limit_frames)


if __name__ == "__main__":
    main()
