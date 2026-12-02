#!/usr/bin/env python3
"""
AhteshamTech Smart Ambilight Studio v2.1 — Production Windows Companion
- Fast Cached GDI StretchBlt / MSS Screen Capture + NumPy acceleration
- Smooth live PhotoImage screen preview + glowing perimeter LED halo
- Windows Desktop System Audio Loopback (WASAPI ctypes) + Mic Music Beat Sync
- Automatic Letterbox (21:9) & Pillarbox (4:3) Black-Bar Detection with fade hold
- Wi-Fi UDP (AT-Ambi 19446 / WLED DRGB 21324) & USB Adalight Serial (921600)
"""

from __future__ import annotations

import colorsys
import ctypes
import ctypes.wintypes as wintypes
import json
import math
import os
import socket
import struct
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser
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
from tkinter import colorchooser, messagebox, ttk


CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".ahtesham_ambilight_pc.json")
SAMPLE_W = 160
SAMPLE_H = 90
AT_UDP_PORT = 19446
WLED_UDP_PORT = 21324
DISC_UDP_PORT = 21325

PROFILES = {
    "Cinema 21:9": {"bar_mode": "auto", "target_fps": 45, "smoothing": 52, "vibrance": 1.35, "edge_depth_pct": 15, "bias_floor": 6, "gamma": 1.80},
    "Gaming 60FPS": {"bar_mode": "letterbox", "target_fps": 60, "smoothing": 16, "vibrance": 1.65, "edge_depth_pct": 12, "bias_floor": 4, "gamma": 1.60},
    "Desktop Focus": {"bar_mode": "off", "target_fps": 45, "smoothing": 45, "vibrance": 1.30, "edge_depth_pct": 16, "bias_floor": 8, "gamma": 1.65},
    "Night Bias": {"bar_mode": "auto", "target_fps": 30, "smoothing": 72, "vibrance": 1.00, "edge_depth_pct": 20, "bias_floor": 14, "gamma": 2.00},
}


@dataclass
class AppConfig:
    source_mode: str = "screen"      # "screen" | "music"
    conn_mode: str = "wifi_at"       # "wifi_at" | "wifi_wled" | "usb"
    esp_ip: str = "ambilight.local"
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
    brightness: int = 100
    vibrance: float = 1.45
    gamma: float = 1.65
    smoothing: int = 40
    bias_floor: int = 6
    wb_r: int = 100
    wb_g: int = 98
    wb_b: int = 94
    bar_mode: str = "auto"           # auto, letterbox, off, cinema219, manual
    bar_threshold: int = 14
    manual_tb_pct: int = 0
    manual_lr_pct: int = 0
    audio_source: str = "desktop"    # "desktop" (WASAPI Loopback) | "mic"
    music_style: str = "Spectrum Flow"
    music_gain: float = 1.8
    dark_standby: bool = False
    stop_action: str = "idle"


# ---------------- WIN32 DPI, MONITORS & CACHED FAST GDI CAPTURE ----------------
class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG), ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        u32 = ctypes.windll.user32
        if hasattr(u32, "SetProcessDpiAwarenessContext"):
            u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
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
    u32.GetDC.argtypes = [wintypes.HWND]; u32.GetDC.restype = wintypes.HDC
    u32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]; u32.ReleaseDC.restype = ctypes.c_int
    g32.CreateCompatibleDC.argtypes = [wintypes.HDC]; g32.CreateCompatibleDC.restype = wintypes.HDC
    g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]; g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]; g32.SelectObject.restype = wintypes.HGDIOBJ
    g32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]; g32.SetStretchBltMode.restype = ctypes.c_int
    g32.StretchBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    g32.StretchBlt.restype = wintypes.BOOL
    g32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    g32.GetDIBits.restype = ctypes.c_int
    g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]; g32.DeleteObject.restype = wintypes.BOOL
    g32.DeleteDC.argtypes = [wintypes.HDC]; g32.DeleteDC.restype = wintypes.BOOL
    return u32, g32


def list_monitors() -> List[Tuple[int, int, int, int, str]]:
    _enable_dpi_awareness()
    if _mss_mod is not None:
        try:
            with _mss_mod.mss() as sct:
                mons = [(m["left"], m["top"], m["width"], m["height"], f"Monitor {i} ({m['width']}x{m['height']})") for i, m in enumerate(sct.monitors[1:], start=1)]
                if mons:
                    return mons
        except Exception:
            pass
    if sys.platform == "win32":
        try:
            u32 = ctypes.windll.user32
            found: List[Tuple[int, int, int, int, str]] = []
            cb_type = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(_RECT), wintypes.LPARAM)

            def _cb(hmon, hdc, lprect, lparam):
                r = lprect.contents
                w, h = max(1, r.right - r.left), max(1, r.bottom - r.top)
                found.append((r.left, r.top, w, h, f"Display {len(found) + 1} ({w}x{h} @ {r.left},{r.top})"))
                return 1

            u32.EnumDisplayMonitors(0, 0, cb_type(_cb), 0)
            if found:
                return found
            sw, sh = u32.GetSystemMetrics(0) or 1920, u32.GetSystemMetrics(1) or 1080
            return [(0, 0, sw, sh, f"Primary ({sw}x{sh})")]
        except Exception:
            pass
    return [(0, 0, 1920, 1080, "Primary Display")]


