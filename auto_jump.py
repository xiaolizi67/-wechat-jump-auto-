#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
微信「跳一跳」自动跳助手（学习 / 实验用途）

原理链路：
    ADB 截图  ->  OpenCV 识别棋子底部中心与目标方块上表面中心
             ->  按像素距离换算按压时长
             ->  ADB 模拟长按（蓄力起跳）

限制说明：
    微信小程序运行在沙箱内，无法直接注入插件。本工具是运行在电脑上的
    外部自动化脚本，通过 USB/网络用 ADB 控制安卓手机，因此：
      * 手机必须是 Android，并开启「USB 调试」
      * 需要一台电脑（Windows / macOS / Linux）安装 Python 与 adb
"""

from __future__ import annotations

import argparse
import math
import os
import subprocess
import sys
import time
from dataclasses import dataclass

try:
    import cv2
    import numpy as np
except ImportError:
    print("[错误] 缺少依赖，请先运行：pip install -r requirements.txt")
    sys.exit(1)


# ====================== 可调参数 ======================
# 按压系数基准值（以 1080 像素宽屏幕为基准，每像素对应毫秒数）。
# 实际系数会按屏幕宽度自动换算：ratio = BASE_RATIO * 1080 / 屏幕宽度。
# 若自动值仍不准，可用 --ratio 手动覆盖。
BASE_RATIO = 1.4
# 额外基础按压时长（ms），一般保持 0。
PRESS_OFFSET = 0
# 长按落点（按屏幕任意位置都会蓄力，这里取中心）。
TAP_X_RATIO, TAP_Y_RATIO = 0.5, 0.5

# ---- 棋子识别阈值 ----
PIECE_V_MAX = 100          # 明度上限（棋子很暗）
PIECE_S_MAX = 120          # 饱和度上限（棋子接近灰黑）
PIECE_Y_START = 0.45       # 只在画面下半部找棋子
PIECE_X_RANGE = (0.18, 0.82)

# ---- 目标方块识别阈值 ----
BG_DIFF_THRESHOLD = 45     # 与背景色差异阈值
TARGET_Y_TOP = 0.12        # 排除顶部 UI（分数等）
TARGET_Y_BOTTOM_MARGIN = 12
TARGET_X_RANGE = (0.08, 0.92)
TARGET_MIN_AREA = 350

DEBUG_DIR = "debug_shots"
# ======================================================


@dataclass
class Point:
    x: float
    y: float

    def __str__(self) -> str:
        return f"({self.x:.0f}, {self.y:.0f})"


def adb(*args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["adb", *args], capture_output=True, text=True, timeout=15
        )
    except FileNotFoundError:
        print("[错误] 找不到 adb。请先安装 Android SDK Platform Tools 并加入 PATH。")
        sys.exit(1)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"adb 命令超时：{' '.join(args)}")


def check_device() -> tuple[int, int]:
    """确认有设备连接并返回屏幕物理分辨率。"""
    out = adb("devices").stdout
    devices = [
        line.split("\t")[0]
        for line in out.splitlines()
        if line.strip().endswith("\tdevice")
    ]
    if not devices:
        print("[错误] 没有检测到已授权的安卓设备。请检查数据线、USB 调试与授权弹窗。")
        print(out.strip())
        sys.exit(1)

    size_out = adb("shell", "wm", "size").stdout
    marker = "Physical size:"
    if marker not in size_out:
        print("[错误] 无法获取屏幕分辨率，adb 返回：")
        print(size_out.strip())
        sys.exit(1)
    wh = size_out.split(marker, 1)[1].strip().split()[-1]
    w, h = (int(v) for v in wh.split("x"))
    print(f"[信息] 设备 {devices[0]}，分辨率 {w}x{h}")
    return w, h


def auto_ratio(width: int) -> float:
    """按屏幕宽度自动推算按压系数（以 1080 宽屏为基准反比缩放）。"""
    return BASE_RATIO * 1080.0 / width


def take_screenshot(path: str) -> np.ndarray:
    """通过 ADB 截图并读取为 BGR 图像（优先 exec-out 直读，失败回退到 pull）。"""
    # 方式一：exec-out 直接把 PNG 字节流读进内存，省去写文件和 pull，速度更快
    try:
        proc = subprocess.run(
            ["adb", "exec-out", "screencap", "-p"],
            capture_output=True, timeout=20,
        )
        if proc.returncode == 0 and proc.stdout[:4] == b"\x89PNG":
            img = cv2.imdecode(np.frombuffer(proc.stdout, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                return img
    except (subprocess.TimeoutExpired, OSError):
        pass

    # 方式二：先截到手机再 pull（兼容性最好）
    adb("shell", "screencap", "-p", "/sdcard/jump_screen.png")
    pull = adb("pull", "/sdcard/jump_screen.png", path)
    if pull.returncode != 0:
        raise RuntimeError(f"拉取截图失败：{pull.stderr.strip()}")
    img = cv2.imread(path)
    if img is None:
        raise RuntimeError("截图读取失败，图片可能损坏。")
    return img


def find_piece(img: np.ndarray) -> Point:
    """识别棋子，返回其底部中心点（起跳支点）。"""
    h, w = img.shape[:2]
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)

    # 棋子：低明度 + 低饱和度
    mask = cv2.inRange(
        hsv,
        np.array([0, 0, 0]),
        np.array([180, PIECE_S_MAX, PIECE_V_MAX]),
    )

    # 限定搜索区域：画面下半部、水平中间
    roi = np.zeros_like(mask)
    roi[
        int(h * PIECE_Y_START) : int(h * 0.97),
        int(w * PIECE_X_RANGE[0]) : int(w * PIECE_X_RANGE[1]),
    ] = 255
    mask = cv2.bitwise_and(mask, roi)

    kernel = np.ones((5, 5), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for c in contours:
        area = cv2.contourArea(c)
        if area < 80:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        if bw < 15 or bh < 15:
            continue
        cx = x + bw / 2
        if not (w * 0.25 < cx < w * 0.75):
            continue
        candidates.append((area, x, y, bw, bh))

    if not candidates:
        raise RuntimeError("未识别到棋子（可尝试调高 PIECE_V_MAX）")

    _, x, y, bw, bh = max(candidates, key=lambda t: t[0])
    return Point(x + bw / 2, y + bh)


def find_target(img: np.ndarray, piece: Point) -> Point:
    """识别下一个方块，返回其上表面中心点（落点）。"""
    h, w = img.shape[:2]

    # 背景为纵向渐变：用每行左右边缘的均值作为该行背景色
    bg = np.zeros_like(img)
    for y in range(h):
        left = img[y, 3].astype(np.int16)
        right = img[y, w - 4].astype(np.int16)
        bg[y, :, :] = (left + right) // 2

    diff = np.abs(img.astype(np.int16) - bg.astype(np.int16)).sum(axis=2)
    mask = (diff > BG_DIFF_THRESHOLD).astype(np.uint8) * 255

    kernel = np.ones((7, 7), np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)

    # 关键修正：当前脚下方块的顶面远端会出现在棋子上方，而它离棋子最近，
    # 必须先整块抠掉，否则会被误判成目标。
    # 做法：先在"棋子正下方"（当前方块的前脸/近端顶面）取连通域标签，再整块删除。
    num, labels = cv2.connectedComponents(mask, connectivity=8)
    if num > 1:
        current_label = 0
        for dy in (10, 25, 40, 60, 85):
            sy = int(piece.y + dy)
            if not (0 <= sy < h):
                continue
            for dx in (0, 50, -50, 90, -90):
                sx = int(piece.x + dx)
                if not (0 <= sx < w):
                    continue
                lbl = int(labels[sy, sx])
                if lbl > 0:
                    current_label = lbl
                    break
            if current_label > 0:
                break
        if current_label > 0:
            mask[labels == current_label] = 0

    # 再清掉棋子本体（防止它与方块被分成两个连通域时被误选）
    yy, xx = np.ogrid[:h, :w]
    mask[(xx - piece.x) ** 2 + (yy - piece.y) ** 2 < (w * 0.06) ** 2] = 0

    # 只保留棋子上方、排除顶部 UI
    roi = np.zeros_like(mask)
    roi[
        int(h * TARGET_Y_TOP) : max(1, int(piece.y - TARGET_Y_BOTTOM_MARGIN)),
        int(w * TARGET_X_RANGE[0]) : int(w * TARGET_X_RANGE[1]),
    ] = 255
    mask = cv2.bitwise_and(mask, roi)

    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for c in contours:
        area = cv2.contourArea(c)
        if area < TARGET_MIN_AREA:
            continue
        x, y, bw, bh = cv2.boundingRect(c)
        if bw < w * 0.10 or bh < h * 0.025:
            continue
        # 跳过棋子本体（避免棋子与方块未连通时被误选）
        if x <= piece.x <= x + bw and y <= piece.y - 40 <= y + bh:
            continue
        cx, cy = x + bw / 2, y + bh / 2
        dist = math.hypot(cx - piece.x, cy - piece.y)
        candidates.append((dist, area, x, y, bw, bh))

    if not candidates:
        raise RuntimeError("未识别到目标方块（可尝试降低 BG_DIFF_THRESHOLD / TARGET_MIN_AREA）")

    # 选择离棋子最近的前景块 = 相邻的下一个方块
    _, _, x, y, bw, bh = min(candidates, key=lambda t: t[0])
    return Point(x + bw / 2, y + bh * 0.35)


def press(ms: float, tap_x: int, tap_y: int) -> None:
    """模拟一次长按蓄力。"""
    ms = max(60, int(round(ms)))
    adb(
        "shell", "input", "swipe",
        str(tap_x), str(tap_y), str(tap_x), str(tap_y), str(ms),
    )


def save_debug(img: np.ndarray, piece: Point, target: Point, dist: float,
               press_ms: float, index: int) -> None:
    vis = img.copy()
    cv2.circle(vis, (int(piece.x), int(piece.y)), 10, (0, 0, 255), -1)
    cv2.circle(vis, (int(target.x), int(target.y)), 10, (0, 255, 0), -1)
    cv2.line(vis, (int(piece.x), int(piece.y)),
             (int(target.x), int(target.y)), (255, 255, 0), 3)
    cv2.putText(vis, f"d={dist:.0f}px  t={press_ms:.0f}ms", (20, 40),
                cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 255, 255), 2)
    path = os.path.join(DEBUG_DIR, f"shot_{index:03d}.png")
    cv2.imwrite(path, vis)
    print(f"[调试] 已保存 {path}")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="微信跳一跳自动跳助手（ADB + OpenCV）")
    p.add_argument("--ratio", type=float, default=None,
                   help="每像素按压毫秒数；不填则按屏幕宽度自动推算")
    p.add_argument("--delay", type=float, default=1.5,
                   help="每跳之间等待秒数，默认 1.5")
    p.add_argument("--once", action="store_true", help="只跳一次后退出")
    p.add_argument("--dry-run", action="store_true",
                   help="只识别并标注，不实际按键（用于校准）")
    p.add_argument("--debug", action="store_true",
                   help="保存带标注的截图到 debug_shots/")
    p.add_argument("--connect", metavar="IP:PORT",
                   help="先连接无线 ADB 设备，例如 192.168.1.8:5555")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    if args.connect:
        print(f"[信息] 正在连接无线设备 {args.connect} ...")
        print(adb("connect", args.connect).stdout.strip())
    w, h = check_device()
    ratio = args.ratio if args.ratio is not None else auto_ratio(w)
    tap_x, tap_y = int(w * TAP_X_RATIO), int(h * TAP_Y_RATIO)
    os.makedirs(DEBUG_DIR, exist_ok=True)
    print(f"[信息] 按压系数 ratio = {ratio:.3f} ms/px"
          + ("（自动）" if args.ratio is None else "（手动指定）"))
    if args.ratio is None:
        print("[提示] 若跳不准，用 --ratio 手动微调（跳不够调大，跳过头调小）。")

    print("[提示] 现在切到游戏画面，脚本开始自动跳。按 Ctrl+C 停止。")
    count = 0
    try:
        while True:
            t0 = time.time()
            path = os.path.join(DEBUG_DIR, "last.png")
            try:
                img = take_screenshot(path)
                piece = find_piece(img)
                target = find_target(img, piece)
            except RuntimeError as e:
                print(f"[跳过] {e}")
                time.sleep(0.6)
                continue

            dist = math.hypot(target.x - piece.x, target.y - piece.y)
            press_ms = dist * ratio + PRESS_OFFSET
            print(f"第 {count + 1:3d} 跳：棋子{piece} -> 目标{target}，"
                  f"距离 {dist:.1f}px，按压 {press_ms:.0f}ms")

            if args.debug or args.dry_run:
                save_debug(img, piece, target, dist, press_ms, count)

            if not args.dry_run:
                press(press_ms, tap_x, tap_y)

            count += 1
            if args.once:
                break

            wait = max(0.0, args.delay - (time.time() - t0))
            if wait:
                time.sleep(wait)
    except KeyboardInterrupt:
        print(f"\n[停止] 共完成 {count} 跳。")
    finally:
        adb("shell", "rm", "-f", "/sdcard/jump_screen.png")


if __name__ == "__main__":
    main()
