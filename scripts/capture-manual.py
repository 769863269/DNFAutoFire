#!/usr/bin/env python3
"""Re-capture the five operation-manual screenshots against an isolated sandbox client.

Usage (from repo root, Python 3 + Pillow):
    python scripts/capture-manual.py [--exe build/release-<ver>/DNFAutoFire.exe] [--keep-work]

Safety and determinism:
- Copies DNFAutoFire.exe into a temporary sandbox under build/manual-capture/ so its
  config.json, logs/ and toolbox paths never touch a real installation.
- Never installs or modifies Windows services and never injects global keystrokes;
  UI actions are driven by window messages to this client's own HWNDs.
- Closes the sandbox client cleanly on exit and removes temporary files unless
  --keep-work is passed.
"""
from __future__ import annotations
import os

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import math
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image, ImageGrab, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / "build" / "manual-capture"
OUT_DIR = ROOT / "docs" / "images" / "manual"

MAIN_CLASS = "DAF.Native.Client"
QUICK_CLASS = "DAF.Native.QuickSwitch"
TRAY_CLASS = "DAF.Native.TrayMenu"

WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_KEYDOWN = 0x0100
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_MOUSEWHEEL = 0x020A
VK_ESCAPE = 0x1B
WM_APP_TRAY = 0x0400 + 0x27
SHOW_RUNNING_MSG = "DNFAutoFire.Client.ShowRunning.{B797BFB2-305A-44DC-9E06-76D6CC424419}"

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
try:
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    user32.SetProcessDPIAware()

user32.FindWindowW.restype = wt.HWND
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.RegisterWindowMessageW.restype = wt.UINT
user32.RegisterWindowMessageW.argtypes = [wt.LPCWSTR]
user32.GetDpiForWindow.restype = wt.UINT
user32.GetDpiForWindow.argtypes = [wt.HWND]
user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def make_lparam(x: int, y: int) -> int:
    return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)


def find_window_for_pid(pid: int, cls: str) -> int:
    hwnd = user32.FindWindowW(cls, None)
    if hwnd:
        target_pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(target_pid))
        if target_pid.value == pid:
            return hwnd
    found: list[int] = []

    def cb(h, lp):
        p = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(h, buf, 256)
            if buf.value == cls:
                found.append(h)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else 0


class WindowTarget:
    def __init__(self, hwnd: int):
        self.hwnd = hwnd

    def scale(self) -> float:
        return user32.GetDpiForWindow(self.hwnd) / 96.0 if hasattr(user32, "GetDpiForWindow") else 1.0

    def client_origin_and_scale(self) -> tuple[int, int, float]:
        rect = wt.RECT()
        user32.GetClientRect(self.hwnd, ctypes.byref(rect))
        pt = wt.POINT(0, 0)
        user32.ClientToScreen(self.hwnd, ctypes.byref(pt))
        scale = rect.right / 1280.0 if rect.right else self.scale()
        # For non-1280-DIP windows use DPI scale.
        return pt.x, pt.y, scale

    def click_dip(self, x_dip: float, y_dip: float, dpi_scale: float, settle: float = 0.18) -> None:
        px, py = int(round(x_dip * dpi_scale)), int(round(y_dip * dpi_scale))
        lp = make_lparam(px, py)
        user32.PostMessageW(self.hwnd, WM_LBUTTONDOWN, 1, lp)
        time.sleep(0.03)
        user32.PostMessageW(self.hwnd, WM_LBUTTONUP, 0, lp)
        time.sleep(settle)

    def key(self, vk: int, settle: float = 0.2) -> None:
        user32.PostMessageW(self.hwnd, WM_KEYDOWN, vk, 0)
        time.sleep(settle)

    def bring_front(self, left: int | None = None, top: int | None = None, settle: float = 0.35) -> None:
        user32.ShowWindow(self.hwnd, 5)  # SW_SHOW
        if left is not None and top is not None:
            rect = wt.RECT()
            user32.GetWindowRect(self.hwnd, ctypes.byref(rect))
            w, h = rect.right - rect.left, rect.bottom - rect.top
            user32.SetWindowPos(self.hwnd, 0, left, top, w, h, 0x0040)  # SWP_SHOWWINDOW
        user32.BringWindowToTop(self.hwnd)
        user32.SetForegroundWindow(self.hwnd)
        user32.InvalidateRect(self.hwnd, None, False)
        time.sleep(settle)

    def capture(self, tag: str) -> Image.Image:
        rect = wt.RECT()
        user32.GetClientRect(self.hwnd, ctypes.byref(rect))
        pt = wt.POINT(0, 0)
        user32.ClientToScreen(self.hwnd, ctypes.byref(pt))
        x, y, w, h = pt.x, pt.y, rect.right, rect.bottom
        img = screen_grab(x, y, w, h)
        check_not_blank(img, tag)
        return img


def screen_grab(x: int, y: int, w: int, h: int) -> Image.Image:
    return ImageGrab.grab(bbox=(x, y, x + w, y + h), all_screens=True).convert("RGB")
def check_not_blank(img: Image.Image, tag: str) -> None:
    colors = img.resize((80, 50)).getcolors(maxcolors=100000)
    if not colors or len(colors) < 20:
        raise RuntimeError(f"{tag}: screenshot looks blank ({len(colors) if colors else 0} colors)")


