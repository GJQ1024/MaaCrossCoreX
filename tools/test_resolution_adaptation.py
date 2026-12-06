# -*- coding: utf-8 -*-
"""Offline guards for the project's 720p/1080p resolution contract."""

from pathlib import Path
import json
import struct
import sys

import numpy as np


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "agent"))

from chip_filter_flow import ChipFilterFlow  # noqa: E402
from viewport import scale_point, scale_roi, scale_swipe  # noqa: E402


PIPELINE_SIZE = (1280, 720)
FULL_HD_SIZE = (1920, 1080)


def png_size(path):
    data = Path(path).read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise AssertionError("Not a PNG file: %s" % path)
    return struct.unpack(">II", data[16:24])


def iter_pipeline_geometry(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("roi", "target", "begin", "end"):
                yield key, child
            yield from iter_pipeline_geometry(child)
    elif isinstance(value, list):
        for child in value:
            yield from iter_pipeline_geometry(child)


def assert_pipeline_geometry_in_bounds(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    width, height = PIPELINE_SIZE
    for kind, geometry in iter_pipeline_geometry(data):
        # schema 允许 roi / target / begin / end 写成 true 或引用其它节点名：
        # Swipe 的 begin/end 可以填锚点节点名（见 通用-出击选择.json「每日探索_芯片列表归顶」
        # 的 next_doc：begin/end 引用 每日探索_芯片卡片识别，靠 *_offset 定位移），
        # 这种写法没有字面坐标可校验，跳过即可。
        if isinstance(geometry, (bool, str)):
            continue
        assert isinstance(geometry, list), (kind, geometry)
        if kind in ("roi", "target"):
            assert len(geometry) == 4, (kind, geometry)
            x, y, box_width, box_height = geometry
            assert x >= 0 and y >= 0 and box_width >= 0 and box_height >= 0
            assert x + box_width <= width and y + box_height <= height, (kind, geometry)
            continue
        # begin / end 支持 list<...> 途径点写法（MaaFW v4.5.x），逐个分支校验
        branches = geometry if geometry and isinstance(geometry[0], list) else [geometry]
        for branch in branches:
            if isinstance(branch, (bool, str)):
                continue
            assert isinstance(branch, list), (kind, branch)
            assert len(branch) in (2, 4), (kind, branch)
            x, y = branch[:2]
            assert 0 <= x <= width and 0 <= y <= height, (kind, branch)


def test_viewport_maps_reference_geometry_to_720p_and_1080p():
    point = (1207, 158)
    roi = [780, 280, 270, 390]
    swipe = (1300, 929, 1300, 748, 1000)
    image_720 = np.zeros((720, 1280, 3), dtype=np.uint8)
    image_1080 = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert scale_point(FULL_HD_SIZE, point) == point
    assert scale_point(PIPELINE_SIZE, point) == (805, 105)
    assert scale_roi(image_1080, roi) == roi
    assert scale_roi(image_720, roi) == [520, 187, 180, 260]
    assert scale_swipe(PIPELINE_SIZE, swipe) == (867, 619, 867, 499, 1000)


def test_chip_detail_lock_visual_scales_to_720p_and_1080p():
    for width, height in (PIPELINE_SIZE, FULL_HD_SIZE):
        scale_x = width / FULL_HD_SIZE[0]
        scale_y = height / FULL_HD_SIZE[1]
        point = (1207, 196)
        cx = round(point[0] * scale_x)
        cy = round(point[1] * scale_y)
        image = np.zeros((height, width, 3), dtype=np.uint8)
        body_top = cy
        radius = round(14 * scale_x)
        image[body_top:body_top + max(8, round(16 * scale_y)), cx - radius:cx + radius + 1] = 255
        image[body_top - max(4, round(10 * scale_y)):body_top,
              cx + round(3 * scale_x):cx + round(9 * scale_x) + 1] = 255
        assert ChipFilterFlow._read_detail_lock_visual(image, point) is True


def test_creation_particle_pipeline_uses_maa_720p_coordinate_space():
    path = ROOT / "assets" / "resource" / "pipeline" / "base" / "创生微粒刷取.json"
    assert_pipeline_geometry_in_bounds(path)


def pipeline_json_paths():
    """assets/resource/pipeline 下全部 json（动态 glob，新增节点文件自动纳入，不写死文件名）。"""
    pipeline_dir = ROOT / "assets" / "resource" / "pipeline"
    return sorted(pipeline_dir.rglob("*.json"))


# 已确认的存量越界（ratchet 基线）：只允许这些，新增一律失败。
# 本轮 assets/** 冻结不能改，故在此登记原因，等资源 owner 处理；修好后自动不再出现在
# violations 里（测试只要求「新增为空」，不要求基线仍存在）。
KNOWN_OUT_OF_CANVAS = {
    ("assets/resource/pipeline/base/新手教程-战斗.json", "战斗_选卡_终技", "roi", (890, 600, 380, 125)):
        "y+h=725 超出基准画布 5px；MaaFW correct_roi 会裁到 720（等效 roi 高 120），"
        "assets 本轮冻结未动，待资源 owner 把 roi 高度 125 改 120",
    ("assets/resource/pipeline/base/活动-香川大典.json", "香川大典_祭典_未完成收尾", "target", (2000, 900, 4, 4)):
        "故意给屏外坐标让 Click 失败、任务按 failed 上报（节点 focus 已注明），属设计用法",
}


def iter_node_geometry(node):
    """遍历单节点里的 roi / target / begin / end（含嵌套 param / action 对象写法）。"""
    if isinstance(node, dict):
        for key, child in node.items():
            if key in ("roi", "target", "begin", "end"):
                yield key, child
            yield from iter_node_geometry(child)
    elif isinstance(node, list):
        for child in node:
            yield from iter_node_geometry(child)


def node_geometry_sites(node):
    """只取 MaaFW 真正当坐标用的位置（[(键, 值)]）。

    不能按 key 名全树扫：Custom 动作的 param 是自由字段，通用-扫荡.json 里
    "target": 10 表示刷 10 次，不是坐标。所以 roi 只认节点顶层与 recognition.param，
    target/begin/end 只认节点顶层与「非 Custom」动作的 param。
    """
    sites = []
    if "roi" in node:
        sites.append(("roi", node["roi"]))
    recognition = node.get("recognition")
    if isinstance(recognition, dict):
        params = recognition.get("param")
        if isinstance(params, dict) and "roi" in params:
            sites.append(("roi", params["roi"]))

    action = node.get("action")
    action_type = action.get("type") if isinstance(action, dict) else action
    action_param = action.get("param") if isinstance(action, dict) else None
    if "target" in node:
        sites.append(("target", node["target"]))
    if action_type != "Custom" and isinstance(action_param, dict):
        for key in ("target", "begin", "end"):
            if key in action_param:
                sites.append((key, action_param[key]))
    for key in ("begin", "end"):
        if key in node:
            sites.append((key, node[key]))
    return sites


def node_geometry_violations(node, width, height):
    """单节点里所有出界/非法几何，返回 [(键, 坐标, 说明)]。"""
    out = []
    for kind, geom in node_geometry_sites(node):
        # roi / target / begin / end 都可以写 true 或引用其它节点名（锚点），无字面坐标
        if isinstance(geom, (bool, str)):
            continue
        if kind in ("roi", "target"):
            if not (isinstance(geom, list) and len(geom) == 4):
                out.append((kind, geom, "不是四元组 roi/target"))
                continue
            x, y, box_w, box_h = geom
            if x < 0 or y < 0 or box_w < 0 or box_h < 0:
                out.append((kind, geom, "含负值"))
            elif x + box_w > width or y + box_h > height:
                over = max(x + box_w - width, y + box_h - height)
                out.append((kind, geom, "越界 %dpx（右/下边界 %dx%d）" % (over, x + box_w, y + box_h)))
            continue
        # begin / end 支持 list<...> 途径点写法，逐个分支校验
        branches = geom if geom and isinstance(geom[0], list) else [geom]
        for branch in branches:
            if not isinstance(branch, list):
                out.append((kind, geom, "begin/end 分支不是列表"))
                continue
            if len(branch) not in (2, 4):
                out.append((kind, branch, "begin/end 不是 2/4 元组"))
                continue
            x, y = branch[:2]
            if not (0 <= x <= width and 0 <= y <= height):
                out.append((kind, branch, "begin/end 端点越界 (%d,%d)" % (x, y)))
    return out


def _freeze_geometry(value):
    """把坐标/list 归一成可哈希的 tuple（非法写法可能是 int 或嵌套 list）。"""
    if isinstance(value, list):
        return tuple(_freeze_geometry(v) for v in value)
    return value


def test_all_pipeline_geometry_fits_720p_baseline_canvas():
    """全部 pipeline json 的 roi / target / begin / end 都必须落在 1280x720 基准画布内。

    MaaFW 归一后坐标系就是 1280x720（短边 720），pipeline 里写超界坐标不会报错，
    而是被 correct_roi 裁到整屏（roi）或在 1080p 真帧上映射到画面外（target），
    属于静默失效——所以逐个文件拦。存量 2 处已知越界登记在 KNOWN_OUT_OF_CANVAS，
    只允许这些，新增即失败。
    """
    paths = pipeline_json_paths()
    assert len(paths) >= 40, "pipeline json 数量异常：%d（期望 40+）" % len(paths)
    width, height = PIPELINE_SIZE
    violations = []
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        for node_id, node in data.items():
            if not isinstance(node, dict):
                continue
            for kind, geom, why in node_geometry_violations(node, width, height):
                violations.append((rel, node_id, kind, _freeze_geometry(geom), why))

    known = {(rel, node_id, kind, coords) for rel, node_id, kind, coords in KNOWN_OUT_OF_CANVAS}
    new = [v for v in violations if (v[0], v[1], v[2], v[3]) not in known]
    assert not new, "pipeline 新增越界 %d 处：\n%s" % (
        len(new), "\n".join("%s %s %s=%r（%s）" % (v[0], v[1], v[2], v[3], v[4]) for v in new))
    for rel, node_id, kind, coords, why in violations:
        print("  [已知越界] %s %s %s=%s：%s" % (rel, node_id, kind, list(coords), why))
    print("pipeline 几何检查：%d 个 json，越界 %d 处（均为已知登记，新增 0）" % (len(paths), len(violations)))


def recognition_type(node):
    """识别类型，兼容扁平式与 `{"type", "param"}` 对象式写法。"""
    recognition = node.get("recognition")
    if isinstance(recognition, dict):
        return recognition.get("type")
    return recognition


def recognition_param(node, key):
    """识别参数，兼容扁平式与对象式写法。"""
    recognition = node.get("recognition")
    if isinstance(recognition, dict):
        return (recognition.get("param") or {}).get(key)
    return node.get(key)


def action_param(node):
    """动作参数，兼容扁平式与对象式写法。"""
    action = node.get("action")
    if isinstance(action, dict):
        return dict(action.get("param") or {})
    return {
        key: node[key]
        for key in ("target", "begin", "end")
        if key in node
    }


def test_creation_particle_count_is_image_located_and_verified_as_three():
    path = ROOT / "assets" / "resource" / "pipeline" / "base" / "创生微粒刷取.json"
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    click_sweep = data["创生微粒_点击扫荡"]
    limit_return = data["创生微粒_扫荡上限返回"]
    page = data["创生微粒_关卡01页面"]
    assert page["next"] == ["创生微粒_票数为0结束", "创生微粒_点击扫荡", "创生微粒_扫荡上限返回"]
    assert recognition_type(click_sweep) == "OCR"
    assert recognition_param(click_sweep, "expected") == "扫荡"
    assert recognition_param(click_sweep, "roi") == [850, 565, 100, 100]
    assert action_param(click_sweep) == {}
    assert click_sweep["action"]["type"] == "Click"
    assert click_sweep["max_hit"] == 3
    assert recognition_type(limit_return) == "DirectHit"
    assert limit_return["action"]["type"] == "DoNothing"
    assert limit_return["next"] == ["创生微粒_完成后返回主界面"]


if __name__ == "__main__":
    tests = [value for name, value in globals().items() if name.startswith("test_")]
    for test in tests:
        test()
    print("RESOLUTION_ADAPTATION_OK (%d tests)" % len(tests))