class FastScreenGrabber:
    """Returns tightly packed RGB frame buffer (np.ndarray [H,W,3] uint8 if numpy else nested list)."""

    def __init__(self) -> None:
        self.backend_name = "None"
        self._sct = None
        self._gdi = _init_win32_gdi() if sys.platform == "win32" else None
        self._hdc_screen = None
        self._hdc_mem = None
        self._bmp = None
        self._old_obj = None
        self._stride = ((SAMPLE_W * 3 + 3) & ~3)
        self._buf = ctypes.create_string_buffer(self._stride * SAMPLE_H)
        self._bmi = _BITMAPINFO()
        self._bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        self._bmi.bmiHeader.biWidth = SAMPLE_W
        self._bmi.bmiHeader.biHeight = -SAMPLE_H
        self._bmi.bmiHeader.biPlanes = 1
        self._bmi.bmiHeader.biBitCount = 24

        if _mss_mod is not None:
            try:
                self._sct = _mss_mod.mss()
                self.backend_name = "MSS Fast Capture"
            except Exception:
                self._sct = None
        if self._sct is None and sys.platform == "win32":
            self.backend_name = "GDI StretchBlt" + (" + NumPy" if np is not None else "")
        elif self._sct is None and ImageGrab is not None:
            self.backend_name = "Pillow ImageGrab"

    def _ensure_gdi(self) -> None:
        u32, g32 = self._gdi
        if not self._hdc_screen:
            self._hdc_screen = u32.GetDC(None)
            if not self._hdc_screen:
                raise OSError(f"GetDC(0) failed (err {ctypes.get_last_error()})")
            self._hdc_mem = g32.CreateCompatibleDC(self._hdc_screen)
            self._bmp = g32.CreateCompatibleBitmap(self._hdc_screen, SAMPLE_W, SAMPLE_H)
            self._old_obj = g32.SelectObject(self._hdc_mem, self._bmp)
            g32.SetStretchBltMode(self._hdc_mem, 3)  # COLORONCOLOR

    def grab_rgb(self, mon: Tuple[int, int, int, int]):
        left, top, w, h = mon
        if self._sct is not None:
            raw = self._sct.grab({"left": left, "top": top, "width": w, "height": h})
            if np is not None:
                arr = np.frombuffer(raw.bgra, dtype=np.uint8).reshape((raw.height, raw.width, 4))
                ys = np.linspace(0, raw.height - 1, SAMPLE_H, dtype=np.int32)
                xs = np.linspace(0, raw.width - 1, SAMPLE_W, dtype=np.int32)
                return np.ascontiguousarray(arr[np.ix_(ys, xs)][:, :, 2::-1])
            bgra = raw.bgra
            return [[(bgra[((sy * raw.height) // SAMPLE_H * raw.width + (sx * raw.width) // SAMPLE_W) * 4 + 2],
                      bgra[((sy * raw.height) // SAMPLE_H * raw.width + (sx * raw.width) // SAMPLE_W) * 4 + 1],
                      bgra[((sy * raw.height) // SAMPLE_H * raw.width + (sx * raw.width) // SAMPLE_W) * 4])
                     for sx in range(SAMPLE_W)] for sy in range(SAMPLE_H)]

        if sys.platform == "win32":
            try:
                self._ensure_gdi()
                _, g32 = self._gdi
                ok = g32.StretchBlt(self._hdc_mem, 0, 0, SAMPLE_W, SAMPLE_H, self._hdc_screen, left, top, w, h, 0x00CC0020)
                if not ok:
                    self._reset_gdi()
                    raise OSError(f"StretchBlt failed (Win32 err {ctypes.get_last_error()})")
                g32.GetDIBits(self._hdc_mem, self._bmp, 0, SAMPLE_H, self._buf, ctypes.byref(self._bmi), 0)
                if np is not None:
                    raw = np.frombuffer(self._buf, dtype=np.uint8).reshape((SAMPLE_H, self._stride))
                    return np.ascontiguousarray(raw[:, : SAMPLE_W * 3].reshape((SAMPLE_H, SAMPLE_W, 3))[:, :, ::-1])
                raw_b = self._buf.raw
                return [[(raw_b[y * self._stride + x * 3 + 2], raw_b[y * self._stride + x * 3 + 1], raw_b[y * self._stride + x * 3])
                         for x in range(SAMPLE_W)] for y in range(SAMPLE_H)]
            except OSError as gdi_err:
                if ImageGrab is not None:
                    try:
                        im = ImageGrab.grab(bbox=(left, top, left + w, top + h), all_screens=True).resize((SAMPLE_W, SAMPLE_H))
                        if np is not None:
                            return np.asarray(im, dtype=np.uint8)
                        px = list(im.getdata())
                        return [px[r * SAMPLE_W : (r + 1) * SAMPLE_W] for r in range(SAMPLE_H)]
                    except Exception:
                        pass
                raise RuntimeError(f"{gdi_err}. Run Run_Ambilight_PC.bat directly from Explorer.") from gdi_err

        raise RuntimeError("No screen capture backend available.")

    def _reset_gdi(self) -> None:
        if self._gdi is None:
            return
        u32, g32 = self._gdi
        try:
            if self._hdc_mem and self._old_obj: g32.SelectObject(self._hdc_mem, self._old_obj)
            if self._bmp: g32.DeleteObject(self._bmp)
            if self._hdc_mem: g32.DeleteDC(self._hdc_mem)
            if self._hdc_screen: u32.ReleaseDC(None, self._hdc_screen)
        except Exception:
            pass
        self._hdc_screen = self._hdc_mem = self._bmp = self._old_obj = None

    def close(self) -> None:
        self._reset_gdi()
        if self._sct is not None:
            try: self._sct.close()
            except Exception: pass


# ---------------- DESKTOP WASAPI LOOPBACK + WINMM MIC AUDIO ----------------
class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def from_str(cls, s: str) -> "_GUID":
        u = uuid.UUID(s)
        return cls(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))


def _com_call(ptr_val: int, idx: int, restype, argtypes, *args):
    vtbl = ctypes.cast(ptr_val, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn_addr = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[idx]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn_addr)(ptr_val, *args)


class WasapiLoopbackSampler:
    """Captures live Windows Desktop / Speakers / Headphone system audio via WASAPI Loopback."""

    def __init__(self) -> None:
        self.active = False
        self._ole32 = None
        self._p_enum = ctypes.c_void_p()
        self._p_dev = ctypes.c_void_p()
        self._p_client = ctypes.c_void_p()
        self._p_cap = ctypes.c_void_p()
        self._p_wfx = ctypes.c_void_p()
        self._ch = 2
        self._bits = 32
        self._is_float = True
        self.energy = 0.0
        self.bass = 0.0
        self._prev_low = 0.0

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            self._ole32 = ctypes.OleDLL("ole32")
            try:
                self._ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
            except OSError:
                pass
            clsid_enum = _GUID.from_str("BCDE0395-E52F-467C-8E3D-C4579291692E")
            iid_enum = _GUID.from_str("A95664D2-9614-4F35-A746-DE8DB63617E6")
            iid_client = _GUID.from_str("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2")
            iid_cap = _GUID.from_str("C8ADBD64-E71E-48a0-A4DE-185C395CD317")

            self._ole32.CoCreateInstance(ctypes.byref(clsid_enum), None, 1, ctypes.byref(iid_enum), ctypes.byref(self._p_enum))
            _com_call(self._p_enum.value, 4, ctypes.HRESULT, [wintypes.INT, wintypes.INT, ctypes.POINTER(ctypes.c_void_p)], 0, 0, ctypes.byref(self._p_dev))
            _com_call(self._p_dev.value, 3, ctypes.HRESULT, [ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                      ctypes.byref(iid_client), 1, None, ctypes.byref(self._p_client))
            _com_call(self._p_client.value, 8, ctypes.HRESULT, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(self._p_wfx))

            fmt_head = ctypes.string_at(self._p_wfx.value, 22)
            tag, self._ch, _sr, _, _, self._bits, cb = struct.unpack("<HHIIHHH", fmt_head[:18])
            self._is_float = (tag == 3)
            if tag == 0xFFFE and cb >= 22:
                sub = ctypes.string_at(self._p_wfx.value + 24, 16)
                self._is_float = (sub == uuid.UUID("00000003-0000-0010-8000-00aa00389b71").bytes_le)

            # Initialize(SHARE=0, LOOPBACK=0x00020000, buffer=1s)
            _com_call(self._p_client.value, 3, ctypes.HRESULT, [wintypes.INT, wintypes.DWORD, ctypes.c_int64, ctypes.c_int64, ctypes.c_void_p, ctypes.c_void_p],
                      0, 0x00020000, 10000000, 0, self._p_wfx.value, None)
            _com_call(self._p_client.value, 14, ctypes.HRESULT, [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
                      ctypes.byref(iid_cap), ctypes.byref(self._p_cap))
            _com_call(self._p_client.value, 10, ctypes.HRESULT, [])
            self.active = True
            return True
        except Exception:
            self.stop()
            return False

    def poll(self, gain: float) -> Tuple[float, float]:
        if not self.active or not self._p_cap.value:
            return (0.0, 0.0)
        try:
            got_audio = False
            sq_acc = lp_acc = 0.0
            cnt_acc = 0
            pkt_frames = wintypes.UINT()
            while True:
                _com_call(self._p_cap.value, 5, ctypes.HRESULT, [ctypes.POINTER(wintypes.UINT)], ctypes.byref(pkt_frames))
                if pkt_frames.value == 0:
                    break
                p_data = ctypes.c_void_p()
                n_frames = wintypes.UINT()
                flags = wintypes.DWORD()
                _com_call(self._p_cap.value, 3, ctypes.HRESULT,
                          [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, ctypes.c_void_p],
                          ctypes.byref(p_data), ctypes.byref(n_frames), ctypes.byref(flags), None, None)
                frames = n_frames.value
                if frames > 0 and p_data.value and not (flags.value & 0x2):
                    byte_len = frames * self._ch * (self._bits // 8)
                    raw = ctypes.string_at(p_data.value, byte_len)
                    if np is not None:
                        if self._is_float and self._bits == 32:
                            arr = np.frombuffer(raw, dtype=np.float32).reshape(-1, self._ch).mean(axis=1)
                        elif self._bits == 16:
                            arr = np.frombuffer(raw, dtype=np.int16).reshape(-1, self._ch).mean(axis=1).astype(np.float32) / 32768.0
                        else:
                            arr = np.frombuffer(raw, dtype=np.int32).reshape(-1, self._ch).mean(axis=1).astype(np.float32) / 2147483648.0
                        if len(arr):
                            sq_acc += float(np.sum(arr * arr))
                            # Fast stride downsample for low-frequency bass estimate
                            lp = float(np.mean(np.abs(arr[::max(1, len(arr) // 16)])))
                            lp_acc += lp * lp * len(arr)
                            cnt_acc += len(arr)
                            got_audio = True
                    else:
                        step = max(1, frames // 32)
                        bpp = self._ch * (self._bits // 8)
                        for f in range(0, frames, step):
                            off = f * bpp
                            v = struct.unpack_from("<f" if self._is_float else "<h", raw, off)[0]
                            if not self._is_float: v /= 32768.0
                            self._prev_low = self._prev_low * 0.85 + v * 0.15
                            sq_acc += v * v; lp_acc += self._prev_low * self._prev_low; cnt_acc += 1
                        got_audio = True
                _com_call(self._p_cap.value, 4, ctypes.HRESULT, [wintypes.UINT], frames)

            if got_audio and cnt_acc > 0:
                rms = math.sqrt(sq_acc / cnt_acc) * gain * 3.8
                bass = math.sqrt(lp_acc / cnt_acc) * gain * 4.8
                self.energy = min(1.0, max(self.energy * 0.60, rms))
                self.bass = min(1.0, max(self.bass * 0.55, bass))
            else:
                self.energy *= 0.86
                self.bass *= 0.84
        except Exception:
            self.energy *= 0.85
            self.bass *= 0.85
        return (self.energy, self.bass)

    def stop(self) -> None:
        self.active = False
        try:
            if self._p_client.value: _com_call(self._p_client.value, 11, ctypes.HRESULT, [])
        except Exception:
            pass
        if self._ole32 and self._p_wfx.value:
            try: self._ole32.CoTaskMemFree(self._p_wfx)
            except Exception: pass
        for ptr in (self._p_cap, self._p_client, self._p_dev, self._p_enum):
            if ptr.value:
                try: _com_call(ptr.value, 2, wintypes.ULONG, [])
                except Exception: pass
                ptr.value = None
        self._p_wfx.value = None


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD), ("nSamplesPerSec", wintypes.DWORD),
                ("nAvgBytesPerSec", wintypes.DWORD), ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD), ("cbSize", wintypes.WORD)]


class _WAVEHDR(ctypes.Structure):
    _fields_ = [("lpData", ctypes.c_void_p), ("dwBufferLength", wintypes.DWORD), ("dwBytesRecorded", wintypes.DWORD),
                ("dwUser", ctypes.c_void_p), ("dwFlags", wintypes.DWORD), ("dwLoops", wintypes.DWORD), ("lpNext", ctypes.c_void_p), ("reserved", ctypes.c_void_p)]


class WinMicSampler:
    """Microphone fallback audio sampler using Windows winmm.dll."""

    def __init__(self) -> None:
        self.active = False
        self._hwi = ctypes.c_void_p(0)
        self._winmm = ctypes.windll.winmm if sys.platform == "win32" else None
        self._bufs, self._hdrs, self._idx = [], [], 0
        self.energy = self.bass = self._prev_low = 0.0

    def start(self) -> bool:
        if self._winmm is None or self._winmm.waveInGetNumDevs() <= 0:
            return False
        try:
            wfx = _WAVEFORMATEX(1, 1, 22050, 44100, 2, 16, 0)
            hwi = ctypes.c_void_p(0)
            if self._winmm.waveInOpen(ctypes.byref(hwi), 0xFFFFFFFF, ctypes.byref(wfx), 0, 0, 0) != 0:
                return False
            self._hwi = hwi
            self._bufs = [ctypes.create_string_buffer(1024) for _ in range(3)]
            self._hdrs = []
            for b in self._bufs:
                hdr = _WAVEHDR(ctypes.addressof(b), 1024, 0, 0, 0, 0, 0, 0)
                self._winmm.waveInPrepareHeader(self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
                self._winmm.waveInAddBuffer(self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
                self._hdrs.append(hdr)
            self._winmm.waveInStart(self._hwi)
            self.active = True
            return True
        except Exception:
            self.stop()
            return False

    def poll(self, gain: float) -> Tuple[float, float]:
        if not self.active or not self._hdrs:
            return (0.0, 0.0)
        hdr = self._hdrs[self._idx]
        if hdr.dwFlags & 0x01:
            n = min(len(self._bufs[self._idx].raw), hdr.dwBytesRecorded)
            if n >= 4:
                samples = struct.unpack(f"<{n // 2}h", self._bufs[self._idx].raw[: (n & ~1)])
                sq = lp_sq = 0.0; lp = self._prev_low
                for s in samples:
                    v = s / 32768.0; sq += v * v; lp = lp * 0.88 + v * 0.12; lp_sq += lp * lp
                self._prev_low = lp; cnt = max(1, len(samples))
                self.energy = min(1.0, max(self.energy * 0.65, math.sqrt(sq / cnt) * gain * 3.2))
                self.bass = min(1.0, max(self.bass * 0.60, math.sqrt(lp_sq / cnt) * gain * 5.0))
            self._winmm.waveInAddBuffer(self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
            self._idx = (self._idx + 1) % len(self._hdrs)
        else:
            self.energy *= 0.88; self.bass *= 0.86
        return (self.energy, self.bass)

    def stop(self) -> None:
        self.active = False
        if self._winmm is not None and self._hwi.value:
            try:
                self._winmm.waveInStop(self._hwi); self._winmm.waveInReset(self._hwi)
                for hdr in self._hdrs: self._winmm.waveInUnprepareHeader(self._hwi, ctypes.byref(hdr), ctypes.sizeof(hdr))
                self._winmm.waveInClose(self._hwi)
            except Exception: pass
            self._hwi = ctypes.c_void_p(0)
        self._hdrs.clear(); self._bufs.clear()


# ---------------- FAST NUMPY BLACK-BAR & EDGE ENGINE ----------------
class BlackBarDetector:
    def __init__(self) -> None:
        self.top = self.bottom = self.left = self.right = 0
        self._cand_top = self._cand_bot = self._cand_left = self._cand_right = 0
        self._streak = 0

    def update(self, frame, mode: str, thresh: int, man_tb_pct: int, man_lr_pct: int) -> Tuple[int, int, int, int]:
        h = frame.shape[0] if np is not None and hasattr(frame, "shape") else len(frame)
        w = frame.shape[1] if np is not None and hasattr(frame, "shape") else (len(frame[0]) if h else 0)
        if h < 12 or w < 12 or mode == "off":
            self.top = self.bottom = self.left = self.right = 0
            return (0, 0, 0, 0)
        if mode == "cinema219":
            tb = max(0, int(round(h * 0.125)))
            self.top, self.bottom, self.left, self.right = tb, tb, 0, 0
            return (tb, tb, 0, 0)
        if mode == "manual":
            tb = min(h // 3, int(round(h * man_tb_pct / 100.0)))
            lr = min(w // 3, int(round(w * man_lr_pct / 100.0)))
            self.top, self.bottom, self.left, self.right = tb, tb, lr, lr
            return (tb, tb, lr, lr)

        x0, x1 = max(1, int(w * 0.10)), min(w - 1, int(w * 0.90))
        y0, y1 = max(1, int(h * 0.10)), min(h - 1, int(h * 0.90))
        max_tb, max_lr = int(h * 0.29), int(w * 0.29)

        if np is not None and isinstance(frame, np.ndarray):
            luma = (frame[:, :, 0].astype(np.uint16) * 77 + frame[:, :, 1].astype(np.uint16) * 150 + frame[:, :, 2].astype(np.uint16) * 29) >> 8
            row_p = np.percentile(luma[:, x0:x1], 92, axis=1)
            dt = 0
            while dt < max_tb and row_p[dt] <= thresh: dt += 1
            db = 0
            while db < max_tb and row_p[h - 1 - db] <= thresh: db += 1
            dl = dr = 0
            if mode != "letterbox":
                col_p = np.percentile(luma[y0:y1, :], 92, axis=0)
                while dl < max_lr and col_p[dl] <= thresh: dl += 1
                while dr < max_lr and col_p[w - 1 - dr] <= thresh: dr += 1
        else:
            def _p92(vals):
                vals.sort(); return vals[min(len(vals) - 1, int(len(vals) * 0.92))] if vals else 0
            dt = 0
            while dt < max_tb and _p92([(r * 77 + g * 150 + b * 29) >> 8 for (r, g, b) in frame[dt][x0:x1]]) <= thresh: dt += 1
            db = 0
            while db < max_tb and _p92([(r * 77 + g * 150 + b * 29) >> 8 for (r, g, b) in frame[h - 1 - db][x0:x1]]) <= thresh: db += 1
            dl = dr = 0
            if mode != "letterbox":
                while dl < max_lr and _p92([(frame[y][dl][0] * 77 + frame[y][dl][1] * 150 + frame[y][dl][2] * 29) >> 8 for y in range(y0, y1)]) <= thresh: dl += 1
                while dr < max_lr and _p92([(frame[y][w - 1 - dr][0] * 77 + frame[y][w - 1 - dr][1] * 150 + frame[y][w - 1 - dr][2] * 29) >> 8 for y in range(y0, y1)]) <= thresh: dr += 1

        if (h - dt - db) < int(h * 0.42) or (w - dl - dr) < int(w * 0.42):
            return (self.top, self.bottom, self.left, self.right)
        if dt < self.top: self.top = dt
        if db < self.bottom: self.bottom = db
        if dl < self.left: self.left = dl
        if dr < self.right: self.right = dr

        if (abs(dt - self._cand_top) <= 2 and abs(db - self._cand_bot) <= 2
                and abs(dl - self._cand_left) <= 2 and abs(dr - self._cand_right) <= 2):
            self._streak += 1
        else:
            self._cand_top, self._cand_bot, self._cand_left, self._cand_right = dt, db, dl, dr
            self._streak = 1
        if self._streak >= 12:
            self.top, self.bottom, self.left, self.right = dt, db, dl, dr
        return (self.top, self.bottom, self.left, self.right)


def _enhance_rgb(r: int, g: int, b: int, cfg: AppConfig, gamma_lut: List[int]) -> Tuple[int, int, int]:
    if cfg.vibrance != 1.0:
        avg = (r + g + b) / 3.0
        r = max(0, min(255, int(round(avg + (r - avg) * cfg.vibrance))))
        g = max(0, min(255, int(round(avg + (g - avg) * cfg.vibrance))))
        b = max(0, min(255, int(round(avg + (b - avg) * cfg.vibrance))))
    r, g, b = gamma_lut[r], gamma_lut[g], gamma_lut[b]
    if cfg.bias_floor > 0:
        r = max(r, cfg.bias_floor)
        g = max(g, int(cfg.bias_floor * 0.72))
        b = max(b, int(cfg.bias_floor * 0.40))
    return (
        min(255, (r * cfg.wb_r * cfg.brightness) // 10000),
        min(255, (g * cfg.wb_g * cfg.brightness) // 10000),
        min(255, (b * cfg.wb_b * cfg.brightness) // 10000),
    )


def compute_perimeter_leds(frame, crop: Tuple[int, int, int, int], cfg: AppConfig, gamma_lut: List[int]) -> List[Tuple[int, int, int]]:
    is_np = np is not None and isinstance(frame, np.ndarray)
    h = frame.shape[0] if is_np else len(frame)
    w = frame.shape[1] if is_np else len(frame[0])
    ct, cb, cl, cr = crop
    ay0, ay1 = ct, max(ct + 4, h - cb)
    ax0, ax1 = cl, max(cl + 4, w - cr)
    ah, aw = ay1 - ay0, ax1 - ax0
    dy, dx = max(2, int(round(ah * cfg.edge_depth_pct / 100.0))), max(2, int(round(aw * cfg.edge_depth_pct / 100.0)))

    def reg(y0: int, y1: int, x0: int, x1: int) -> Tuple[int, int, int]:
        y0, y1 = max(0, min(h - 1, y0)), max(y0 + 1, min(h, y1))
        x0, x1 = max(0, min(w - 1, x0)), max(x0 + 1, min(w, x1))
        if is_np:
            m = frame[y0:y1, x0:x1].mean(axis=(0, 1))
            return (int(m[0]), int(m[1]), int(m[2]))
        sr = sg = sb = cnt = 0
        for y in range(y0, y1):
            row = frame[y]
            for x in range(x0, x1):
                r, g, b = row[x]; sr += r; sg += g; sb += b; cnt += 1
        return (sr // cnt, sg // cnt, sb // cnt) if cnt else (0, 0, 0)

    edges_data = {
        "top": [reg(ay0, ay0 + dy, ax0 + (i * aw) // max(1, cfg.top_count), ax0 + ((i + 1) * aw) // max(1, cfg.top_count)) for i in range(max(0, cfg.top_count))],
        "right": [reg(ay0 + (i * ah) // max(1, cfg.right_count), ay0 + ((i + 1) * ah) // max(1, cfg.right_count), ax1 - dx, ax1) for i in range(max(0, cfg.right_count))],
        "bottom": [reg(ay1 - dy, ay1, ax1 - ((i + 1) * aw) // max(1, cfg.bottom_count), ax1 - (i * aw) // max(1, cfg.bottom_count)) for i in range(max(0, cfg.bottom_count))],
        "left": [reg(ay1 - ((i + 1) * ah) // max(1, cfg.left_count), ay1 - (i * ah) // max(1, cfg.left_count), ax0, ax0 + dx) for i in range(max(0, cfg.left_count))],
    }
    cw_orders = [("left", "top", "right", "bottom"), ("top", "right", "bottom", "left"), ("right", "bottom", "left", "top"), ("bottom", "left", "top", "right")]
    seq: List[Tuple[int, int, int]] = []
    for en in cw_orders[cfg.start_corner % 4]:
        seq.extend(edges_data[en])
    if cfg.direction == 1:
        seq.reverse()
    return [_enhance_rgb(r, g, b, cfg, gamma_lut) for (r, g, b) in seq]


def compute_music_leds(total: int, energy: float, bass: float, phase: float, cfg: AppConfig) -> List[Tuple[int, int, int]]:
    out: List[Tuple[int, int, int]] = []
    style = cfg.music_style
    half = max(1, total // 2)
    lit_span = int(half * min(1.0, 0.10 + energy * 0.95))
    for i in range(total):
        dist = abs((i % half) - (half // 2)) if style == "Bass Shockwave" else (i % half)
        in_bar = dist <= lit_span
        if style == "Spectrum Flow":
            hue = (phase * 0.12 + i / max(1, total)) % 1.0
            val = min(1.0, 0.08 + (0.92 * energy if in_bar else 0.08 * bass))
            r, g, b = colorsys.hsv_to_rgb(hue, 0.94, val)
        elif style == "Bass Shockwave":
            hue = (0.04 + 0.58 * (1.0 - bass)) % 1.0
            val = min(1.0, (0.95 * bass + 0.20) if in_bar else 0.04)
            r, g, b = colorsys.hsv_to_rgb(hue, 0.96, val)
        elif style == "Cyber Strobe":
            hue = 0.52 if ((int(phase * 4) + (i // 6)) % 2 == 0) else 0.83
            val = min(1.0, 0.08 + energy * 0.92)
            r, g, b = colorsys.hsv_to_rgb(hue, 0.94, val)
        else:
            hue = 0.06 + 0.03 * math.sin(phase * 3.0 + i * 0.3)
            val = min(1.0, 0.12 + bass * 0.88)
            r, g, b = colorsys.hsv_to_rgb(hue, 0.90, val)
        out.append((
            min(255, int(r * 255 * cfg.brightness / 100)),
            min(255, int(g * 255 * cfg.brightness / 100)),
            min(255, int(b * 255 * cfg.brightness / 100)),
        ))
    return out


# ---------------- NETWORK & PROTOCOL ----------------
def discover_esp32(timeout: float = 1.3) -> Optional[dict]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(timeout)
    try:
        for dst in ("255.255.255.255", "192.168.4.1"):
            try: sock.sendto(b"AT_AMBI_WHO", (dst, DISC_UDP_PORT))
            except Exception: pass
        data, addr = sock.recvfrom(2048)
        info = json.loads(data.decode("utf-8", errors="replace"))
        info.setdefault("ip", addr[0])
        return info
    except Exception:
        return None
    finally:
        sock.close()


def esp_http_json(host_or_ip: str, path: str, payload: Optional[dict] = None, timeout: float = 1.4) -> Optional[dict]:
    try:
        url = f"http://{host_or_ip.strip() or '192.168.4.1'}{path}"
        if payload is not None:
            req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        else:
            req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


def encode_at_udp_packet(leds: List[Tuple[int, int, int]]) -> bytes:
    n = len(leds)
    out = bytearray(6 + n * 3)
    out[0:6] = bytes([ord("A"), ord("T"), ord("L"), 0x01, (n >> 8) & 0xFF, n & 0xFF])
    for i, (r, g, b) in enumerate(leds):
        out[6 + i * 3] = r; out[7 + i * 3] = g; out[8 + i * 3] = b
    return bytes(out)


def encode_wled_drgb_packet(leds: List[Tuple[int, int, int]], timeout_sec: int = 2) -> bytes:
    out = bytearray(2 + len(leds) * 3)
    out[0] = 2; out[1] = max(1, min(255, timeout_sec))
    for i, (r, g, b) in enumerate(leds):
        out[2 + i * 3] = r; out[3 + i * 3] = g; out[4 + i * 3] = b
    return bytes(out)


def encode_adalight_packet(leds: List[Tuple[int, int, int]]) -> bytes:
    n = max(1, len(leds)); cnt = n - 1
    hi, lo = (cnt >> 8) & 0xFF, cnt & 0xFF
    out = bytearray(6 + n * 3)
    out[0:6] = bytes([ord("A"), ord("d"), ord("a"), hi, lo, hi ^ lo ^ 0x55])
    for i, (r, g, b) in enumerate(leds):
        out[6 + i * 3] = r; out[7 + i * 3] = g; out[8 + i * 3] = b
    return bytes(out)


# ---------------- STREAM ENGINE ----------------
class AmbilightEngine:
    def __init__(self, on_preview: Callable, on_error: Callable[[str], None]) -> None:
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
            self._thread.join(timeout=1.6)

    def _run_loop(self) -> None:
        grabber = FastScreenGrabber()
        desktop_audio = WasapiLoopbackSampler()
        mic_audio = WinMicSampler()
        sock = ser = None
        resolved_ip = "192.168.4.1"
        last_ui = bytes_sent = dark_since = 0.0
        fps_count = cur_fps = kbps = 0
        fps_win = time.perf_counter()
        audio_phase = 0.0
        active_audio_mode = None

        try:
            with self._lock:
                c = AppConfig(**asdict(self.cfg))

            if c.conn_mode != "usb":
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                resolved_ip = socket.gethostbyname(c.esp_ip.strip() or "ambilight.local")
                # Ensure ESP32 switches out of Solid/Off into Auto Sync Mode cleanly!
                threading.Thread(target=lambda: esp_http_json(resolved_ip, "/api/config", {"mode": 0}, timeout=0.6), daemon=True).start()
            else:
                if serial is None:
                    raise RuntimeError("pyserial not installed. Run: pip install pyserial")
                if not c.com_port:
                    raise RuntimeError("No USB COM port selected.")
                ser = serial.Serial(c.com_port, 115200, timeout=0.2, write_timeout=0.3)
                time.sleep(0.06)
                ser.write(b"AT+AUTO\n")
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

                total = max(1, c.top_count + c.bottom_count + c.left_count + c.right_count)
                frame = None
                crop = (0, 0, 0, 0)
                energy = bass = 0.0
                standby_yield = False

                if c.source_mode == "music":
                    if c.audio_source != active_audio_mode:
                        desktop_audio.stop(); mic_audio.stop()
                        active_audio_mode = c.audio_source
                    if c.audio_source == "desktop":
                        if not desktop_audio.active and not desktop_audio.start():
                            raise RuntimeError("No active Windows Desktop playback device found.")
                        energy, bass = desktop_audio.poll(c.music_gain)
                        backend = "Desktop Audio Loopback"
                    else:
                        if not mic_audio.active and not mic_audio.start():
                            raise RuntimeError("No active Microphone input device found.")
                        energy, bass = mic_audio.poll(c.music_gain)
                        backend = "Mic Audio Beat"
                    audio_phase += 0.085 + bass * 0.08
                    leds = compute_music_leds(total, energy, bass, audio_phase, c)
                else:
                    if active_audio_mode is not None:
                        desktop_audio.stop(); mic_audio.stop(); active_audio_mode = None
                    mon = mons[c.monitor_idx] if c.monitor_idx < len(mons) else mons[0]
                    frame = grabber.grab_rgb(mon[:4])
                    crop = self._detector.update(frame, c.bar_mode, c.bar_threshold, c.manual_tb_pct, c.manual_lr_pct)
                    leds = compute_perimeter_leds(frame, crop, c, lut)
                    backend = grabber.backend_name
                    if c.dark_standby and c.bias_floor == 0 and all((r + g + b) < 6 for (r, g, b) in leds):
                        if dark_since == 0.0: dark_since = t0
                        elif (t0 - dark_since) >= 4.0: standby_yield = True
                    else:
                        dark_since = 0.0

                if self._prev_leds and len(self._prev_leds) == len(leds) and c.smoothing > 0:
                    alpha = 1.0 - (c.smoothing / 100.0) * 0.90
                    inv = 1.0 - alpha
                    leds = [(int(round(pr * inv + nr * alpha)), int(round(pg * inv + ng * alpha)), int(round(pb * inv + nb * alpha)))
                            for (pr, pg, pb), (nr, ng, nb) in zip(self._prev_leds, leds)]
                self._prev_leds = leds

                if not standby_yield:
                    if c.conn_mode != "usb" and sock is not None:
                        pkt = encode_wled_drgb_packet(leds) if c.conn_mode == "wifi_wled" else encode_at_udp_packet(leds)
                        port = WLED_UDP_PORT if c.conn_mode == "wifi_wled" else AT_UDP_PORT
                        sock.sendto(pkt, (resolved_ip, port))
                        bytes_sent += len(pkt)
                    elif ser is not None:
                        pkt = encode_adalight_packet(leds)
                        ser.write(pkt)
                        bytes_sent += len(pkt)

                fps_count += 1
                now = time.perf_counter()
                frame_ms = (now - t0) * 1000.0
                if now - fps_win >= 1.0:
                    cur_fps = fps_count
                    kbps = max(1, int(bytes_sent / 1024)) if bytes_sent > 0 else 0
                    fps_count = 0
                    bytes_sent = 0
                    fps_win = now

                if now - last_ui >= 0.055:
                    last_ui = now
                    frame_bytes = frame.tobytes() if (np is not None and isinstance(frame, np.ndarray)) else None
                    stats = {
                        "fps": cur_fps, "kbps": kbps, "ms": round(frame_ms, 1),
                        "backend": "Standby" if standby_yield else backend,
                        "top_pct": round(crop[0] * 100 / SAMPLE_H), "bot_pct": round(crop[1] * 100 / SAMPLE_H),
                        "left_pct": round(crop[2] * 100 / SAMPLE_W), "right_pct": round(crop[3] * 100 / SAMPLE_W),
                        "energy": energy, "bass": bass,
                        "target": f"{resolved_ip}:{WLED_UDP_PORT if c.conn_mode == 'wifi_wled' else AT_UDP_PORT}" if c.conn_mode != "usb" else c.com_port,
                    }
                    self.on_preview(frame_bytes, frame if frame_bytes is None else None, crop, leds, stats)

                target_dt = 1.0 / max(10, min(75, c.target_fps))
                elapsed = time.perf_counter() - t0
                if elapsed < target_dt:
                    time.sleep(target_dt - elapsed)

            with self._lock:
                c = AppConfig(**asdict(self.cfg))
            if sock is not None and c.conn_mode == "wifi_at":
                cmd = 1 if c.stop_action == "off" else 0
                sock.sendto(bytes([ord("A"), ord("T"), ord("X"), cmd]), (resolved_ip, AT_UDP_PORT))
            elif ser is not None:
                try: ser.write(b"AT+ATX\nAT+BAUD 115200\n"); ser.flush()
                except Exception: pass
        except Exception as exc:
            self.running = False
            self.on_error(str(exc))
        finally:
            desktop_audio.stop(); mic_audio.stop(); grabber.close()
            if sock is not None: sock.close()
            if ser is not None:
                try: ser.close()
                except Exception: pass


# ---------------- PRODUCTION DARK UI ----------------
BG = "#070b12"
CARD = "#0f1726"
ELEV = "#162033"
LINE = "#24324d"
INK = "#eef4ff"
MUTE = "#8ea0bd"
ACC = "#2563eb"
CYAN = "#22d3ee"
OK = "#10b981"
RED = "#ef4444"
WARN = "#f59e0b"


class AmbilightGui:
    def __init__(self) -> None:
        _enable_dpi_awareness()
        self.root = tk.Tk()
        self.root.title("AhteshamTech Ambilight Studio v2.1 (PC)")
        self.root.geometry("1120x750")
        self.root.minsize(940, 640)
        self.root.configure(bg=BG)
        self.cfg = self._load_cfg()
        self.engine = AmbilightEngine(self._schedule_preview, self._schedule_error)
        self._monitors = list_monitors()
        self._pages, self._nav_btns = {}, {}
        self._photo_ref = None
        self._build_ui()
        self._apply_cfg_to_vars()
        self._show_page("sync")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def _load_cfg(self) -> AppConfig:
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if "transport" in data and "conn_mode" not in data:
                data["conn_mode"] = "usb" if data.get("transport") == "usb" else ("wifi_wled" if data.get("udp_protocol") == "wled" else "wifi_at")
            return AppConfig(**{k: v for k, v in data.items() if k in AppConfig.__dataclass_fields__})
        except Exception:
            return AppConfig()

    def _save_cfg(self) -> None:
        try:
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(asdict(self.cfg), f, indent=2)
        except Exception:
            pass

    def _card(self, parent, **pack_kw) -> tk.Frame:
        f = tk.Frame(parent, bg=CARD, padx=14, pady=12, highlightthickness=1, highlightbackground=LINE)
        f.pack(**pack_kw)
        return f

    def _build_ui(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=ELEV, background=ELEV, foreground=INK, bordercolor=LINE, lightcolor=ELEV, darkcolor=ELEV, arrowcolor=CYAN)
        style.map("TCombobox", fieldbackground=[("readonly", ELEV)], foreground=[("readonly", INK)], selectbackground=[("readonly", ELEV)], selectforeground=[("readonly", INK)])
        self.root.option_add("*TCombobox*Listbox.background", ELEV)
        self.root.option_add("*TCombobox*Listbox.foreground", INK)
        self.root.option_add("*TCombobox*Listbox.selectBackground", ACC)
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

        hdr = tk.Frame(self.root, bg=CARD, padx=16, pady=10, highlightthickness=1, highlightbackground=LINE)
        hdr.pack(fill="x", padx=12, pady=(10, 8))
        left_h = tk.Frame(hdr, bg=CARD); left_h.pack(side="left")
        tk.Label(left_h, text="AHTESHAMTECH AMBILIGHT STUDIO v2.1", bg=CARD, fg=INK, font=("Segoe UI", 12, "bold")).pack(anchor="w")
        tk.Label(left_h, text="60FPS Screen Sync  •  Desktop WASAPI Audio  •  Auto Black-Bar Crop  •  ESP32 Wi-Fi/USB", bg=CARD, fg=MUTE, font=("Consolas", 8)).pack(anchor="w")

        right_h = tk.Frame(hdr, bg=CARD); right_h.pack(side="right")
        self.status_lbl = tk.Label(right_h, text="● IDLE", bg=ELEV, fg=MUTE, font=("Consolas", 9, "bold"), padx=12, pady=5)
        self.status_lbl.pack(side="left", padx=(0, 8))
        tk.Button(right_h, text="Corner Test", command=self._esp_corner_test, bg=ELEV, fg=WARN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9, "bold")).pack(side="left", padx=3)
        tk.Button(right_h, text="Open Web UI", command=self._open_web_ui, bg=ELEV, fg=CYAN, relief="flat", padx=12, pady=5, font=("Segoe UI", 9, "bold")).pack(side="left", padx=3)

        nav = tk.Frame(self.root, bg=BG)
        nav.pack(fill="x", padx=12, pady=(0, 8))
        for key, label in [("sync", "1. Studio & Live Sync"), ("tune", "2. Black Bars & Color Engine"), ("map", "3. Strip Layout & ESP32 Setup")]:
            b = tk.Button(nav, text=label, command=lambda k=key: self._show_page(k), relief="flat", padx=14, pady=7, font=("Segoe UI", 9, "bold"))
            b.pack(side="left", padx=(0, 6))
            self._nav_btns[key] = b

        self.start_btn = tk.Button(nav, text="▶ Start Live Sync", command=self._toggle_sync, bg=OK, fg="#042419", font=("Segoe UI", 10, "bold"), relief="flat", padx=20, pady=7)
        self.start_btn.pack(side="right")

        host = tk.Frame(self.root, bg=BG)
        host.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self._build_sync_page(host); self._build_tune_page(host); self._build_map_page(host)

    def _show_page(self, key: str) -> None:
        for k, frame in self._pages.items():
            if k == key:
                frame.pack(fill="both", expand=True)
                self._nav_btns[k].config(bg=ACC, fg="#ffffff")
            else:
                frame.pack_forget()
                self._nav_btns[k].config(bg=CARD, fg=MUTE)

    def _build_sync_page(self, host: tk.Frame) -> None:
        page = tk.Frame(host, bg=BG)
        self._pages["sync"] = page

        side = self._card(page, side="left", fill="y", padx=(0, 10))
        side.config(width=415); side.pack_propagate(False)

        tk.Label(side, text="QUICK LIGHT TEST (VERIFY STRIP FIRST)", bg=CARD, fg=WARN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(0, 4))
        qt1 = tk.Frame(side, bg=CARD); qt1.pack(fill="x", pady=(0, 3))
        for txt, rgb, bgc, fgc in [
            ("White", (255, 255, 255), "#ffffff", "#0f172a"), ("Warm", (255, 180, 100), "#ffaf5f", "#1f1200"),
            ("Red", (255, 0, 0), "#ef4444", "#ffffff"), ("Green", (0, 255, 0), "#10b981", "#042419"),
            ("Blue", (0, 0, 255), "#3b82f6", "#ffffff"), ("Off", (0, 0, 0), "#7f1d1d", "#ffffff"),
        ]:
            tk.Button(qt1, text=txt, command=lambda c=rgb: self._quick_solid(c), bg=bgc, fg=fgc, relief="flat", padx=6, pady=4, font=("Segoe UI", 8, "bold")).pack(side="left", expand=True, fill="x", padx=1)

        qt2 = tk.Frame(side, bg=CARD); qt2.pack(fill="x", pady=(0, 10))
        tk.Button(qt2, text="Custom Color...", command=self._pick_esp_color, bg=ELEV, fg=CYAN, relief="flat", padx=8, pady=4, font=("Segoe UI", 8)).pack(side="left")
        tk.Label(qt2, text="GPIO:", bg=CARD, fg=MUTE, font=("Consolas", 8)).pack(side="left", padx=(8, 3))
        self.v_quick_pin = tk.IntVar(value=16)
        pin_cb = ttk.Combobox(qt2, textvariable=self.v_quick_pin, values=[16, 4, 2, 5, 13, 14, 15, 17, 18, 25, 26, 27, 32, 33], width=4, state="readonly")
        pin_cb.pack(side="left")
        pin_cb.bind("<<ComboboxSelected>>", lambda _e: self._switch_esp_pin())
        tk.Button(qt2, text="Auto Sync", command=lambda: self._quick_effect(0, 1), bg=ELEV, fg=OK, relief="flat", padx=8, pady=4, font=("Segoe UI", 8, "bold")).pack(side="right")

        tk.Label(side, text="SYNC SOURCE & TRANSPORT", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(2, 4))
        self.v_src_mode = tk.StringVar(value="screen")
        sm_row = tk.Frame(side, bg=CARD); sm_row.pack(fill="x", pady=2)
        tk.Radiobutton(sm_row, text="Screen / Movie Sync", variable=self.v_src_mode, value="screen", bg=CARD, fg=INK, selectcolor=ELEV, activebackground=CARD, activeforeground=INK, command=self._push_live_cfg).pack(side="left")
        tk.Radiobutton(sm_row, text="Music Beat Sync", variable=self.v_src_mode, value="music", bg=CARD, fg=INK, selectcolor=ELEV, activebackground=CARD, activeforeground=INK, command=self._push_live_cfg).pack(side="left", padx=12)

        self.v_conn_mode = tk.StringVar(value="wifi_at")
        tr_row = tk.Frame(side, bg=CARD); tr_row.pack(fill="x", pady=2)
        for lbl, val in [("Wi-Fi (AT 19446)", "wifi_at"), ("WLED (21324)", "wifi_wled"), ("USB Serial", "usb")]:
            tk.Radiobutton(tr_row, text=lbl, variable=self.v_conn_mode, value=val, bg=CARD, fg=CYAN if val == "wifi_wled" else INK,
                           selectcolor=ELEV, activebackground=CARD, activeforeground=INK, command=self._push_live_cfg).pack(side="left", padx=(0, 6))

        ipr = tk.Frame(side, bg=CARD); ipr.pack(fill="x", pady=5)
        self.v_ip = tk.StringVar()
        tk.Entry(ipr, textvariable=self.v_ip, bg=ELEV, fg=INK, insertbackground=INK, relief="flat", highlightthickness=1, highlightbackground=LINE).pack(side="left", fill="x", expand=True, ipady=5, ipadx=6)
        tk.Button(ipr, text="Auto-Find ESP32", command=self._auto_discover, bg=ACC, fg="#fff", relief="flat", padx=10, pady=5, font=("Segoe UI", 8, "bold")).pack(side="left", padx=(6, 0))

        dr = tk.Frame(side, bg=CARD); dr.pack(fill="x", pady=3)
        tk.Label(dr, text="Display:", bg=CARD, fg=MUTE, width=8, anchor="w").pack(side="left")
        self.v_mon = tk.StringVar()
        ttk.Combobox(dr, textvariable=self.v_mon, values=[m[4] for m in self._monitors], state="readonly").pack(side="left", fill="x", expand=True)

        tk.Label(side, text="1-CLICK SCENE PROFILES", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(10, 4))
        pg = tk.Frame(side, bg=CARD); pg.pack(fill="x")
        for idx, pname in enumerate(PROFILES.keys()):
            tk.Button(pg, text=pname, command=lambda p=pname: self._apply_profile(p), bg=ELEV, fg=INK, relief="flat", pady=5).grid(row=idx // 2, column=idx % 2, sticky="ew", padx=3, pady=2)
        pg.columnconfigure(0, weight=1); pg.columnconfigure(1, weight=1)

        tk.Label(side, text="MUSIC BEAT SYNC (DESKTOP AUDIO / MIC)", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(10, 4))
        ar = tk.Frame(side, bg=CARD); ar.pack(fill="x", pady=2)
        self.v_audio_src = tk.StringVar(value="desktop")
        tk.Radiobutton(ar, text="Desktop Audio (YouTube/Spotify/Games)", variable=self.v_audio_src, value="desktop", bg=CARD, fg=CYAN, selectcolor=ELEV, activebackground=CARD, activeforeground=CYAN, command=self._push_live_cfg).pack(anchor="w")
        tk.Radiobutton(ar, text="Microphone Input", variable=self.v_audio_src, value="mic", bg=CARD, fg=INK, selectcolor=ELEV, activebackground=CARD, activeforeground=INK, command=self._push_live_cfg).pack(anchor="w")

        ms_row = tk.Frame(side, bg=CARD); ms_row.pack(fill="x", pady=3)
        self.v_music_style = tk.StringVar()
        ttk.Combobox(ms_row, textvariable=self.v_music_style, values=["Spectrum Flow", "Bass Shockwave", "Cyber Strobe", "Warm Candle Beat"], state="readonly").pack(fill="x")
        self.v_music_gain = tk.DoubleVar()
        self._slider(side, "Audio Gain", self.v_music_gain, 0.5, 4.0, 0.1)

        tk.Label(side, text="ESP32 STAND-ALONE EFFECTS", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(10, 4))
        rf = tk.Frame(side, bg=CARD); rf.pack(fill="x")
        for label, m_idx, fx_idx in [("Auto Sync", 0, 1), ("Warm Bias", 1, 1), ("Rainbow", 1, 3), ("Cyber", 1, 5), ("Off", 2, 0)]:
            tk.Button(rf, text=label, command=lambda m=m_idx, fx=fx_idx: self._quick_effect(m, fx), bg=ELEV, fg=INK, relief="flat", padx=7, pady=4, font=("Segoe UI", 8)).pack(side="left", expand=True, fill="x", padx=2)

        prev_card = self._card(page, side="left", fill="both", expand=True)
        tk.Label(prev_card, text="LIVE AUTO BLACK-BAR CROP & GLOWING HALO PREVIEW", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(0, 8))
        self.canvas = tk.Canvas(prev_card, bg="#04070d", highlightthickness=1, highlightbackground=LINE)
        self.canvas.pack(fill="both", expand=True)

        met = tk.Frame(prev_card, bg=ELEV, padx=12, pady=8)
        met.pack(fill="x", pady=(8, 0))
        self.metrics_lbl = tk.Label(met, text="Click Auto-Find ESP32 or Start Live Sync to stream.", bg=ELEV, fg=INK, font=("Consolas", 9))
        self.metrics_lbl.pack(side="left")
        self.rate_lbl = tk.Label(met, text="0 FPS | 0 ms | 0 KB/s", bg=ELEV, fg=OK, font=("Consolas", 9, "bold"))
        self.rate_lbl.pack(side="right")

    def _build_tune_page(self, host: tk.Frame) -> None:
        page = tk.Frame(host, bg=BG); self._pages["tune"] = page
        c1 = self._card(page, side="left", fill="both", expand=True, padx=(0, 10))
        tk.Label(c1, text="COLOR, SMOOTHNESS & BIAS LIGHTING", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(0, 8))
        self.v_fps = tk.IntVar(); self.v_depth = tk.IntVar(); self.v_bri = tk.IntVar()
        self.v_vib = tk.DoubleVar(); self.v_gamma = tk.DoubleVar(); self.v_smooth = tk.IntVar(); self.v_bias = tk.IntVar()
        for lbl, var, a, b, r in [
            ("Target FPS", self.v_fps, 15, 75, 1), ("Edge Depth %", self.v_depth, 5, 32, 1),
            ("Brightness %", self.v_bri, 10, 100, 1), ("Vibrance", self.v_vib, 0.7, 2.3, 0.05),
            ("Gamma", self.v_gamma, 1.0, 2.6, 0.05), ("Smoothing %", self.v_smooth, 0, 90, 1), ("Bias Floor", self.v_bias, 0, 26, 1),
        ]:
            self._slider(c1, lbl, var, a, b, r)

        c2 = self._card(page, side="left", fill="both", expand=True)
        tk.Label(c2, text="BLACK-BAR AUTO CROP & WHITE BALANCE", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(0, 8))
        rb = tk.Frame(c2, bg=CARD); rb.pack(fill="x", pady=4)
        tk.Label(rb, text="Crop Mode:", bg=CARD, fg=MUTE, width=14, anchor="w").pack(side="left")
        self.v_barmode = tk.StringVar()
        ttk.Combobox(rb, textvariable=self.v_barmode, values=["auto", "letterbox", "off", "cinema219", "manual"], state="readonly").pack(side="left", fill="x", expand=True)
        self.v_thresh = tk.IntVar(); self.v_man_tb = tk.IntVar(); self.v_man_lr = tk.IntVar()
        self.v_wbr = tk.IntVar(); self.v_wbg = tk.IntVar(); self.v_wbb = tk.IntVar(); self.v_dark_standby = tk.BooleanVar(value=False)
        for lbl, var, a, b, r in [
            ("Black-Bar Luma", self.v_thresh, 4, 42, 1), ("Manual T/B %", self.v_man_tb, 0, 30, 1),
            ("Manual L/R %", self.v_man_lr, 0, 30, 1), ("WB Red %", self.v_wbr, 50, 100, 1),
            ("WB Green %", self.v_wbg, 50, 100, 1), ("WB Blue %", self.v_wbb, 50, 100, 1),
        ]:
            self._slider(c2, lbl, var, a, b, r)
        tk.Checkbutton(c2, text="Auto-yield to ESP32 Ambient when screen stays completely black >4s", variable=self.v_dark_standby,
                       bg=CARD, fg=INK, selectcolor=ELEV, activebackground=CARD, command=self._push_live_cfg).pack(anchor="w", pady=(8, 0))

    def _build_map_page(self, host: tk.Frame) -> None:
        page = tk.Frame(host, bg=BG); self._pages["map"] = page
        c1 = self._card(page, side="left", fill="both", expand=True, padx=(0, 10))
        tk.Label(c1, text="LED STRIP PERIMETER & CORNER DIRECTION", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(0, 8))
        gf = tk.Frame(c1, bg=CARD); gf.pack(fill="x", pady=4)
        self.v_top, self.v_bot, self.v_left, self.v_right = tk.IntVar(), tk.IntVar(), tk.IntVar(), tk.IntVar()
        for lbl, var in [("Top LEDs", self.v_top), ("Bottom LEDs", self.v_bot), ("Left LEDs", self.v_left), ("Right LEDs", self.v_right)]:
            col = tk.Frame(gf, bg=CARD); col.pack(side="left", expand=True, fill="x", padx=4)
            tk.Label(col, text=lbl, bg=CARD, fg=MUTE, font=("Consolas", 8)).pack()
            tk.Entry(col, textvariable=var, bg=ELEV, fg=INK, justify="center", relief="flat", highlightthickness=1, highlightbackground=LINE).pack(fill="x", ipady=5)

        cdf = tk.Frame(c1, bg=CARD); cdf.pack(fill="x", pady=10)
        self.v_corner = tk.StringVar(); self.v_dir = tk.StringVar()
        self.corner_names = ["Bottom-Left", "Top-Left", "Top-Right", "Bottom-Right"]
        ttk.Combobox(cdf, textvariable=self.v_corner, values=self.corner_names, state="readonly").pack(side="left", expand=True, fill="x", padx=(0, 6))
        ttk.Combobox(cdf, textvariable=self.v_dir, values=["Clockwise", "Counter-CW"], state="readonly").pack(side="left", expand=True, fill="x")

        bf = tk.Frame(c1, bg=CARD); bf.pack(fill="x", pady=8)
        tk.Button(bf, text="Pull Layout from ESP32", command=self._pull_esp_layout, bg=ELEV, fg=CYAN, relief="flat", pady=7).pack(side="left", expand=True, fill="x", padx=(0, 6))
        tk.Button(bf, text="Push Layout to ESP32", command=self._push_esp_layout, bg=ACC, fg="#fff", relief="flat", pady=7).pack(side="left", expand=True, fill="x")

        c2 = self._card(page, side="left", fill="both", expand=True)
        tk.Label(c2, text="USB ADALIGHT SERIAL & STOP BEHAVIOR", bg=CARD, fg=CYAN, font=("Consolas", 9, "bold")).pack(anchor="w", pady=(0, 8))
        rc = tk.Frame(c2, bg=CARD); rc.pack(fill="x", pady=4)
        self.v_com = tk.StringVar(); self.v_baud = tk.IntVar(value=921600)
        self.com_combo = ttk.Combobox(rc, textvariable=self.v_com, state="readonly"); self.com_combo.pack(side="left", fill="x", expand=True)
        tk.Button(rc, text="Scan COM", command=self._refresh_ports, bg=ELEV, fg=INK, relief="flat", padx=10, pady=5).pack(side="left", padx=6)
        ttk.Combobox(rc, textvariable=self.v_baud, values=[115200, 460800, 921600], width=10, state="readonly").pack(side="left")

        self.v_stop_action = tk.StringVar(value="idle")
        tk.Label(c2, text="When Sync Stops:", bg=CARD, fg=MUTE).pack(anchor="w", pady=(12, 4))
        tk.Radiobutton(c2, text="Return ESP32 to Ambient / Warm Bias Glow", variable=self.v_stop_action, value="idle", bg=CARD, fg=INK, selectcolor=ELEV, activebackground=CARD).pack(anchor="w")
        tk.Radiobutton(c2, text="Turn LEDs Off", variable=self.v_stop_action, value="off", bg=CARD, fg=INK, selectcolor=ELEV, activebackground=CARD).pack(anchor="w")
        self._refresh_ports()

    def _slider(self, parent, label: str, var, lo: float, hi: float, res: float) -> None:
        f = tk.Frame(parent, bg=CARD); f.pack(fill="x", pady=2)
        tk.Label(f, text=label, bg=CARD, fg=INK, width=18, anchor="w", font=("Segoe UI", 8)).pack(side="left")
        val_lbl = tk.Label(f, textvariable=var, bg=ELEV, fg=CYAN, width=5, font=("Consolas", 8, "bold"), pady=2)
        val_lbl.pack(side="right", padx=(6, 0))
        tk.Scale(f, variable=var, from_=lo, to=hi, resolution=res, orient="horizontal", bg=CARD, fg=ACC,
                 troughcolor="#1c2942", activebackground=CYAN, highlightthickness=0, bd=0, showvalue=False,
                 command=lambda _=None: self._push_live_cfg()).pack(side="right", fill="x", expand=True)

    def _apply_profile(self, name: str) -> None:
        p = PROFILES.get(name, {})
        if "bar_mode" in p: self.v_barmode.set(p["bar_mode"])
        if "target_fps" in p: self.v_fps.set(p["target_fps"])
        if "smoothing" in p: self.v_smooth.set(p["smoothing"])
        if "vibrance" in p: self.v_vib.set(p["vibrance"])
        if "edge_depth_pct" in p: self.v_depth.set(p["edge_depth_pct"])
        if "bias_floor" in p: self.v_bias.set(p["bias_floor"])
        if "gamma" in p: self.v_gamma.set(p["gamma"])
        self._push_live_cfg()
        self.status_lbl.config(text=f"● PROFILE: {name}", fg=CYAN)

    def _send_quick_serial_at(self, cmd: str) -> bool:
        if serial is None or not self.v_com.get(): return False
        if self.engine.running:
            self.engine.stop(); self.start_btn.config(text="▶ Start Live Sync", bg=OK, fg="#042419")
        try:
            with serial.Serial(self.v_com.get(), 115200, timeout=0.3, write_timeout=0.4) as s:
                s.write((cmd + "\n").encode("ascii")); s.flush()
            self.status_lbl.config(text=f"● USB: {cmd}", fg=OK)
            return True
        except Exception as exc:
            self.status_lbl.config(text=f"● USB ERR: {exc}", fg=RED); return False

    def _quick_solid(self, rgb: Tuple[int, int, int]) -> None:
        r, g, b = rgb
        if self.v_conn_mode.get() == "usb" and self.v_com.get():
            self._send_quick_serial_at("AT+EFFECT 0" if (r, g, b) == (0, 0, 0) else f"AT+TEST {r},{g},{b}")
            return
        res = esp_http_json(self.v_ip.get(), "/api/config", {"mode": 2}) if (r, g, b) == (0, 0, 0) else esp_http_json(self.v_ip.get(), "/api/test", {"r": r, "g": g, "b": b})
        self.status_lbl.config(text=f"● SOLID ({r},{g},{b})" if res else "● ESP32 UNREACHABLE", fg=OK if res else WARN)

    def _quick_effect(self, mode_idx: int, fx_idx: int) -> None:
        if self.v_conn_mode.get() == "usb" and self.v_com.get():
            self._send_quick_serial_at("AT+AUTO" if mode_idx == 0 else f"AT+EFFECT {fx_idx}"); return
        res = esp_http_json(self.v_ip.get(), "/api/config", {"mode": mode_idx, "idleEffect": fx_idx})
        self.status_lbl.config(text="● MODE UPDATED" if res else "● ESP32 UNREACHABLE", fg=OK if res else WARN)

    def _switch_esp_pin(self) -> None:
        pin = int(self.v_quick_pin.get())
        if self.v_conn_mode.get() == "usb" and self.v_com.get():
            self._send_quick_serial_at(f"AT+PIN {pin}"); return
        res = esp_http_json(self.v_ip.get(), "/api/config", {"ledPin": pin, "mode": 1, "idleEffect": 2})
        self.status_lbl.config(text=f"● GPIO {pin} SET" if res else "● ESP32 UNREACHABLE", fg=OK if res else WARN)

    def _pick_esp_color(self) -> None:
        rgb, _ = colorchooser.askcolor(title="Pick Solid / Bias Color for ESP32")
        if rgb and rgb[0] is not None: self._quick_solid((int(rgb[0]), int(rgb[1]), int(rgb[2])))

    def _esp_corner_test(self) -> None:
        if self.v_conn_mode.get() == "usb" and self.v_com.get(): self._send_quick_serial_at("AT+CORNERS"); return
        esp_http_json(self.v_ip.get(), "/api/test", {})

    def _open_web_ui(self) -> None:
        webbrowser.open(f"http://{self.v_ip.get().strip() or '192.168.4.1'}/")

    def _refresh_ports(self) -> None:
        ports = [p.device for p in serial.tools.list_ports.comports()] if serial is not None else []
        self.com_combo["values"] = ports
        if ports and not self.v_com.get(): self.v_com.set(ports[0])

    def _auto_discover(self) -> None:
        self.status_lbl.config(text="● SCANNING LAN...", fg=CYAN)
        self.root.update_idletasks()
        info = discover_esp32(1.4)
        if not info:
            self.status_lbl.config(text="● ESP32 NOT FOUND", fg=WARN); return
        self.v_ip.set(info.get("ip", "192.168.4.1"))
        self.v_conn_mode.set("wifi_at")
        self._apply_esp_info(info)
        self.status_lbl.config(text=f"● FOUND {self.v_ip.get()}", fg=OK)

    def _pull_esp_layout(self) -> None:
        info = esp_http_json(self.v_ip.get(), "/api/config")
        if info: self._apply_esp_info(info); messagebox.showinfo("Ambilight", "Synced strip layout from ESP32!")
        else: messagebox.showwarning("Ambilight", f"Cannot reach http://{self.v_ip.get()}/api/config")

    def _push_esp_layout(self) -> None:
        self._push_live_cfg()
        res = esp_http_json(self.v_ip.get(), "/api/config", {
            "topCount": self.cfg.top_count, "bottomCount": self.cfg.bottom_count,
            "leftCount": self.cfg.left_count, "rightCount": self.cfg.right_count,
            "startCorner": self.cfg.start_corner, "direction": self.cfg.direction,
        })
        messagebox.showinfo("Ambilight", "Saved perimeter layout to ESP32!") if res else messagebox.showwarning("Ambilight", "ESP32 unreachable.")

    def _apply_esp_info(self, info: dict) -> None:
        self.v_top.set(int(info.get("topCount", info.get("top", 36))))
        self.v_bot.set(int(info.get("bottomCount", info.get("bottom", 36))))
        self.v_left.set(int(info.get("leftCount", info.get("left", 24))))
        self.v_right.set(int(info.get("rightCount", info.get("right", 24))))
        self.v_corner.set(self.corner_names[int(info.get("startCorner", info.get("corner", 0))) % 4])
        self.v_dir.set("Counter-CW" if int(info.get("direction", info.get("dir", 0))) else "Clockwise")
        if "ledPin" in info: self.v_quick_pin.set(int(info["ledPin"]))
        self._push_live_cfg()

    def _apply_cfg_to_vars(self) -> None:
        c = self.cfg
        self.v_src_mode.set(c.source_mode); self.v_conn_mode.set(c.conn_mode)
        self.v_ip.set(c.esp_ip); self.v_com.set(c.com_port); self.v_baud.set(c.usb_baud)
        if self._monitors: self.v_mon.set(self._monitors[c.monitor_idx if c.monitor_idx < len(self._monitors) else 0][4])
        self.v_top.set(c.top_count); self.v_bot.set(c.bottom_count); self.v_left.set(c.left_count); self.v_right.set(c.right_count)
        self.v_corner.set(self.corner_names[c.start_corner % 4]); self.v_dir.set("Counter-CW" if c.direction else "Clockwise")
        self.v_fps.set(c.target_fps); self.v_depth.set(c.edge_depth_pct); self.v_bri.set(c.brightness)
        self.v_vib.set(c.vibrance); self.v_gamma.set(c.gamma); self.v_smooth.set(c.smoothing); self.v_bias.set(c.bias_floor)
        self.v_wbr.set(c.wb_r); self.v_wbg.set(c.wb_g); self.v_wbb.set(c.wb_b)
        self.v_barmode.set(c.bar_mode); self.v_thresh.set(c.bar_threshold); self.v_man_tb.set(c.manual_tb_pct); self.v_man_lr.set(c.manual_lr_pct)
        self.v_audio_src.set(c.audio_source); self.v_music_style.set(c.music_style); self.v_music_gain.set(c.music_gain)
        self.v_dark_standby.set(c.dark_standby); self.v_stop_action.set(c.stop_action)

    def _read_vars(self) -> AppConfig:
        mlbl = self.v_mon.get()
        midx = next((i for i, m in enumerate(self._monitors) if m[4] == mlbl), 0)
        return AppConfig(
            source_mode=self.v_src_mode.get(), conn_mode=self.v_conn_mode.get(), esp_ip=self.v_ip.get().strip(),
            com_port=self.v_com.get(), usb_baud=int(self.v_baud.get() or 921600), monitor_idx=midx,
            top_count=max(0, int(self.v_top.get() or 0)), bottom_count=max(0, int(self.v_bot.get() or 0)),
            left_count=max(0, int(self.v_left.get() or 0)), right_count=max(0, int(self.v_right.get() or 0)),
            start_corner=self.corner_names.index(self.v_corner.get()) if self.v_corner.get() in self.corner_names else 0,
            direction=1 if self.v_dir.get() == "Counter-CW" else 0,
            target_fps=int(self.v_fps.get()), edge_depth_pct=int(self.v_depth.get()), brightness=int(self.v_bri.get()),
            vibrance=float(self.v_vib.get()), gamma=float(self.v_gamma.get()), smoothing=int(self.v_smooth.get()),
            bias_floor=int(self.v_bias.get()), wb_r=int(self.v_wbr.get()), wb_g=int(self.v_wbg.get()), wb_b=int(self.v_wbb.get()),
            bar_mode=self.v_barmode.get(), bar_threshold=int(self.v_thresh.get()),
            manual_tb_pct=int(self.v_man_tb.get()), manual_lr_pct=int(self.v_man_lr.get()),
            audio_source=self.v_audio_src.get(), music_style=self.v_music_style.get() or "Spectrum Flow",
            music_gain=float(self.v_music_gain.get()), dark_standby=bool(self.v_dark_standby.get()), stop_action=self.v_stop_action.get(),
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
            self.start_btn.config(text="▶ Start Live Sync", bg=OK, fg="#042419")
            self.status_lbl.config(text="● STOPPED", fg=MUTE)
            self._save_cfg()
        else:
            self.cfg = self._read_vars(); self._save_cfg(); self.engine.start(self.cfg)
            self.start_btn.config(text="■ Stop Live Sync", bg=RED, fg="#ffffff")
            self.status_lbl.config(text="● STREAMING", fg=OK)

    def _schedule_preview(self, frame_bytes, grid_fallback, crop, leds, stats) -> None:
        self.root.after(0, lambda: self._render_preview(frame_bytes, grid_fallback, crop, leds, stats))

    def _schedule_error(self, msg: str) -> None:
        self.root.after(0, lambda: self._on_err(msg))

    def _on_err(self, msg: str) -> None:
        self.start_btn.config(text="▶ Start Live Sync", bg=OK, fg="#042419")
        self.status_lbl.config(text="● ERROR", fg=RED)
        messagebox.showerror("Sync Error", msg)

    def _render_preview(self, frame_bytes, grid_fallback, crop, leds, stats) -> None:
        cw, ch = max(280, self.canvas.winfo_width()), max(200, self.canvas.winfo_height())
        self.canvas.delete("all")
        mx, my = 52, 42
        bw, bh = cw - mx * 2, ch - my * 2

        if frame_bytes is not None:
            if Image is not None and ImageTk is not None:
                im = Image.frombytes("RGB", (SAMPLE_W, SAMPLE_H), frame_bytes).resize((max(16, int(bw)), max(16, int(bh))), Image.Resampling.BILINEAR)
                self._photo_ref = ImageTk.PhotoImage(im)
            else:
                self._photo_ref = tk.PhotoImage(data=f"P6 {SAMPLE_W} {SAMPLE_H} 255\n".encode("ascii") + frame_bytes).zoom(max(1, int(bw // SAMPLE_W)), max(1, int(bh // SAMPLE_H)))
            self.canvas.create_image(mx, my, anchor="nw", image=self._photo_ref)
            ct, cb, cl, cr = crop
            self.canvas.create_rectangle(mx + (cl / SAMPLE_W) * bw, my + (ct / SAMPLE_H) * bh,
                                         mx + ((SAMPLE_W - cr) / SAMPLE_W) * bw, my + ((SAMPLE_H - cb) / SAMPLE_H) * bh,
                                         outline=CYAN, width=2, dash=(6, 4))
        elif grid_fallback is not None:
            cols, rows = 32, 18
            cw_c, ch_c = bw / cols, bh / rows
            for r in range(rows):
                gy = (r * SAMPLE_H) // rows
                for c in range(cols):
                    rd, gn, bl = grid_fallback[gy][(c * SAMPLE_W) // cols]
                    self.canvas.create_rectangle(mx + c * cw_c, my + r * ch_c, mx + (c + 1) * cw_c + 1, my + (r + 1) * ch_c + 1, fill=f"#{rd:02x}{gn:02x}{bl:02x}", outline="")
        else:
            # Desktop / Mic Music Visualizer Bars
            self.canvas.create_rectangle(mx, my, mx + bw, my + bh, fill="#0b1322", outline=LINE)
            n_bars = 28
            bar_w = (bw - 40) / n_bars
            for i in range(n_bars):
                lvl = max(0.06, min(1.0, stats["energy"] * (0.55 + 0.55 * abs(math.sin(i * 0.5 + time.time() * 9)))))
                bh_bar = lvl * (bh * 0.68)
                x0 = mx + 20 + i * bar_w
                self.canvas.create_rectangle(x0 + 2, my + bh - 22 - bh_bar, x0 + bar_w - 2, my + bh - 22, fill=CYAN if i % 2 == 0 else "#a855f7", outline="")
            self.canvas.create_text(cw / 2, my + 24, text=f"{stats['backend'].upper()}  |  ENERGY {int(stats['energy']*100)}%  •  BASS {int(stats['bass']*100)}%",
                                    fill=INK, font=("Consolas", 10, "bold"))

        c_cfg = self.cfg
        pts: List[Tuple[float, float]] = []
        edge_pts = {
            "top": [(mx + (i + 0.5) * bw / max(1, c_cfg.top_count), my - 18) for i in range(c_cfg.top_count)],
            "right": [(mx + bw + 18, my + (i + 0.5) * bh / max(1, c_cfg.right_count)) for i in range(c_cfg.right_count)],
            "bottom": [(mx + bw - (i + 0.5) * bw / max(1, c_cfg.bottom_count), my + bh + 18) for i in range(c_cfg.bottom_count)],
            "left": [(mx - 18, my + bh - (i + 0.5) * bh / max(1, c_cfg.left_count)) for i in range(c_cfg.left_count)],
        }
        orders = [("left", "top", "right", "bottom"), ("top", "right", "bottom", "left"), ("right", "bottom", "left", "top"), ("bottom", "left", "top", "right")]
        for en in orders[c_cfg.start_corner % 4]:
            pts.extend(edge_pts[en])
        if c_cfg.direction == 1:
            pts.reverse()
        for idx, (px, py) in enumerate(pts):
            if idx < len(leds):
                r, g, b = leds[idx]
                hx = f"#{r:02x}{g:02x}{b:02x}"
                self.canvas.create_oval(px - 8, py - 8, px + 8, py + 8, fill="", outline=hx, width=2)
                self.canvas.create_oval(px - 5, py - 5, px + 5, py + 5, fill=hx, outline="#ffffff" if idx == 0 else "")

        self.status_lbl.config(text=f"● {stats['backend']} -> {stats['target']}", fg=OK)
        self.rate_lbl.config(text=f"{stats['fps']} FPS  |  {stats['ms']} ms  |  {stats['kbps']} KB/s")
        self.metrics_lbl.config(text=f"Auto Black-Bar Crop: Top {stats['top_pct']}%  •  Bot {stats['bot_pct']}%  •  Left {stats['left_pct']}%  •  Right {stats['right_pct']}%")

    def _on_close(self) -> None:
        self.engine.stop(); self._save_cfg(); self.root.destroy()


def run_selftest() -> int:
    if np is not None:
        grid = np.zeros((SAMPLE_H, SAMPLE_W, 3), dtype=np.uint8)
        grid[12 : SAMPLE_H // 2, :] = (0, 220, 255)
        grid[SAMPLE_H // 2 : SAMPLE_H - 12, :] = (255, 130, 0)
        grid[:12, :] = (4, 4, 4); grid[SAMPLE_H - 12 :, :] = (4, 4, 4)
        black = np.full((SAMPLE_H, SAMPLE_W, 3), 2, dtype=np.uint8)
    else:
        grid = [[(4, 4, 4) if (y < 12 or y >= SAMPLE_H - 12) else ((0, 220, 255) if y < SAMPLE_H // 2 else (255, 130, 0)) for _ in range(SAMPLE_W)] for y in range(SAMPLE_H)]
        black = [[(2, 2, 2)] * SAMPLE_W for _ in range(SAMPLE_H)]

    det = BlackBarDetector()
    crop = (0, 0, 0, 0)
    for _ in range(14):
        crop = det.update(grid, "auto", 14, 0, 0)
    assert crop == (12, 12, 0, 0), f"Bad crop {crop}"
    assert det.update(black, "auto", 14, 0, 0) == crop

    cfg = AppConfig(top_count=4, right_count=2, bottom_count=4, left_count=2, start_corner=1, direction=0, bias_floor=0, wb_r=100, wb_g=100, wb_b=100, vibrance=1.0)
    leds = compute_perimeter_leds(grid, crop, cfg, list(range(256)))
    assert leds[0] == (0, 220, 255) and leds[6] == (255, 130, 0)

    sampler = WasapiLoopbackSampler()
    ok_wasapi = sampler.start()
    if ok_wasapi:
        sampler.poll(1.5)
        sampler.stop()
    music = compute_music_leds(12, 0.8, 0.9, 1.0, cfg)
    assert len(music) == 12 and any(sum(c) > 0 for c in music)
    assert encode_at_udp_packet(leds)[:4] == b"ATL\x01" and encode_wled_drgb_packet(leds)[0] == 2
    print(f"SELFTEST PASS: NumpyCrop={crop}, WASAPI={ok_wasapi}, MusicBeat+Packets=OK")
    return 0


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        sys.exit(run_selftest())
    AmbilightGui().root.mainloop()