# ---------------------------------------------------------------- drawing helpers
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\msyh.ttf",
    r"C:\Windows\Fonts\simhei.ttf",
]


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = FONT_CANDIDATES
    if bold and Path(r"C:\Windows\Fonts\msyhbd.ttc").exists():
        candidates = [r"C:\Windows\Fonts\msyhbd.ttc"] + candidates
    for p in candidates:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


BG = (244, 246, 249)
CARD = (255, 255, 255)
BORDER = (216, 222, 232)
INK = (31, 41, 55)
SUB = (75, 85, 99)
MUTED = (107, 114, 128)
ACCENT = (13, 148, 136)
ACCENT_DARK = (15, 118, 110)


def wrap_text(draw: ImageDraw.ImageDraw, text: str, fnt: ImageFont.ImageFont, max_w: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for ch in text:
        trial = cur + ch
        if draw.textlength(trial, font=fnt) <= max_w or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = ch
    if cur:
        lines.append(cur)
    return lines


class Badge:
    def __init__(self, x_dip: float, y_dip: float):
        self.x, self.y = x_dip, y_dip


def draw_number(draw: ImageDraw.ImageDraw, cx: float, cy: float, n: int, r: int = 16) -> None:
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ACCENT, outline=(255, 255, 255), width=3)
    fnt = font(int(r * 1.15), bold=True)
    txt = str(n)
    box = draw.textbbox((0, 0), txt, font=fnt)
    draw.text((cx - (box[2] - box[0]) / 2 - box[0], cy - (box[3] - box[1]) / 2 - box[1]), txt, font=fnt, fill=(255, 255, 255))


def render_grid_panel(img: Image.Image, badges: list[Badge], dpi_scale: float, crop_dip: tuple[float, float, float, float] | None = None) -> tuple[Image.Image, list[tuple[int, int]]]:
    """Crop a DIP region and overlay numbered badges; returns (image, badge pixel centers)."""
    if crop_dip:
        l, t, r, b = [int(round(v * dpi_scale)) for v in crop_dip]
        img = img.crop((l, t, r, b))
    out = img.convert("RGB").copy()
    draw = ImageDraw.Draw(out)
    points: list[tuple[int, int]] = []
    for b in badges:
        px = b.x * dpi_scale - (int(round(crop_dip[0] * dpi_scale)) if crop_dip else 0)
        py = b.y * dpi_scale - (int(round(crop_dip[1] * dpi_scale)) if crop_dip else 0)
        points.append((int(px), int(py)))
        draw_number(draw, px, py, len(points))
    return out, points


def compose_canvas(title: str, subtitle: str, items: list[dict], columns: int, card_w: int) -> Image.Image:
    """Lay out screenshot cards in a grid with numbered explanations below each."""
    margin, gap = 44, 32
    title_f, sub_f = font(30, bold=True), font(19)
    hdr_f, txt_f = font(20, bold=True), font(17)
    line_h = 28
    width = margin * 2 + columns * card_w + (columns - 1) * gap
    dummy = Image.new("RGB", (10, 10))
    d0 = ImageDraw.Draw(dummy)

    # Pre-measure each card height.
    heights = []
    for it in items:
        body_w = card_w - 56
        line_count = 0
        for text in it["notes"]:
            line_count += len(wrap_text(d0, text, txt_f, body_w))
        h = 62 + it["img"].height + 18 + 34 + line_count * line_h + 26
        heights.append(h)

    rows = math.ceil(len(items) / columns)
    row_h = [max(heights[r * columns:(r + 1) * columns]) for r in range(rows)]
    total_h = int(138 + sum(row_h) + gap * (rows - 1) + 40)
    canvas = Image.new("RGB", (width, total_h), BG)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin, 30), title, font=title_f, fill=INK)
    draw.text((margin, 82), subtitle, font=sub_f, fill=SUB)

    for idx, it in enumerate(items):
        r, c = divmod(idx, columns)
        x = margin + c * (card_w + gap)
        y = 138 + sum(row_h[:r]) + gap * r
        h = row_h[r]
        draw.rounded_rectangle((x, y, x + card_w, y + h), radius=14, fill=CARD, outline=BORDER, width=2)
        draw.text((x + 28, y + 20), it["heading"], font=hdr_f, fill=ACCENT_DARK)
        shot = it["img"]
        max_w = card_w - 32
        if shot.width > max_w:
            ratio = max_w / shot.width
            shot = shot.resize((int(shot.width * ratio), int(shot.height * ratio)), Image.LANCZOS)
        ix = x + (card_w - shot.width) // 2
        iy = y + 62
        canvas.paste(shot, (ix, iy))
        draw.rounded_rectangle((ix, iy, ix + shot.width - 1, iy + shot.height - 1), radius=4, outline=BORDER, width=1)
        ty = iy + shot.height + 20
        for n, note in enumerate(it["notes"], 1):
            text_lines = wrap_text(draw, note, txt_f, card_w - 56)
            first = True
            for ln in text_lines:
                if first:
                    draw_number(draw, x + 38, ty + 12, n, r=11)
                    first = False
                draw.text((x + 56, ty - 2), ln, font=txt_f, fill=INK if len(ln) > 0 else INK)
                ty += line_h
            ty += 2
    return canvas


# ---------------------------------------------------------------- sandbox & config
BOARD_PITCH = 49
BOARD_R = [0.0, 1.4, 2.4, 3.4, 4.4, 5.4]


