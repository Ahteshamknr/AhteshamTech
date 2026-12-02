#!/usr/bin/env python3
"""
AhteshamTech Smart Ambilight — Windows PC Screen-Sync Companion
Supports Wi-Fi UDP (Auto-Discovery on 21325, streaming on 19446 / WLED 21324)
and USB Serial Adalight (auto baud upgrade 115200 -> 460800/921600),
with automatic Letterbox + Pillarbox black-bar detection.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import math
import os
import socket
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass, asdict
from typing import Callable, List, Optional, Tuple

try:
    import numpy as np
except ImportError:
    np = None

try:
    import mss as _mss_mod
except ImportError:
    _mss_mod = None

try:
    from PIL import Image, ImageGrab, ImageTk
except ImportError:
    Image = None
    ImageGrab = None
    ImageTk = None

try:
    import serial
    import serial.tools.list_ports
except ImportError:
    serial = None

import tkinter as tk
from tkinter import ttk, messagebox


CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".ahtesham_ambilight_pc.json")
SAMPLE_W = 160
SAMPLE_H = 90
AT_UDP_PORT = 19446
WLED_UDP_PORT = 21324
DISC_UDP_PORT = 21325


@dataclass
class AppConfig:
    transport: str = "wifi"          # "wifi" or "usb"
    esp_ip: str = "ambilight.local"
    udp_protocol: str = "at"         # "at" (19446) or "wled" (21324)
    com_port: str = ""
    usb_baud: int = 921600
    monitor_idx: int = 0
    top_count: int = 36
    bottom_count: int = 36
    left_count: int = 24
    right_count: int = 24
    start_corner: int = 0            # 0=BL, 1=TL, 2=TR, 3=BR
    direction: int = 0               # 0=CW, 1=CCW
    target_fps: int = 45
    edge_depth_pct: int = 14
    brightness: int = 100            # 10..100 %
    vibrance: float = 1.35
    gamma: float = 2.1
    smoothing: int = 45              # 0..90 %
    bias_floor: int = 4              # 0..30 minimum warm bias light
    bar_mode: str = "auto"           # auto, letterbox, off, cinema219, manual
    bar_threshold: int = 14
    manual_tb_pct: int = 0
    manual_lr_pct: int = 0
    stop_action: str = "idle"        # "idle" or "off"


# ---------------- WINDOWS MONITOR ENUMERATION & FAST GDI CAPTURE ----------------
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        user32 = ctypes.windll.user32
        if hasattr(user32, "SetProcessDpiAwarenessContext"):
            user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
            return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _init_win32_gdi():
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    g32 = ctypes.WinDLL("gdi32", use_last_error=True)
    u32.GetDC.argtypes = [wintypes.HWND]
    u32.GetDC.restype = wintypes.HDC
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    u32.ReleaseDC.restype = ctypes.c_int
    g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    g32.CreateCompatibleDC.restype = wintypes.HDC
    g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    g32.SelectObject.restype = wintypes.HGDIOBJ
    g32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
    g32.SetStretchBltMode.restype = ctypes.c_int
    g32.StretchBlt.argtypes = [
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.DWORD,
    ]
    g32.StretchBlt.restype = wintypes.BOOL
    g32.GetDIBits.argtypes = [
        wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
    ]
    g32.GetDIBits.restype = ctypes.c_int
    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    g32.DeleteObject.restype = wintypes.BOOL
    g32.DeleteDC.argtypes = [wintypes.HDC]
    g32.DeleteDC.restype = wintypes.BOOL
    return u32, g32


def list_monitors() -> List[Tuple[int, int, int, int, str]]:
    """Return list of (left, top, width, height, label) monitors on Windows."""
    _enable_dpi_awareness()
    if _mss_mod is not None:
        try:
            with _mss_mod.mss() as sct:
                mons = []
                for idx, m in enumerate(sct.monitors[1:], start=1):
                    mons.append((m["left"], m["top"], m["width"], m["height"], f"Monitor {idx} ({m['width']}x{m['height']})"))
                if mons:
                    return mons
        except Exception:
            pass

    if sys.platform == "win32":
        try:
            user32 = ctypes.windll.user32
            found: List[Tuple[int, int, int, int, str]] = []
            cb_type = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(_RECT), wintypes.LPARAM)

            def _cb(hmon, hdc, lprect, lparam):
                r = lprect.contents
                w = max(1, r.right - r.left)
                h = max(1, r.bottom - r.top)
                idx = len(found) + 1
                found.append((r.left, r.top, w, h, f"Display {idx} ({w}x{h} @ {r.left},{r.top})"))
                return 1

            user32.EnumDisplayMonitors(0, 0, cb_type(_cb), 0)
            if found:
                return found
            sw = user32.GetSystemMetrics(0) or 1920
            sh = user32.GetSystemMetrics(1) or 1080
            return [(0, 0, sw, sh, f"Primary ({sw}x{sh})")]
        except Exception:
            pass
    return [(0, 0, 1920, 1080, "Primary Display")]


class FastScreenGrabber:
    """Downscaled screen capture returning SAMPLE_W x SAMPLE_H uint8 RGB rows."""

    def __init__(self) -> None:
        self.backend_name = "None"
        self._sct = None
        self._gdi = _init_win32_gdi() if sys.platform == "win32" else None
        if _mss_mod is not None:
            try:
                self._sct = _mss_mod.mss()
                self.backend_name = "MSS Fast Capture"
            except Exception:
                self._sct = None
        if self._sct is None and sys.platform == "win32":
            self.backend_name = "Windows GDI StretchBlt (No-Dep)"
        elif self._sct is None and ImageGrab is not None:
            self.backend_name = "Pillow ImageGrab"

    def grab_rgb_grid(self, mon: Tuple[int, int, int, int]) -> List[List[Tuple[int, int, int]]]:
        left, top, w, h = mon
        if self._sct is not None:
            raw = self._sct.grab({"left": left, "top": top, "width": w, "height": h})
            if np is not None:
                arr = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
                ys = np.linspace(0, raw.height - 1, SAMPLE_H, dtype=np.int32)
                xs = np.linspace(0, raw.width - 1, SAMPLE_W, dtype=np.int32)
                sub = arr[np.ix_(ys, xs)][:, :, 2::-1]
                return [[(int(c[0]), int(c[1]), int(c[2])) for c in row] for row in sub]
            bgra = raw.bgra
            grid = []
            for sy in range(SAMPLE_H):
                ry = min(raw.height - 1, (sy * raw.height) // SAMPLE_H)
                row_off = ry * raw.width * 4
                row = []
                for sx in range(SAMPLE_W):
                    rx = min(raw.width - 1, (sx * raw.width) // SAMPLE_W)
                    p = row_off + rx * 4
                    row.append((bgra[p + 2], bgra[p + 1], bgra[p]))
                grid.append(row)
            return grid

        if sys.platform == "win32":
            try:
                return self._grab_gdi_stretch(left, top, w, h)
            except OSError as gdi_err:
                if ImageGrab is not None:
                    try:
                        im = ImageGrab.grab(bbox=(left, top, left + w, top + h), all_screens=True).resize((SAMPLE_W, SAMPLE_H))
                        px = list(im.getdata())
                        return [px[r * SAMPLE_W : (r + 1) * SAMPLE_W] for r in range(SAMPLE_H)]
                    except Exception:
                        pass
                raise RuntimeError(
                    f"{gdi_err}. If launched from an IDE/restricted shell, start Run_Ambilight_PC.bat directly from Windows Explorer."
                ) from gdi_err

        if ImageGrab is not None:
            im = ImageGrab.grab(bbox=(left, top, left + w, top + h), all_screens=True).resize((SAMPLE_W, SAMPLE_H))
            px = list(im.getdata())
            return [px[r * SAMPLE_W : (r + 1) * SAMPLE_W] for r in range(SAMPLE_H)]

        raise RuntimeError("No supported screen capture backend available.")

    def _grab_gdi_stretch(self, left: int, top: int, w: int, h: int) -> List[List[Tuple[int, int, int]]]:
        user32, gdi32 = self._gdi
        hdc_screen = user32.GetDC(None)
        if not hdc_screen:
            raise OSError(f"GetDC(0) failed (err {ctypes.get_last_error()}).")
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        bmp = gdi32.CreateCompatibleBitmap(hdc_screen, SAMPLE_W, SAMPLE_H)
        old_obj = gdi32.SelectObject(hdc_mem, bmp)
        try:
            gdi32.SetStretchBltMode(hdc_mem, 3)  # COLORONCOLOR: fast, crisp edge downscale
            ok = gdi32.StretchBlt(hdc_mem, 0, 0, SAMPLE_W, SAMPLE_H, hdc_screen, left, top, w, h, 0x00CC0020)
            if not ok:
                raise OSError(f"StretchBlt denied/failed (Win32 err {ctypes.get_last_error()})")
            bmi = _BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = SAMPLE_W
            bmi.bmiHeader.biHeight = -SAMPLE_H  # top-down rows
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 24
            bmi.bmiHeader.biCompression = 0  # BI_RGB
            stride = ((SAMPLE_W * 3 + 3) & ~3)
            buf = ctypes.create_string_buffer(stride * SAMPLE_H)
            gdi32.GetDIBits(hdc_mem, bmp, 0, SAMPLE_H, buf, ctypes.byref(bmi), 0)
            raw = buf.raw
            grid: List[List[Tuple[int, int, int]]] = []
            for y in range(SAMPLE_H):
                base = y * stride
                row = []
                for x in range(SAMPLE_W):
                    p = base + x * 3
                    row.append((raw[p + 2], raw[p + 1], raw[p]))
                grid.append(row)
            return grid
        finally:
            gdi32.SelectObject(hdc_mem, old_obj)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(None, hdc_screen)

    def close(self) -> None:
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass


# ---------------- AUTOMATIC BLACK-BAR DETECTOR ----------------
class BlackBarDetector:
    """
    Detects top/bottom (Letterbox) and left/right (Pillarbox) black bars
    using inner-span high-percentile luma with fast-expand & hysteresis lock.
    """

    def __init__(self) -> None:
        self.top = 0
        self.bottom = 0
        self.left = 0
        self.right = 0
        self._cand_top = 0
        self._cand_bot = 0
        self._cand_left = 0
        self._cand_right = 0
        self._streak = 0

    @staticmethod
    def _scan_luma_p92(vals: List[int]) -> int:
        if not vals:
            return 0
        vals.sort()
        idx = int(len(vals) * 0.92)
        if idx >= len(vals):
            idx = len(vals) - 1
        return vals[idx]

    def update(self, grid: List[List[Tuple[int, int, int]]], mode: str, thresh: int, man_tb_pct: int, man_lr_pct: int) -> Tuple[int, int, int, int]:
        h = len(grid)
        w = len(grid[0]) if h else 0
        if h < 12 or w < 12 or mode == "off":
            self.top = self.bottom = self.left = self.right = 0
            return (0, 0, 0, 0)

        if mode == "cinema219":
            tb = max(0, int(round(h * 0.125)))
            self.top, self.bottom, self.left, self.right = tb, tb, 0, 0
            return (self.top, self.bottom, 0, 0)

        if mode == "manual":
            tb = min(h // 3, int(round(h * man_tb_pct / 100.0)))
            lr = min(w // 3, int(round(w * man_lr_pct / 100.0)))
            self.top, self.bottom, self.left, self.right = tb, tb, lr, lr
            return (tb, tb, lr, lr)

        x0 = max(1, int(w * 0.10))
        x1 = min(w - 1, int(w * 0.90))
        y0 = max(1, int(h * 0.10))
        y1 = min(h - 1, int(h * 0.90))
        max_tb = int(h * 0.29)
        max_lr = int(w * 0.29)

        def row_luma(y: int) -> int:
            return self._scan_luma_p92([(r * 77 + g * 150 + b * 29) >> 8 for (r, g, b) in grid[y][x0:x1]])

        def col_luma(x: int) -> int:
            return self._scan_luma_p92([(grid[y][x][0] * 77 + grid[y][x][1] * 150 + grid[y][x][2] * 29) >> 8 for y in range(y0, y1)])

        dt = 0
        while dt < max_tb and row_luma(dt) <= thresh:
            dt += 1
        db = 0
        while db < max_tb and row_luma(h - 1 - db) <= thresh:
            db += 1

        if mode == "letterbox":
            dl = dr = 0
        else:
            dl = 0
            while dl < max_lr and col_luma(dl) <= thresh:
                dl += 1
            dr = 0
            while dr < max_lr and col_luma(w - 1 - dr) <= thresh:
                dr += 1

        # Reject dark transitions / fade-to-black scenes cleanly
        if (h - dt - db) < int(h * 0.42) or (w - dl - dr) < int(w * 0.42):
            return (self.top, self.bottom, self.left, self.right)

        # Fast-expand immediately if bright scene pixels spill into existing crop
        if dt < self.top:
            self.top = dt
        if db < self.bottom:
            self.bottom = db
        if dl < self.left:
            self.left = dl
        if dr < self.right:
            self.right = dr

        # Asymmetric stability lock before tightening inward crops
        if (abs(dt - self._cand_top) <= 2 and abs(db - self._cand_bot) <= 2
                and abs(dl - self._cand_left) <= 2 and abs(dr - self._cand_right) <= 2):
            self._streak += 1
        else:
            self._cand_top, self._cand_bot, self._cand_left, self._cand_right = dt, db, dl, dr
            self._streak = 1

        if self._streak >= 14:
            self.top = dt
            self.bottom = db
            self.left = dl
            self.right = dr

        return (self.top, self.bottom, self.left, self.right)


# ---------------- EDGE ZONE SAMPLER & COLOR PIPELINE ----------------
def _sample_region(grid: List[List[Tuple[int, int, int]]], y0: int, y1: int, x0: int, x1: int) -> Tuple[int, int, int]:
    y0 = max(0, min(len(grid) - 1, y0))
    y1 = max(y0 + 1, min(len(grid), y1))
    w = len(grid[0])
    x0 = max(0, min(w - 1, x0))
    x1 = max(x0 + 1, min(w, x1))
    sr = sg = sb = cnt = 0
    for y in range(y0, y1):
        row = grid[y]
        for x in range(x0, x1):
            r, g, b = row[x]
            sr += r
            sg += g
            sb += b
            cnt += 1
    if cnt == 0:
        return (0, 0, 0)
    return (sr // cnt, sg // cnt, sb // cnt)


def _enhance_rgb(r: int, g: int, b: int, vibrance: float, gamma_lut: List[int], bri_pct: int, bias_floor: int) -> Tuple[int, int, int]:
    if vibrance != 1.0:
        avg = (r + g + b) / 3.0
        r = max(0, min(255, int(round(avg + (r - avg) * vibrance))))
        g = max(0, min(255, int(round(avg + (g - avg) * vibrance))))
        b = max(0, min(255, int(round(avg + (b - avg) * vibrance))))
    r = gamma_lut[r]
    g = gamma_lut[g]
    b = gamma_lut[b]
    if bias_floor > 0:
        # Gentle warm bias baseline so dark scenes reduce eye fatigue
        r = max(r, bias_floor)
        g = max(g, int(bias_floor * 0.72))
        b = max(b, int(bias_floor * 0.40))
    if bri_pct < 100:
        r = (r * bri_pct) // 100
        g = (g * bri_pct) // 100
        b = (b * bri_pct) // 100
    return (r, g, b)


def compute_perimeter_leds(
    grid: List[List[Tuple[int, int, int]]],
    crop: Tuple[int, int, int, int],
    cfg: AppConfig,
    gamma_lut: List[int],
) -> List[Tuple[int, int, int]]:
    h = len(grid)
    w = len(grid[0])
    ct, cb, cl, cr = crop
    ay0 = ct
    ay1 = max(ay0 + 4, h - cb)
    ax0 = cl
    ax1 = max(ax0 + 4, w - cr)
    ah = ay1 - ay0
    aw = ax1 - ax0
    depth_y = max(2, int(round(ah * cfg.edge_depth_pct / 100.0)))
    depth_x = max(2, int(round(aw * cfg.edge_depth_pct / 100.0)))

    def edge_samples(edge_name: str) -> List[Tuple[int, int, int]]:
        res: List[Tuple[int, int, int]] = []
        if edge_name == "top":
            n = max(0, cfg.top_count)
            for i in range(n):
                sx0 = ax0 + (i * aw) // max(1, n)
                sx1 = ax0 + ((i + 1) * aw) // max(1, n)
                res.append(_sample_region(grid, ay0, ay0 + depth_y, sx0, sx1))
        elif edge_name == "right":
            n = max(0, cfg.right_count)
            for i in range(n):
                sy0 = ay0 + (i * ah) // max(1, n)
                sy1 = ay0 + ((i + 1) * ah) // max(1, n)
                res.append(_sample_region(grid, sy0, sy1, ax1 - depth_x, ax1))
        elif edge_name == "bottom":
            n = max(0, cfg.bottom_count)
            for i in range(n):
                sx1 = ax1 - (i * aw) // max(1, n)
                sx0 = ax1 - ((i + 1) * aw) // max(1, n)
                res.append(_sample_region(grid, ay1 - depth_y, ay1, sx0, sx1))
        elif edge_name == "left":
            n = max(0, cfg.left_count)
            for i in range(n):
                sy1 = ay1 - (i * ah) // max(1, n)
                sy0 = ay1 - ((i + 1) * ah) // max(1, n)
                res.append(_sample_region(grid, sy0, sy1, ax0, ax0 + depth_x))
        return res

    # Back-view CW edges starting at BL (0), TL (1), TR (2), BR (3)
    cw_orders = [
        ("left", "top", "right", "bottom"),
        ("top", "right", "bottom", "left"),
        ("right", "bottom", "left", "top"),
        ("bottom", "left", "top", "right"),
    ]
    edges_data = {name: edge_samples(name) for name in ("left", "top", "right", "bottom")}
    seq: List[Tuple[int, int, int]] = []
    for name in cw_orders[cfg.start_corner % 4]:
        seq.extend(edges_data[name])
    if cfg.direction == 1:
        seq.reverse()
    return [_enhance_rgb(r, g, b, cfg.vibrance, gamma_lut, cfg.brightness, cfg.bias_floor) for (r, g, b) in seq]


# ---------------- TRANSPORT & DISCOVERY ----------------
def discover_esp32(timeout: float = 1.2) -> Optional[dict]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(timeout)
    try:
        sock.sendto(b"AT_AMBI_WHO", ("255.255.255.255", DISC_UDP_PORT))
        data, addr = sock.recvfrom(2048)
        info = json.loads(data.decode("utf-8", errors="replace"))
        info.setdefault("ip", addr[0])
        return info
    except Exception:
        return None
    finally:
        sock.close()


def fetch_esp_config(host_or_ip: str) -> Optional[dict]:
    try:
        with urllib.request.urlopen(f"http://{host_or_ip}/api/config", timeout=1.6) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def encode_at_udp_packet(leds: List[Tuple[int, int, int]]) -> bytes:
    n = len(leds)
    hdr = bytes([ord("A"), ord("T"), ord("L"), 0x01, (n >> 8) & 0xFF, n & 0xFF])
    payload = bytearray(n * 3)
    for i, (r, g, b) in enumerate(leds):
        payload[i * 3] = r
        payload[i * 3 + 1] = g
        payload[i * 3 + 2] = b
    return hdr + payload


def encode_wled_drgb_packet(leds: List[Tuple[int, int, int]], timeout_sec: int = 2) -> bytes:
    payload = bytearray(2 + len(leds) * 3)
    payload[0] = 2
    payload[1] = max(1, min(255, timeout_sec))
    for i, (r, g, b) in enumerate(leds):
        payload[2 + i * 3] = r
        payload[3 + i * 3] = g
        payload[4 + i * 3] = b
    return bytes(payload)


def encode_adalight_packet(leds: List[Tuple[int, int, int]]) -> bytes:
    n = max(1, len(leds))
    cnt = n - 1
    hi = (cnt >> 8) & 0xFF
    lo = cnt & 0xFF
    chk = hi ^ lo ^ 0x55
    out = bytearray(6 + n * 3)
    out[0:6] = bytes([ord("A"), ord("d"), ord("a"), hi, lo, chk])
    for i, (r, g, b) in enumerate(leds):
        out[6 + i * 3] = r
        out[7 + i * 3] = g
        out[8 + i * 3] = b
    return bytes(out)


# ---------------- STREAM WORKER ----------------
class AmbilightEngine:
    def __init__(self, on_preview: Callable[[List[List[Tuple[int, int, int]]], Tuple[int, int, int, int], List[Tuple[int, int, int]], dict], None], on_error: Callable[[str], None]) -> None:
        self.on_preview = on_preview
        self.on_error = on_error
        self.cfg = AppConfig()
        self.running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._gamma_lut = [0] * 256
        self._build_lut(self.cfg.gamma)
        self._prev_leds: List[Tuple[int, int, int]] = []
        self._detector = BlackBarDetector()

    def _build_lut(self, gamma_val: float) -> None:
        g = max(1.0, min(3.0, gamma_val))
        self._gamma_lut = [int(round(((i / 255.0) ** g) * 255.0)) for i in range(256)]

    def update_config(self, cfg: AppConfig) -> None:
        with self._lock:
            if abs(cfg.gamma - self.cfg.gamma) > 0.01:
                self._build_lut(cfg.gamma)
            self.cfg = cfg

    def start(self, cfg: AppConfig) -> None:
        if self.running:
            return
        self.update_config(cfg)
        self.running = True
        self._prev_leds = []
        self._detector = BlackBarDetector()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)

    def _run_loop(self) -> None:
        grabber = FastScreenGrabber()
        sock = None
        ser = None
        last_ui = 0.0
        fps_count = 0
        fps_win = time.perf_counter()
        cur_fps = 0

        try:
            with self._lock:
                c = AppConfig(**asdict(self.cfg))
            if c.transport == "wifi":
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                resolved_ip = socket.gethostbyname(c.esp_ip.strip() or "ambilight.local")
                port = WLED_UDP_PORT if c.udp_protocol == "wled" else AT_UDP_PORT
            else:
                if serial is None:
                    raise RuntimeError("pyserial not installed. Run: pip install pyserial")
                if not c.com_port:
                    raise RuntimeError("No USB COM port selected.")
                ser = serial.Serial(c.com_port, 115200, timeout=0.2, write_timeout=0.3)
                time.sleep(0.06)
                if c.usb_baud != 115200:
                    ser.write(f"AT+BAUD {c.usb_baud}\n".encode("ascii"))
                    ser.flush()
                    time.sleep(0.05)
                    ser.baudrate = c.usb_baud

            mons = list_monitors()
            while self.running:
                t0 = time.perf_counter()
                with self._lock:
                    c = AppConfig(**asdict(self.cfg))
                    lut = self._gamma_lut

                mon = mons[c.monitor_idx] if c.monitor_idx < len(mons) else mons[0]
                grid = grabber.grab_rgb_grid(mon[:4])
                crop = self._detector.update(grid, c.bar_mode, c.bar_threshold, c.manual_tb_pct, c.manual_lr_pct)
                leds = compute_perimeter_leds(grid, crop, c, lut)

                # Temporal EMA smoothing on PC side
                if self._prev_leds and len(self._prev_leds) == len(leds) and c.smoothing > 0:
                    alpha = 1.0 - (c.smoothing / 100.0) * 0.90
                    inv = 1.0 - alpha
                    leds = [
                        (
                            int(round(pr * inv + nr * alpha)),
                            int(round(pg * inv + ng * alpha)),
                            int(round(pb * inv + nb * alpha)),
                        )
                        for (pr, pg, pb), (nr, ng, nb) in zip(self._prev_leds, leds)
                    ]
                self._prev_leds = leds

                if c.transport == "wifi" and sock is not None:
                    pkt = encode_wled_drgb_packet(leds) if c.udp_protocol == "wled" else encode_at_udp_packet(leds)
                    sock.sendto(pkt, (resolved_ip, port))
                elif ser is not None:
                    ser.write(encode_adalight_packet(leds))

                fps_count += 1
                now = time.perf_counter()
                if now - fps_win >= 1.0:
                    cur_fps = fps_count
                    fps_count = 0
                    fps_win = now

                if now - last_ui >= 0.08:
                    last_ui = now
                    stats = {
                        "fps": cur_fps,
                        "backend": grabber.backend_name,
                        "top_pct": round(crop[0] * 100 / SAMPLE_H),
                        "bot_pct": round(crop[1] * 100 / SAMPLE_H),
                        "left_pct": round(crop[2] * 100 / SAMPLE_W),
                        "right_pct": round(crop[3] * 100 / SAMPLE_W),
                    }
                    self.on_preview(grid, crop, leds, stats)

                target_dt = 1.0 / max(10, min(75, c.target_fps))
                elapsed = time.perf_counter() - t0
                if elapsed < target_dt:
                    time.sleep(target_dt - elapsed)

            # Graceful yield/off packet on stop
            with self._lock:
                c = AppConfig(**asdict(self.cfg))
            if sock is not None and c.udp_protocol == "at":
                cmd = 1 if c.stop_action == "off" else 0
                sock.sendto(bytes([ord("A"), ord("T"), ord("X"), cmd]), (resolved_ip, AT_UDP_PORT))
            elif ser is not None:
                try:
                    ser.write(b"AT+ATX\nAT+BAUD 115200\n")
                    ser.flush()
                except Exception:
                    pass
        except Exception as exc:
            self.running = False
            self.on_error(str(exc))
        finally:
            grabber.close()
            if sock is not None:
                sock.close()
            if ser is not None:
                try:
                    ser.close()
                except Exception:
                    pass


# ---------------- DESKTOP GUI ----------------
class AmbilightGui:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("AhteshamTech Smart Ambilight — PC Screen Sync")
        self.root.geometry("980x690")
        self.root.configure(bg="#090d16")
        self.cfg = self._load_cfg()
        self.engine = AmbilightEngine(self._schedule_preview, self._schedule_error)
        self._monitors = list_monitors()
        self._build_ui()
        self._apply_cfg_to_vars()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _load_cfg(self) -> AppConfig:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            return AppConfig(**{k: v for k, v in data.items() if k in AppConfig.__dataclass_fields__})
        except Exception:
            return AppConfig()

    def _save_cfg(self) -> None:
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(asdict(self.cfg), f, indent=2)
        except Exception:
            pass

    def _build_ui(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TFrame", background="#090d16")
        style.configure("Card.TFrame", background="#121928")
        style.configure("TLabel", background="#121928", foreground="#eef3fb", font=("Segoe UI", 9))
        style.configure("Head.TLabel", background="#121928", foreground="#60a5fa", font=("Consolas", 10, "bold"))
        style.configure("TButton", padding=6)

        top = tk.Frame(self.root, bg="#121928", padx=14, pady=10, highlightthickness=1, highlightbackground="#25314b")
        top.pack(fill="x", padx=12, pady=(12, 8))
        tk.Label(top, text="AhteshamTech Ambilight Sync Studio (PC)", bg="#121928", fg="#eef3fb", font=("Segoe UI", 13, "bold")).pack(side="left")
        self.status_lbl = tk.Label(top, text="Ready (Stopped)", bg="#121928", fg="#94a3b8", font=("Consolas", 10))
        self.status_lbl.pack(side="right")

        body = tk.Frame(self.root, bg="#090d16")
        body.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        left = tk.Frame(body, bg="#121928", padx=12, pady=12, highlightthickness=1, highlightbackground="#25314b", width=405)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)

        right = tk.Frame(body, bg="#121928", padx=12, pady=12, highlightthickness=1, highlightbackground="#25314b")
        right.pack(side="left", fill="both", expand=True)

        # Connection Controls
        ttk.Label(left, text="1. CONNECTION & STRIP LAYOUT", style="Head.TLabel").pack(anchor="w", pady=(0, 6))
        r1 = tk.Frame(left, bg="#121928"); r1.pack(fill="x", pady=3)
        self.v_transport = tk.StringVar(value="wifi")
        tk.Radiobutton(r1, text="Wi-Fi UDP (Fast 60FPS)", variable=self.v_transport, value="wifi", bg="#121928", fg="#eef3fb", selectcolor="#182136").pack(side="left")
        tk.Radiobutton(r1, text="USB Serial (Adalight)", variable=self.v_transport, value="usb", bg="#121928", fg="#eef3fb", selectcolor="#182136").pack(side="left", padx=10)

        r2 = tk.Frame(left, bg="#121928"); r2.pack(fill="x", pady=3)
        tk.Label(r2, text="ESP32 IP:", bg="#121928", fg="#94a3b8", width=9, anchor="w").pack(side="left")
        self.v_ip = tk.StringVar()
        tk.Entry(r2, textvariable=self.v_ip, bg="#182136", fg="#eef3fb", insertbackground="#eef3fb", relief="flat").pack(side="left", fill="x", expand=True, ipady=4)
        tk.Button(r2, text="Auto-Find", command=self._auto_discover, bg="#2563eb", fg="#fff", relief="flat", padx=8).pack(side="left", padx=(6, 0))

        r2b = tk.Frame(left, bg="#121928"); r2b.pack(fill="x", pady=3)
        tk.Label(r2b, text="COM Port:", bg="#121928", fg="#94a3b8", width=9, anchor="w").pack(side="left")
        self.v_com = tk.StringVar()
        self.com_combo = ttk.Combobox(r2b, textvariable=self.v_com, width=12, state="readonly")
        self.com_combo.pack(side="left")
        tk.Button(r2b, text="Scan", command=self._refresh_ports, bg="#182136", fg="#eef3fb", relief="flat", padx=6).pack(side="left", padx=4)
        self.v_baud = tk.IntVar(value=921600)
        ttk.Combobox(r2b, textvariable=self.v_baud, values=[115200, 460800, 921600], width=8, state="readonly").pack(side="left", padx=4)

        r3 = tk.Frame(left, bg="#121928"); r3.pack(fill="x", pady=3)
        tk.Label(r3, text="Display:", bg="#121928", fg="#94a3b8", width=9, anchor="w").pack(side="left")
        self.v_mon = tk.StringVar()
        self.mon_combo = ttk.Combobox(r3, textvariable=self.v_mon, values=[m[4] for m in self._monitors], state="readonly")
        self.mon_combo.pack(side="left", fill="x", expand=True)

        # Strip counts T/B/L/R + Corner/Dir
        r4 = tk.Frame(left, bg="#121928"); r4.pack(fill="x", pady=5)
        self.v_top, self.v_bot, self.v_left, self.v_right = tk.IntVar(), tk.IntVar(), tk.IntVar(), tk.IntVar()
        for lbl, var in [("Top", self.v_top), ("Bot", self.v_bot), ("Left", self.v_left), ("Right", self.v_right)]:
            f = tk.Frame(r4, bg="#121928"); f.pack(side="left", expand=True, fill="x", padx=2)
            tk.Label(f, text=lbl, bg="#121928", fg="#94a3b8", font=("Consolas", 8)).pack()
            tk.Entry(f, textvariable=var, width=5, justify="center", bg="#182136", fg="#eef3fb", relief="flat").pack(fill="x", ipady=3)

        r5 = tk.Frame(left, bg="#121928"); r5.pack(fill="x", pady=3)
        self.v_corner = tk.StringVar()
        self.v_dir = tk.StringVar()
        self.corner_names = ["Bottom-Left", "Top-Left", "Top-Right", "Bottom-Right"]
        ttk.Combobox(r5, textvariable=self.v_corner, values=self.corner_names, width=13, state="readonly").pack(side="left")
        ttk.Combobox(r5, textvariable=self.v_dir, values=["Clockwise", "Counter-CW"], width=12, state="readonly").pack(side="left", padx=5)
        tk.Button(r5, text="Pull ESP", command=self._pull_esp_layout, bg="#182136", fg="#60a5fa", relief="flat", padx=6).pack(side="right")

        # Black-bar & Sync Tuning
        ttk.Label(left, text="2. AUTO BLACK-BAR & COLOR ENGINE", style="Head.TLabel").pack(anchor="w", pady=(10, 4))
        r6 = tk.Frame(left, bg="#121928"); r6.pack(fill="x", pady=3)
        tk.Label(r6, text="Black Bars:", bg="#121928", fg="#94a3b8", width=11, anchor="w").pack(side="left")
        self.v_barmode = tk.StringVar()
        ttk.Combobox(r6, textvariable=self.v_barmode, values=["auto", "letterbox", "off", "cinema219", "manual"], state="readonly").pack(side="left", fill="x", expand=True)

        self.v_fps = tk.IntVar()
        self.v_depth = tk.IntVar()
        self.v_bri = tk.IntVar()
        self.v_vib = tk.DoubleVar()
        self.v_smooth = tk.IntVar()
        self.v_bias = tk.IntVar()
        self.v_thresh = tk.IntVar()

        for text, var, f, t, res in [
            ("Target FPS", self.v_fps, 15, 60, 1),
            ("Edge Depth %", self.v_depth, 5, 30, 1),
            ("Brightness %", self.v_bri, 10, 100, 1),
            ("Saturation Boost", self.v_vib, 0.7, 2.2, 0.05),
            ("Smoothing %", self.v_smooth, 0, 88, 1),
            ("Bias Floor", self.v_bias, 0, 24, 1),
            ("Black Bar Luma", self.v_thresh, 4, 40, 1),
        ]:
            rf = tk.Frame(left, bg="#121928"); rf.pack(fill="x", pady=1)
            tk.Label(rf, text=text, bg="#121928", fg="#cbd5e1", width=16, anchor="w", font=("Segoe UI", 8)).pack(side="left")
            tk.Scale(rf, variable=var, from_=f, to=t, resolution=res, orient="horizontal", bg="#121928", fg="#60a5fa",
                     troughcolor="#182136", highlightthickness=0, showvalue=True, length=210, command=lambda _=None: self._push_live_cfg()).pack(side="right", fill="x", expand=True)

        btn_row = tk.Frame(left, bg="#121928"); btn_row.pack(fill="x", pady=(12, 0))
        self.start_btn = tk.Button(btn_row, text="Start Screen Sync", command=self._toggle_sync, bg="#10b981", fg="#042419", font=("Segoe UI", 10, "bold"), relief="flat", pady=8)
        self.start_btn.pack(side="left", fill="x", expand=True)

        # Right Preview Canvas
        ttk.Label(right, text="LIVE BLACK-BAR CROP & PERIMETER LED PREVIEW", style="Head.TLabel").pack(anchor="w", pady=(0, 8))
        self.canvas = tk.Canvas(right, bg="#05080f", highlightthickness=1, highlightbackground="#25314b")
        self.canvas.pack(fill="both", expand=True)
        self.metrics_lbl = tk.Label(right, text="Black Bar Auto-Crop: Top 0% | Bot 0% | Left 0% | Right 0%", bg="#121928", fg="#94a3b8", font=("Consolas", 9))
        self.metrics_lbl.pack(anchor="w", pady=(8, 0))
        self._refresh_ports()

    def _refresh_ports(self) -> None:
        ports = []
        if serial is not None:
            ports = [p.device for p in serial.tools.list_ports.comports()]
        self.com_combo["values"] = ports
        if ports and not self.v_com.get():
            self.v_com.set(ports[0])

    def _auto_discover(self) -> None:
        self.status_lbl.config(text="Scanning LAN UDP 21325...", fg="#60a5fa")
        self.root.update_idletasks()
        info = discover_esp32(1.4)
        if not info:
            self.status_lbl.config(text="No ESP32 replied on UDP 21325 (check Wi-Fi/AP)", fg="#f59e0b")
            return
        self.v_ip.set(info.get("ip", "192.168.4.1"))
        self._apply_esp_info(info)
        self.status_lbl.config(text=f"Found ESP32 @ {self.v_ip.get()}", fg="#34d399")

    def _pull_esp_layout(self) -> None:
        info = fetch_esp_config(self.v_ip.get().strip())
        if not info:
            messagebox.showwarning("Ambilight", f"Could not reach http://{self.v_ip.get()}/api/config")
            return
        self._apply_esp_info(info)
        self.status_lbl.config(text=f"Synced layout from {self.v_ip.get()}", fg="#34d399")

    def _apply_esp_info(self, info: dict) -> None:
        if "topCount" in info or "top" in info:
            self.v_top.set(int(info.get("topCount", info.get("top", 36))))
            self.v_bot.set(int(info.get("bottomCount", info.get("bottom", 36))))
            self.v_left.set(int(info.get("leftCount", info.get("left", 24))))
            self.v_right.set(int(info.get("rightCount", info.get("right", 24))))
        sc = int(info.get("startCorner", info.get("corner", 0))) % 4
        dr = int(info.get("direction", info.get("dir", 0))) % 2
        self.v_corner.set(self.corner_names[sc])
        self.v_dir.set("Counter-CW" if dr else "Clockwise")
        self._push_live_cfg()

    def _apply_cfg_to_vars(self) -> None:
        c = self.cfg
        self.v_transport.set(c.transport)
        self.v_ip.set(c.esp_ip)
        self.v_com.set(c.com_port)
        self.v_baud.set(c.usb_baud)
        if c.monitor_idx < len(self._monitors):
            self.v_mon.set(self._monitors[c.monitor_idx][4])
        elif self._monitors:
            self.v_mon.set(self._monitors[0][4])
        self.v_top.set(c.top_count)
        self.v_bot.set(c.bottom_count)
        self.v_left.set(c.left_count)
        self.v_right.set(c.right_count)
        self.v_corner.set(self.corner_names[c.start_corner % 4])
        self.v_dir.set("Counter-CW" if c.direction else "Clockwise")
        self.v_barmode.set(c.bar_mode)
        self.v_fps.set(c.target_fps)
        self.v_depth.set(c.edge_depth_pct)
        self.v_bri.set(c.brightness)
        self.v_vib.set(c.vibrance)
        self.v_smooth.set(c.smoothing)
        self.v_bias.set(c.bias_floor)
        self.v_thresh.set(c.bar_threshold)

    def _read_vars(self) -> AppConfig:
        mon_label = self.v_mon.get()
        mon_idx = next((i for i, m in enumerate(self._monitors) if m[4] == mon_label), 0)
        return AppConfig(
            transport=self.v_transport.get(),
            esp_ip=self.v_ip.get().strip(),
            udp_protocol="at",
            com_port=self.v_com.get(),
            usb_baud=int(self.v_baud.get() or 921600),
            monitor_idx=mon_idx,
            top_count=max(0, int(self.v_top.get() or 0)),
            bottom_count=max(0, int(self.v_bot.get() or 0)),
            left_count=max(0, int(self.v_left.get() or 0)),
            right_count=max(0, int(self.v_right.get() or 0)),
            start_corner=self.corner_names.index(self.v_corner.get()) if self.v_corner.get() in self.corner_names else 0,
            direction=1 if self.v_dir.get() == "Counter-CW" else 0,
            target_fps=int(self.v_fps.get()),
            edge_depth_pct=int(self.v_depth.get()),
            brightness=int(self.v_bri.get()),
            vibrance=float(self.v_vib.get()),
            gamma=2.1,
            smoothing=int(self.v_smooth.get()),
            bias_floor=int(self.v_bias.get()),
            bar_mode=self.v_barmode.get(),
            bar_threshold=int(self.v_thresh.get()),
        )

    def _push_live_cfg(self) -> None:
        try:
            self.cfg = self._read_vars()
            self.engine.update_config(self.cfg)
        except Exception:
            pass

    def _toggle_sync(self) -> None:
        if self.engine.running:
            self.engine.stop()
            self.start_btn.config(text="Start Screen Sync", bg="#10b981", fg="#042419")
            self.status_lbl.config(text="Stopped (ESP32 fell back to Ambient)", fg="#94a3b8")
            self._save_cfg()
        else:
            self.cfg = self._read_vars()
            self._save_cfg()
            self.engine.start(self.cfg)
            self.start_btn.config(text="Stop Screen Sync", bg="#ef4444", fg="#ffffff")
            self.status_lbl.config(text="Streaming Live...", fg="#34d399")

    def _schedule_preview(self, grid, crop, leds, stats) -> None:
        self.root.after(0, lambda: self._render_preview(grid, crop, leds, stats))

    def _schedule_error(self, msg: str) -> None:
        self.root.after(0, lambda: self._on_engine_err(msg))

    def _on_engine_err(self, msg: str) -> None:
        self.start_btn.config(text="Start Screen Sync", bg="#10b981", fg="#042419")
        self.status_lbl.config(text=f"Error: {msg}", fg="#f87171")
        messagebox.showerror("Sync Error", msg)

    def _render_preview(self, grid, crop, leds, stats) -> None:
        cw = max(240, self.canvas.winfo_width())
        ch = max(180, self.canvas.winfo_height())
        self.canvas.delete("all")
        mx, my = 46, 36
        bw, bh = cw - mx * 2, ch - my * 2

        # Draw miniature 32x18 screen mosaic
        cols, rows = 32, 18
        cell_w, cell_h = bw / cols, bh / rows
        for r in range(rows):
            gy = (r * SAMPLE_H) // rows
            for c in range(cols):
                gx = (c * SAMPLE_W) // cols
                red, grn, blu = grid[gy][gx]
                hx = f"#{red:02x}{grn:02x}{blu:02x}"
                self.canvas.create_rectangle(mx + c * cell_w, my + r * cell_h, mx + (c + 1) * cell_w + 1, my + (r + 1) * cell_h + 1, fill=hx, outline="")

        # Draw black-bar detected active frame rectangle
        ct, cb, cl, cr = crop
        rx0 = mx + (cl / SAMPLE_W) * bw
        rx1 = mx + ((SAMPLE_W - cr) / SAMPLE_W) * bw
        ry0 = my + (ct / SAMPLE_H) * bh
        ry1 = my + ((SAMPLE_H - cb) / SAMPLE_H) * bh
        self.canvas.create_rectangle(rx0, ry0, rx1, ry1, outline="#22d3ee", width=2, dash=(5, 4))

        # Draw outer LED beads around frame
        c_cfg = self.cfg
        pts: List[Tuple[float, float]] = []
        edge_pts = {
            "top": [(mx + (i + 0.5) * bw / max(1, c_cfg.top_count), my - 16) for i in range(c_cfg.top_count)],
            "right": [(mx + bw + 16, my + (i + 0.5) * bh / max(1, c_cfg.right_count)) for i in range(c_cfg.right_count)],
            "bottom": [(mx + bw - (i + 0.5) * bw / max(1, c_cfg.bottom_count), my + bh + 16) for i in range(c_cfg.bottom_count)],
            "left": [(mx - 16, my + bh - (i + 0.5) * bh / max(1, c_cfg.left_count)) for i in range(c_cfg.left_count)],
        }
        orders = [("left", "top", "right", "bottom"), ("top", "right", "bottom", "left"), ("right", "bottom", "left", "top"), ("bottom", "left", "top", "right")]
        for en in orders[c_cfg.start_corner % 4]:
            pts.extend(edge_pts[en])
        if c_cfg.direction == 1:
            pts.reverse()
        for idx, (px, py) in enumerate(pts):
            if idx < len(leds):
                r, g, b = leds[idx]
                self.canvas.create_oval(px - 5, py - 5, px + 5, py + 5, fill=f"#{r:02x}{g:02x}{b:02x}", outline="#fff" if idx == 0 else "")

        self.status_lbl.config(text=f"Live: {stats['fps']} FPS  |  {stats['backend']}", fg="#34d399")
        self.metrics_lbl.config(
            text=f"Black Bars Cropped: Top {stats['top_pct']}%  |  Bottom {stats['bot_pct']}%  |  Left {stats['left_pct']}%  |  Right {stats['right_pct']}%"
        )

    def _on_close(self) -> None:
        self.engine.stop()
        self._save_cfg()
        self.root.destroy()


def run_selftest() -> int:
    """Verify BlackBarDetector, perimeter mapping, and packet serializers offline."""
    # Build synthetic 21:9 letterbox frame with pure cyan top active area & orange bottom active area
    grid: List[List[Tuple[int, int, int]]] = []
    for y in range(SAMPLE_H):
        row = []
        for x in range(SAMPLE_W):
            if y < 12 or y >= SAMPLE_H - 12:
                row.append((4, 4, 4))  # letterbox black bar
            elif y < SAMPLE_H // 2:
                row.append((0, 220, 255))  # active cyan top
            else:
                row.append((255, 130, 0))  # active orange bottom
        grid.append(row)

    det = BlackBarDetector()
    crop = (0, 0, 0, 0)
    for _ in range(16):
        crop = det.update(grid, "auto", 14, 0, 0)
    assert crop[0] == 12 and crop[1] == 12 and crop[2] == 0 and crop[3] == 0, f"Unexpected letterbox crop: {crop}"

    # Verify fade-to-black scene keeps existing 12px letterbox crop
    black_grid = [[(2, 2, 2)] * SAMPLE_W for _ in range(SAMPLE_H)]
    held_crop = det.update(black_grid, "auto", 14, 0, 0)
    assert held_crop == crop, f"Fade-to-black broke crop: {held_crop}"

    cfg = AppConfig(top_count=4, right_count=2, bottom_count=4, left_count=2, start_corner=1, direction=0, bias_floor=0, brightness=100, vibrance=1.0)
    lut = [i for i in range(256)]
    leds = compute_perimeter_leds(grid, crop, cfg, lut)
    assert len(leds) == 12
    # TL clockwise: first 4 LEDs are Top (must see Cyan, NOT black bar!)
    assert leds[0] == (0, 220, 255), f"Top LED hit black bar instead of Cyan: {leds[0]}"
    assert leds[6] == (255, 130, 0), f"Bottom LED failed: {leds[6]}"

    pkt_at = encode_at_udp_packet(leds)
    assert pkt_at[:4] == b"ATL\x01" and len(pkt_at) == 6 + 36
    pkt_ada = encode_adalight_packet(leds)
    assert pkt_ada[:3] == b"Ada" and pkt_ada[5] == (pkt_ada[3] ^ pkt_ada[4] ^ 0x55) and len(pkt_ada) == 6 + 36
    print("SELFTEST PASS: Letterbox=12px, FadeHold=OK, TopCyan=", leds[0], "BotOrange=", leds[6], "Packets=OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(run_selftest())
    app = AmbilightGui()
    app.root.mainloop()