def board_key_dip(row_y: float, x_unit: float, w_unit: float = 1.0) -> tuple[float, float]:
    bx, by = 84, 163
    kx = round(x_unit * BOARD_PITCH)
    ky = round(row_y * BOARD_PITCH)
    kw = round(w_unit * BOARD_PITCH) - 5
    return bx + kx + kw / 2, by + ky + kw / 2


def make_sandbox(exe_src: Path) -> tuple[Path, Path]:
    # Persistent EXE path: build/manual-bin/DNFAutoFire.exe (already passed SmartScreen once).
    sandbox = ROOT / "build" / "manual-bin"
    sandbox.mkdir(parents=True, exist_ok=True)
    (sandbox / "logs").mkdir(parents=True, exist_ok=True)
    for sub in ["logs", "game"]:
        d = sandbox / sub
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    WORK.mkdir(parents=True, exist_ok=True)
    game_dir = sandbox / "game"
    for rel in ["start", "Pandora/cache/archive/9193"]:
        (game_dir / rel).mkdir(parents=True, exist_ok=True)
    # Real dummy files inside the sandboxed game directory for toolbox states.
    (game_dir / "DNF.exe").write_bytes(b"MZ sandbox placeholder - never executed\r\n")
    for rel in ["Install.dll", "TP3Helper.exe", "start/AdvertDialog.exe", "start/AdvertTips.exe"]:
        (game_dir / rel).write_bytes(b"manual sandbox placeholder\n")
    # Pre-disable Install.dll the way the toolbox itself does (backup + placeholder dir + marker).
    shutil.move(str(game_dir / "Install.dll"), str(game_dir / "Install.dll.dnf-toolbox-disabled"))
    (game_dir / "Install.dll").mkdir()
    (game_dir / "Install.dll" / ".blocked-by-dnf-toolbox").write_text("disabled by manual sandbox\r\n", encoding="ascii")
    (game_dir / "TGuard.dnf-toolbox-disabled").mkdir()
    (game_dir / "TGuard.dnf-toolbox-disabled" / "dummy.dat").write_bytes(b"x")

    exe_dst = sandbox / exe_src.name
    if not exe_dst.exists() or exe_dst.stat().st_size != exe_src.stat().st_size:
        shutil.copy2(exe_src, exe_dst)
    return sandbox, exe_dst


def write_config(sandbox: Path, game_dir: Path) -> None:
    profiles = []
    # Main profile: a lively keyboard and three visible combos.
    profiles.append({
        "name": "剑魂",
        "keys": ["Q", "E", "T", "Y", "U"],
        "downMs": 7, "upMs": 7,
        "lvRen": {"enabled": True, "shotKey": "Z", "skillKeys": ["1", "2", "3"]},
        "zhanFa": {"enabled": False, "shotKey": "Num1", "skillKeys": []},
        "jianZong": {"enabled": False, "skillKey": "A", "delayMs": 200},
        "combo": {
            "enabled": True,
            "items": [
                {"trigger": "V", "steps": [{"key": "Z", "delayMs": 60}, {"key": "X", "delayMs": 80}, {"key": "C", "delayMs": 100}]},
                {"trigger": "B", "steps": [{"key": "A", "delayMs": 40}, {"key": "S", "delayMs": 50}]},
                {"trigger": "G", "steps": [{"key": "F", "delayMs": 30}, {"key": "D", "delayMs": 30}]},
            ],
        },
        "oneKeyRun": {"useOwnKeys": False},
    })
    for name in ["狂战士", "鬼泣", "旅人", "战斗法师"]:
        profiles.append({
            "name": name,
            "keys": ["A", "S", "D", "F"],
            "downMs": 8, "upMs": 8,
            "combo": {"enabled": False, "items": []},
            "oneKeyRun": {"useOwnKeys": False},
        })
    cfg = {
        "version": 1,
        "settings": {
            "autoStart": True,
            "startWithWindows": False,
            "blockWinKey": False,
            "noticeBeep": False,
            "lastProfile": "剑魂",
            "quickSwitchHotkey": "!Tilde",
            "powerHotkey": "!F12",
            "theme": "dark",
            "oneKeyRun": {
                "enabled": True,
                "keys": {"up": "Up", "down": "Down", "left": "Left", "right": "Right"},
                "pressMs": 30, "gapMs": 30, "guardMs": 150, "toggleHotkey": "F10",
            },
        },
        "profiles": profiles,
        "service": {
            "gameProcess": "DNF.exe",
            "pollSeconds": 2,
            "actionDelaySeconds": 5,
            "closeLauncherAfterGame": True,
            "optimizeGamePriority": True,
            "gamePriority": "AboveNormal",
            "kill": ["GameLoader.exe", "TXPlatform.exe"],
            "limit": ["QQBrowser.exe"],
            "autoStart": [],
            "autoStop": [],
        },
        "toolbox": {"gameDirectory": str(game_dir)},
    }
    # Find RunSettings direction key names from native defaults (up/down/left/right keys are stored via directionNames).
    (sandbox / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def start_client(sandbox: Path, exe: Path) -> subprocess.Popen:
    # Hide console window; autoStart in config starts auto-fire and parks in tray.
    info = subprocess.STARTUPINFO()
    info.dwFlags |= 1  # STARTF_USESHOWWINDOW
    info.wShowWindow = 0
    proc = subprocess.Popen([str(exe)], cwd=str(sandbox), startupinfo=info, env={**os.environ, "DAF_UPDATE_PROMPT": "0"})
    deadline = time.time() + 15
    while time.time() < deadline:
        hwnd = find_window_for_pid(proc.pid, MAIN_CLASS)
        if hwnd:
            time.sleep(1.2)  # Let fonts load, service status settle and first paint complete.
            return proc
        if proc.poll() is not None:
            raise RuntimeError(f"Client exited early with code {proc.returncode}")
        time.sleep(0.25)
    raise RuntimeError("Timed out waiting for main window")


def stop_client(proc: subprocess.Popen) -> None:
    try:
        hwnd = find_window_for_pid(proc.pid, MAIN_CLASS)
        if hwnd:
            tid = user32.GetWindowThreadProcessId(hwnd, None)
            user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            proc.terminate()
        try:
            proc.wait(timeout=6)
            return
        except subprocess.TimeoutExpired:
            pass
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:
        if proc.poll() is None:
            proc.kill()


# ---------------------------------------------------------------- capture flow
def dismiss_smartscreen() -> None:
    """Close SmartScreen windows (outer ApplicationFrameWindow often has an empty title;
    the child Windows.UI.Core.CoreWindow carries the 'Windows Defender SmartScreen' title)."""
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    roots = set()

    def scan(enum_fn):
        @EnumProc
        def cb(h, lp):
            texts = []
            n = user32.GetWindowTextLengthW(h)
            if n:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(h, buf, n + 1)
                texts.append(buf.value)
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(h, cls, 128)
            if "ApplicationFrame" in cls.value or "CoreWindow" in cls.value or cls.value == "#32770":
                joined = " ".join(texts)
                if any(k in joined for k in ("SmartScreen", "已保护你的电脑", "Windows 已保护")):
                    r = user32.GetAncestor(h, 2) or h  # GA_ROOT
                    roots.add(r)
            return True
        enum_fn(cb, 0)

    scan(user32.EnumWindows)
    # Also inspect children of visible ApplicationFrameWindow roots (untitled outer frame).
    @EnumProc
    def top_cb(h, lp):
        cls = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(h, cls, 128)
        if user32.IsWindowVisible(h) and "ApplicationFrameWindow" == cls.value:
            kids = []

            @EnumProc
            def k_cb(kh, klp):
                kc = ctypes.create_unicode_buffer(128)
                user32.GetClassNameW(kh, kc, 128)
                kn = user32.GetWindowTextLengthW(kh)
                kt = ctypes.create_unicode_buffer(kn + 1)
                user32.GetWindowTextW(kh, kt, kn + 1)
                if "SmartScreen" in kc.value or "SmartScreen" in kt.value or "CoreWindow" in kc.value and kn == 0 and len(kids) == 1:
                    if "SmartScreen" in kt.value:
                        kids.append(kh)
                if "SmartScreen" in kt.value:
                    kids.append(kh)
                return True
            user32.EnumChildWindows(h, k_cb, 0)
            if kids:
                roots.add(h)
        return True
    user32.EnumWindows(top_cb, 0)
    for r in roots:
        user32.PostMessageW(r, 0x0010, 0, 0)  # WM_CLOSE
    if roots:
        time.sleep(0.8)


def capture_all(exe: Path, keep_work: bool) -> None:
    other = user32.FindWindowW(MAIN_CLASS, None)
    if other:
        print(f"WARNING: an existing DNFAutoFire main window is running (HWND={other}); close it first for clean isolation.")
    sandbox, exe_copy = make_sandbox(exe)
    write_config(sandbox, sandbox / "game")

    proc = start_client(sandbox, exe_copy)
    try:
        main = WindowTarget(find_window_for_pid(proc.pid, MAIN_CLASS))
        # Verify direction keys loaded by reading config keys format: if `directionFrom` expects array or object,
        # default keys Up/Down/Left/Right are already defaults so either format is fine.
        scale = user32.GetDpiForWindow(main.hwnd) / 96.0
        # Position main on the primary monitor at a clean spot.
        work = wt.RECT()
        user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)  # SPI_GETWORKAREA
        left = max(work.left + 20, work.left + (work.right - work.left - int(1280 * scale)) // 2)
        top = max(work.top + 20, work.top + (work.bottom - work.top - int(800 * scale)) // 2 - 20)
        show_msg = user32.RegisterWindowMessageW(SHOW_RUNNING_MSG)
        user32.PostMessageW(main.hwnd, show_msg, 0, 0)
        time.sleep(0.5)
        main.bring_front(left, top, settle=0.9)

        # Toggle a couple of unoccupied keycaps via window messages to prove real interaction.
        main.click_dip(*board_key_dip(BOARD_R[3], 1.75 + 5), scale)   # H
        main.click_dip(*board_key_dip(BOARD_R[3], 1.75 + 7), scale)   # K
        main.bring_front(None, None, settle=0.8)
        dismiss_smartscreen()
        main.bring_front(left, top, settle=0.6)
        # Temporarily raise above non-tool windows so stray desktop popups cannot overlap.
        user32.SetWindowPos(main.hwnd, -1, 0, 0, 0, 0, 0x0043)
        time.sleep(0.3)
        main_full = main.capture("01-main")
        user32.SetWindowPos(main.hwnd, -2, 0, 0, 0, 0, 0x0043)
        # 1: profile tabs, 2: keycaps, 3: timing card, 4: combo card, 5: service chip, 6: power switch.
        b1 = [
            Badge(85, 78), Badge(437, 352), Badge(190, 590),
            Badge(800, 590), Badge(968, 78), Badge(1155, 78),
        ]

        # 02 drawers: Combo, Run, Class
        drawer_crop = (840, 108, 1280, 800)
        main.bring_front(left, top, settle=0.4)
        main.click_dip(729, 702, scale, settle=0.7)   # 编辑连招
        main.bring_front(left, top, settle=0.5)
        combo_shot, _ = render_grid_panel(main.capture("combo"), [
            Badge(1196, 78), Badge(969, 166), Badge(1095, 216), Badge(1060, 532)
        ], scale, drawer_crop)
        main.click_dip(1248, 76, scale, settle=0.4)   # close drawer

        main.click_dip(1026, 702, scale, settle=0.7)  # 调整方向键与时序
        main.bring_front(left, top, settle=0.5)
        run_shot, _ = render_grid_panel(main.capture("run"), [
            Badge(1196, 78), Badge(966, 177), Badge(1172, 177), Badge(1154, 348), Badge(896, 518)
        ], scale, drawer_crop)
        main.click_dip(1248, 76, scale, settle=0.4)

        main.click_dip(596, 537, scale, settle=0.7)   # 职业辅助 设置
        main.bring_front(left, top, settle=0.5)
        cls_shot, _ = render_grid_panel(main.capture("class"), [
            Badge(1219, 166), Badge(977, 256), Badge(1219, 347), Badge(1015, 625)
        ], scale, drawer_crop)
        main.click_dip(1248, 76, scale, settle=0.4)
        main.key(VK_ESCAPE, settle=0.3)

        # 03 service: status tab, rules tab, process picker overlay
        main.bring_front(left, top, settle=0.5)
        main.click_dip(968, 78, scale, settle=0.9)    # 后台服务胶囊
        main.bring_front(left, top, settle=0.4)
        main.click_dip(1050, 132, scale, settle=0.6)  # ensure 状态与操作 tab selected
        svc_status_shot, _ = render_grid_panel(main.capture("svc-status"), [
            Badge(930, 235), Badge(940, 411), Badge(1060, 575), Badge(1180, 668)
        ], scale, drawer_crop)

        main.click_dip(1160, 132, scale, settle=0.8)  # 进程与规则 tab
        svc_rules_shot, _ = render_grid_panel(main.capture("svc-rules"), [
            Badge(1219, 231), Badge(1219, 333), Badge(956, 519), Badge(1000, 605)
        ], scale, drawer_crop)

        main.click_dip(955, 519, scale, settle=1.0)   # open process picker for list 0
        main.bring_front(left, top, settle=0.4)
        svc_picker_shot, _ = render_grid_panel(main.capture("svc-picker"), [
            Badge(1040, 195), Badge(940, 268), Badge(955, 530)
        ], scale, drawer_crop)
        main.key(VK_ESCAPE, settle=0.4)               # close picker
        main.click_dip(1248, 76, scale, settle=0.4)   # close service drawer
        main.key(VK_ESCAPE, settle=0.3)

        # 04 toolbox: top (directory + components) and scrolled down (cleaning & repair)
        main.bring_front(left, top, settle=0.4)
        main.click_dip(1075, 23, scale, settle=0.9)   # 工具箱扳手图标
        main.bring_front(left, top, settle=0.5)
        tb_top_shot, _ = render_grid_panel(main.capture("tb-top"), [
            Badge(1180, 205), Badge(930, 275), Badge(1120, 395), Badge(1225, 465)
        ], scale, drawer_crop)
        cpt = wt.POINT(int(1060 * scale), int(450 * scale))
        user32.ClientToScreen(main.hwnd, ctypes.byref(cpt))
        pt_orig = wt.POINT()
        user32.GetCursorPos(ctypes.byref(pt_orig))
        user32.SetCursorPos(cpt.x, cpt.y)
        time.sleep(0.15)
        for _ in range(16):
            user32.mouse_event(0x0800, 0, 0, -120, 0)
            time.sleep(0.04)
        time.sleep(1.2)
        user32.SetCursorPos(pt_orig.x, pt_orig.y)
        tb_bottom_shot, _ = render_grid_panel(main.capture("tb-bottom"), [
            Badge(1174, 640), Badge(1174, 714)
        ], scale, drawer_crop)
        main.click_dip(1248, 76, scale, settle=0.4)
        main.bring_front(left, top, settle=0.4)

        # 05 tray / quick switch / settings
        main.bring_front(left, top, settle=0.3)
        # Remove redundant Esc after closing drawers: Esc on main hides it to tray.
        user32.SetCursorPos(work.right - 360, work.bottom - 320)
        time.sleep(0.1)
        user32.PostMessageW(main.hwnd, WM_APP_TRAY, 0, WM_RBUTTONUP)
        time.sleep(0.3)
        tray_hwnd = find_window_for_pid(proc.pid, TRAY_CLASS)
        if not tray_hwnd:
            raise RuntimeError("Tray menu window not found")
        if not user32.IsWindowVisible(tray_hwnd):
            # Keep it visible without activating so WM_ACTIVATE(WA_INACTIVE) never hides it.
            user32.ShowWindow(tray_hwnd, 4)  # SW_SHOWNOACTIVATE
        user32.SetWindowPos(tray_hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)  # HWND_TOPMOST
        time.sleep(1.0)  # let startFade reach full opacity
        tray = WindowTarget(tray_hwnd)
        tray_img = tray.capture("tray")
        tscale = user32.GetDpiForWindow(tray.hwnd) / 96.0
        tray_annot, _ = render_grid_panel(tray_img, [
            Badge(120, 80), Badge(120, 116), Badge(120, 152), Badge(120, 188), Badge(120, 237)
        ], tscale)

        # Trigger 快速切换方案 via tray menu handler (runTray index 2 -> showQuick()).
        pt_xy = make_lparam(int(120 * tscale), int(152 * tscale))
        user32.PostMessageW(tray.hwnd, WM_LBUTTONDOWN, 1, pt_xy)
        time.sleep(0.04)
        user32.PostMessageW(tray.hwnd, WM_LBUTTONUP, 0, pt_xy)
        time.sleep(1.0)
        quick_hwnd = find_window_for_pid(proc.pid, QUICK_CLASS)
        if not quick_hwnd or not user32.IsWindowVisible(quick_hwnd):
            # Fallback: real Alt+Tilde hotkey via keyboard hook.
            user32.keybd_event(0x12, 0, 0, 0)  # VK_MENU down
            time.sleep(0.05)
            user32.keybd_event(0xC0, 0, 0, 0)  # VK_OEM_3 down
            time.sleep(0.05)
            user32.keybd_event(0xC0, 0, 2, 0)
            user32.keybd_event(0x12, 0, 2, 0)
            time.sleep(1.0)
            if quick_hwnd and not user32.IsWindowVisible(quick_hwnd):
                user32.ShowWindow(quick_hwnd, 4)
            quick_hwnd = find_window_for_pid(proc.pid, QUICK_CLASS)
        if not quick_hwnd or not user32.IsWindowVisible(quick_hwnd):
            raise RuntimeError("Quick switch window did not open")
        quick = WindowTarget(quick_hwnd)
        # Do not call bring_front (would change focus and close popup); it is WS_EX_TOPMOST.
        user32.SetWindowPos(quick_hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
        time.sleep(0.8)
        quick_img = quick.capture("quick")
        qscale = user32.GetDpiForWindow(quick.hwnd) / 96.0
        quick_annot, _ = render_grid_panel(quick_img, [
            Badge(180, 44), Badge(180, 85), Badge(180, 250)
        ], qscale)
        # Hide quick via its WM_KEYDOWN handler.
        user32.PostMessageW(quick_hwnd, WM_KEYDOWN, VK_ESCAPE, 0)
        time.sleep(0.4)

        # Settings drawer: bring main back and click gear icon.
        user32.PostMessageW(main.hwnd, show_msg, 0, 0)
        time.sleep(0.4)
        main.bring_front(left, top, settle=0.6)
        main.click_dip(1159, 23, scale, settle=0.9)   # 设置齿轮
        main.bring_front(left, top, settle=0.5)
        settings_shot, _ = render_grid_panel(main.capture("settings"), [
            Badge(1219, 179), Badge(1219, 312), Badge(1190, 399), Badge(1190, 456), Badge(1060, 610)
        ], scale, drawer_crop)
        main.click_dip(1248, 76, scale, settle=0.3)

        # ---------------------------------------------------------------- compose 5 pages
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        main_card, _ = render_grid_panel(main_full, b1, scale)
        # Re-layout 01 as a single wide hero image with 6 notes in 2 columns.
        page1 = compose_hero(
            "主界面 · 点亮键帽即可连发",
            "打开程序 → 选择方案 → 点亮要连发的键帽（绿灯）→ 点击「启动连发」。所有修改自动保存并立即生效。",
            main_card,
            [
                "方案页签：点击切换方案；右侧「游戏内切换」键帽可改快速切换热键（默认 Alt + `）。",
                "键盘区：点击键帽开启 / 关闭连发（键帽右上角绿灯亮）；底部色条提示被奔跑（蓝）或连招（橙）占用。",
                "连发时序：按下 / 抬起默认 7+7ms（约 71 次/秒）；低于 7ms 仅提示偏快，仍可保存使用。",
                "功能卡片：显示职业辅助、一键连招与一键奔跑概览，点卡片下方链接打开对应设置抽屉。",
                "后台服务胶囊：显示服务红绿灯状态（未运行 / 需更新 / 运行中），点击打开服务管理抽屉。",
                "启动连发开关：点击开始或停止连发，开关上的键帽显示游戏内热键（默认 Alt+F12）。",
            ],
        )
        page1.save(OUT_DIR / "01-main.png")

        page2 = compose_canvas(
            "连招 · 奔跑 · 职业辅助",
            "点主界面功能卡片下方的链接打开对应抽屉；抽屉右上角的开关控制该功能是否启用，所有修改自动保存。",
            [
                {"heading": "一键连招抽屉", "img": combo_shot, "notes": [
                    "连招总开关：开启后连招才在游戏内生效。",
                    "触发键：在游戏里按下这个键（如 V）即按顺序打出整套连招。",
                    "输出键与等待毫秒：下方依次设置打出的键与每步间隔，右侧 × 可删除该步。",
                    "新建连招：一个方案可保存多组连招，展开其他连招卡片即可切换编辑。",
                ]},
                {"heading": "一键奔跑抽屉", "img": run_shot, "notes": [
                    "奔跑总开关：与主界面一键奔跑卡片右上角开关联动。",
                    "方向键：默认 Up / Down / Left / Right，点击方向键帽可改绑，四个方向不可重复。",
                    "作用范围：方向键「所有方案」共用，或切到「仅本方案」使用独立方向键。",
                    "起跑时序：搓招保护默认 150ms，低于 150ms 提示易误触；下方还可调双击间隔与按键脉冲。",
                    "游戏内开关：连发运行时按此热键（默认 F10）临时开关一键奔跑。",
                ]},
                {"heading": "职业辅助抽屉", "img": cls_shot, "notes": [
                    "旅人开关：开启后配置下方的技能键与发射键（默认 Z）。",
                    "技能键与发射键：「＋ 添加」录入按住时要连发的技能键，发射键用于自动发射流星。",
                    "战法开关：战法自动炫纹的发射键仅限小键盘按键，关闭时下方设置呈半透明。",
                    "剑宗帝剑延迟：帝剑键下方设置首刀后的延迟毫秒数（默认 200ms）。",
                ]},
            ],
            columns=3, card_w=520,
        )
        page2.save(OUT_DIR / "02-keys.png")

        page3 = compose_canvas(
            "服务管理 · 游戏开了自动开连发",
            "点「启动连发」左侧的「后台服务」状态胶囊打开服务管理。第一次使用点「安装并启动」，看到绿灯「运行中」即完成。",
            [
                {"heading": "状态与操作", "img": svc_status_shot, "notes": [
                    "服务状态卡：未安装时红灯提示，点「安装并启动」一键注册并启动服务（截图为隔离演示环境，未安装服务）。",
                    "程序版本：显示当前 EXE 版本与路径，可「从文件更新…」原位升级。",
                    "游戏检测：自动从运行中的 DNF.exe 识别会话与路径，无需写死游戏安装目录。",
                    "检测间隔与延迟：可按需微调检测间隔与动作延迟，保存后约 1 秒内生效。",
                ]},
                {"heading": "进程与规则", "img": svc_rules_shot, "notes": [
                    "保持游戏优先级：开启后游戏运行时自动切换优先级（正常 / 高于正常）。",
                    "游戏退出后关闭 DNF 启动器：游戏运行过并退出满 1 分钟后才关闭，不影响下载与更新。",
                    "延迟结束的进程：已添加的进程以键帽形式显示，右侧 × 删除；点「选择进程…」添加。",
                    "限制资源的进程：下方四组进程列表均可在抽屉内向下滚动查看与编辑。",
                ]},
                {"heading": "选择进程浮层", "img": svc_picker_shot, "notes": [
                    "搜索框与刷新：输入进程名或路径片段实时筛选，回车可直接添加；点「刷新」立即重读进程列表。",
                    "进程列表：显示名称、路径与「后台 / 已添加」标签；已添加的行不可重复点选。",
                    "底部计数与完成：显示「已添加 N 项 · 可继续选择」，多选时点「完成」关闭浮层。",
                ]},
            ],
            columns=3, card_w=520,
        )
        page3.save(OUT_DIR / "03-service.png")

        page4 = compose_canvas(
            "游戏工具箱 · 精简组件与修复",
            "点顶栏扳手图标打开游戏工具箱。所有操作只在手动点击按钮时执行，必须先关闭 DNF；下载与更新组件永远不会被改动。",
            [
                {"heading": "目录与无用组件", "img": tb_top_shot, "notes": [
                    "游戏目录：显示识别到的游戏根目录与来源（截图中为沙箱演示目录与上次使用来源）。",
                    "目录操作：「选择目录…」手动指定、「重新识别」重新查找、「打开」在资源管理器查看。",
                    "禁用与恢复：点「禁用无用组件」或「恢复全部」批量处理，右侧显示「已禁用 N / M 项」。",
                    "组件状态：逐项显示已禁用 / 未禁用 / 未安装；禁用文件先改名备份，原位置只放带标记的占位目录。",
                ]},
                {"heading": "清理与修复（向下滚动）", "img": tb_bottom_shot, "notes": [
                    "清理日志与缓存：删除游戏日志、崩溃记录和用户缓存但保留 DNF.cfg；按钮需点两次确认（清理 → 确认清理）。",
                    "修复黑屏 / 连接服务器：清空 LocalLow\\DNF 全部用户缓存（含 DNF.cfg 画面设置，画面会恢复默认）；同样两步确认，所有操作需先关闭 DNF。",
                ]},
            ],
            columns=2, card_w=560,
        )
        page4.save(OUT_DIR / "04-toolbox.png")

        page5 = compose_canvas(
            "游戏内快捷操作 · 托盘 · 软件设置",
            "关闭窗口后程序驻留托盘继续运行：左键托盘图标打开主界面，右键托盘图标打开菜单（左键单击托盘菜单项直接执行）。",
            [
                {"heading": "快速切换方案（Alt + `）", "img": quick_annot, "notes": [
                    "筛选与热键：直接输入文字筛选方案，右上角显示当前切换热键。",
                    "方案列表：↑↓ 或鼠标选择，Enter 切换并启动连发，Esc 关闭。",
                    "快捷键操作：底部提示各按键作用；当前方案右侧标注「当前」。",
                ]},
                {"heading": "托盘右键菜单", "img": tray_annot, "notes": [
                    "启动 / 停止连发：一键开关连发，右侧显示开关与热键。",
                    "一键奔跑：开关一键奔跑功能，右侧同样显示热键 F10。",
                    "快速切换方案：弹出方案切换小窗（等同于 Alt + `）。",
                    "显示主界面：重新打开主窗口。",
                    "退出：完全退出程序并释放全部按键。",
                ]},
                {"heading": "软件设置（齿轮图标）", "img": settings_shot, "notes": [
                    "启动选项：「运行后自动隐藏到托盘」默认开启；下方另有「登录 Windows 时运行」。",
                    "游戏内开关：开启屏蔽 Windows 键、开启提示音（独占全屏看不到提示卡时建议开提示音）。",
                    "开关连发热键：默认 Alt+F12，只在 DNF 前台生效，右键捕获框可清除；与快速切换、奔跑热键冲突时拒绝保存。",
                    "快速切换热键：默认 Alt + `，在任何窗口都可弹出方案切换小窗。",
                    "诊断：查看连发引擎状态、计时精度、累计发键 / 跳过周期与热键冲突数。",
                ]},
            ],
            columns=3, card_w=520,
        )
        page5.save(OUT_DIR / "05-tray.png")
        if keep_work:
            raw_dir = WORK / "raw"
            raw_dir.mkdir(parents=True, exist_ok=True)
            main_full.save(raw_dir / "main-full.png")
            for name, im in [("combo", combo_shot), ("run", run_shot), ("cls", cls_shot),
                             ("svc-status", svc_status_shot), ("svc-rules", svc_rules_shot), ("svc-picker", svc_picker_shot),
                             ("tb-top", tb_top_shot), ("tb-bottom", tb_bottom_shot), ("settings", settings_shot)]:
                im.save(raw_dir / f"{name}.png")
        print("Saved 5 manual images to", OUT_DIR)
    finally:
        stop_client(proc)
        if not keep_work:
            shutil.rmtree(WORK, ignore_errors=True)


def compose_hero(title: str, subtitle: str, hero: Image.Image, notes: list[str]) -> Image.Image:
    margin = 44
    if hero.width > 1450:
        ratio = 1450 / hero.width
        hero = hero.resize((int(hero.width * ratio), int(hero.height * ratio)), Image.LANCZOS)
    card_w = hero.width + 48
    width = max(1500, card_w + margin * 2)
    txt_f = font(18)
    line_h = 29
    d0 = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    col_w = (card_w - 60) // 2 - 40
    heights = []
    for n in notes:
        heights.append(len(wrap_text(d0, n, txt_f, col_w)) * line_h + 8)
    note_block_h = sum(heights[::2]) + sum(heights[1::2])  # rough upper bound replaced below
    rows_l, rows_r = heights[0::2], heights[1::2]
    note_h = max(sum(rows_l), sum(rows_r)) + 28
    total_h = 138 + 62 + hero.height + 20 + note_h + 24
    canvas = Image.new("RGB", (width, total_h), BG)
    draw = ImageDraw.Draw(canvas)
    draw.text((margin, 30), title, font=font(30, bold=True), fill=INK)
    draw.text((margin, 82), subtitle, font=font(19), fill=SUB)
    x = (width - card_w) // 2
    y = 138
    h = 62 + hero.height + 20 + note_h
    draw.rounded_rectangle((x, y, x + card_w, y + h), radius=14, fill=CARD, outline=BORDER, width=2)
    draw.text((x + 28, y + 20), "主界面全景（1280×800 逻辑分辨率）", font=font(20, bold=True), fill=ACCENT_DARK)
    ix, iy = x + (card_w - hero.width) // 2, y + 62
    canvas.paste(hero, (ix, iy))
    ty = iy + hero.height + 20
    for col, chunk in enumerate([notes[0::2], notes[1::2]]):
        cy = ty
        cx0 = x + 28 + col * (col_w + 56)
        for note in chunk:
            lines = wrap_text(draw, note, txt_f, col_w)
            for ln_i, ln in enumerate(lines):
                if ln_i == 0:
                    draw_number(draw, cx0 + 11, cy + 13, notes.index(note) + 1, r=11)
                draw.text((cx0 + 30, cy), ln, font=txt_f, fill=INK)
                cy += line_h
            cy += 8
    return canvas


def main() -> None:
    parser = argparse.ArgumentParser(description="Regenerate operation manual screenshots safely.")
    parser.add_argument("--exe", type=Path, default=None, help="Path to DNFAutoFire.exe (defaults to newest build/release-*/DNFAutoFire.exe)")
    parser.add_argument("--keep-work", action="store_true", help="Keep build/manual-capture temporary files for inspection")
    args = parser.parse_args()
    exe = args.exe
    if exe is None:
        candidates = sorted((ROOT / "build").glob("release-*/DNFAutoFire.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
        exe = candidates[0] if candidates else ROOT / "dist" / "DNFAutoFire.exe"
    exe = exe.resolve()
    if not exe.is_file():
        raise SystemExit(f"Executable not found: {exe}")
    capture_all(exe, args.keep_work)


if __name__ == "__main__":
    main()
