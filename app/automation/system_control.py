"""Native local Windows system & hardware controls (Core Audio COM, WMI brightness, GDI screenshot, media, psutil)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import ctypes
import ctypes.wintypes
from ctypes import POINTER, cast, c_float, c_int, HRESULT
import json
import os
from pathlib import Path
import struct
import subprocess
import time
from typing import Optional
import zlib

import comtypes
from comtypes import CLSCTX_ALL, CoInitialize, CoUninitialize, COMMETHOD, GUID, IUnknown
import psutil

from app.automation.window_controller import WindowController


_VK_MEDIA_NEXT = 0xB0
_VK_MEDIA_PREV = 0xB1
_VK_MEDIA_STOP = 0xB2
_VK_MEDIA_PLAY_PAUSE = 0xB3
_VK_LWIN = 0x5B
_VK_LEFT = 0x25
_VK_RIGHT = 0x27
_KEYEVENTF_KEYUP = 0x0002


class _IAudioEndpointVolume(IUnknown):
    _iid_ = GUID("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    _methods_ = [
        COMMETHOD([], HRESULT, "RegisterControlChangeNotify", (["in"], POINTER(IUnknown), "pNotify")),
        COMMETHOD([], HRESULT, "UnregisterControlChangeNotify", (["in"], POINTER(IUnknown), "pNotify")),
        COMMETHOD([], HRESULT, "GetChannelCount", (["out"], POINTER(ctypes.c_uint), "pnChannelCount")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevel", (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], HRESULT, "SetMasterVolumeLevelScalar", (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevel", (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], HRESULT, "GetMasterVolumeLevelScalar", (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevel", (["in"], ctypes.c_uint, "nChannel"), (["in"], c_float, "fLevelDB"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], HRESULT, "SetChannelVolumeLevelScalar", (["in"], ctypes.c_uint, "nChannel"), (["in"], c_float, "fLevel"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevel", (["in"], ctypes.c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevelDB")),
        COMMETHOD([], HRESULT, "GetChannelVolumeLevelScalar", (["in"], ctypes.c_uint, "nChannel"), (["out"], POINTER(c_float), "pfLevel")),
        COMMETHOD([], HRESULT, "SetMute", (["in"], c_int, "bMute"), (["in"], POINTER(GUID), "pguidEventContext")),
        COMMETHOD([], HRESULT, "GetMute", (["out"], POINTER(c_int), "pbMute")),
    ]


class _IMMDevice(IUnknown):
    _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
    _methods_ = [
        COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], ctypes.c_uint, "dwClsCtx"), (["in"], ctypes.c_void_p, "pActivationParams"), (["out"], POINTER(POINTER(IUnknown)), "ppInterface")),
    ]


class _IMMDeviceEnumerator(IUnknown):
    _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
    _methods_ = [
        COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_int, "dataFlow"), (["in"], ctypes.c_uint, "dwStateMask"), (["out"], POINTER(IUnknown), "ppDevices")),
        COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_int, "dataFlow"), (["in"], c_int, "role"), (["out"], POINTER(POINTER(_IMMDevice)), "ppEndpoint")),
    ]


@dataclass(frozen=True)
class SystemActionResult:
    ok: bool
    action: str
    spoken_response: str
    detail: str
    latency_ms: float = 0.0


def _with_endpoint_volume(fn):
    CoInitialize()
    try:
        enum = comtypes.CoCreateInstance(GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}"), interface=_IMMDeviceEnumerator)
        dev = enum.GetDefaultAudioEndpoint(0, 1)
        iface = dev.Activate(ctypes.byref(_IAudioEndpointVolume._iid_), CLSCTX_ALL, None)
        ep = cast(iface, POINTER(_IAudioEndpointVolume))
        return fn(ep)
    finally:
        try:
            CoUninitialize()
        except Exception:
            pass


def set_system_volume(percent: int) -> SystemActionResult:
    t0 = time.perf_counter()
    pct = max(0, min(100, int(percent)))
    try:
        def _apply(ep):
            ep.SetMasterVolumeLevelScalar(pct / 100.0, None)
            if pct > 0:
                ep.SetMute(0, None)
            return round(ep.GetMasterVolumeLevelScalar() * 100)

        actual = _with_endpoint_volume(_apply)
        return SystemActionResult(True, "SET_VOLUME", f"Volume set to {actual} percent.", f"Windows master volume={actual}%", round((time.perf_counter() - t0) * 1000.0, 1))
    except Exception as exc:
        return SystemActionResult(False, "SET_VOLUME", "Couldn't adjust Windows volume.", f"COM audio error: {exc}", round((time.perf_counter() - t0) * 1000.0, 1))


def step_system_volume(delta_pct: int) -> SystemActionResult:
    t0 = time.perf_counter()
    try:
        def _step(ep):
            cur = round(ep.GetMasterVolumeLevelScalar() * 100)
            nxt = max(0, min(100, cur + int(delta_pct)))
            ep.SetMasterVolumeLevelScalar(nxt / 100.0, None)
            if nxt > 0:
                ep.SetMute(0, None)
            return cur, nxt

        cur, nxt = _with_endpoint_volume(_step)
        return SystemActionResult(True, "VOLUME_STEP", f"Volume adjusted to {nxt} percent.", f"Volume {cur}% -> {nxt}%", round((time.perf_counter() - t0) * 1000.0, 1))
    except Exception as exc:
        return SystemActionResult(False, "VOLUME_STEP", "Couldn't change volume.", f"COM audio error: {exc}", round((time.perf_counter() - t0) * 1000.0, 1))


def set_system_mute(muted: bool) -> SystemActionResult:
    t0 = time.perf_counter()
    try:
        def _mute(ep):
            ep.SetMute(1 if muted else 0, None)
            return bool(ep.GetMute())

        actual = _with_endpoint_volume(_mute)
        msg = "System audio muted." if actual else "System audio unmuted."
        return SystemActionResult(True, "MUTE_AUDIO", msg, f"Master mute={actual}", round((time.perf_counter() - t0) * 1000.0, 1))
    except Exception as exc:
        return SystemActionResult(False, "MUTE_AUDIO", "Couldn't toggle system mute.", f"COM audio error: {exc}", round((time.perf_counter() - t0) * 1000.0, 1))


def _query_wmi_brightness() -> Optional[int]:
    ps = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", "(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness"],
        shell=False,
        capture_output=True,
        text=True,
        timeout=4,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if ps.returncode == 0 and ps.stdout.strip().isdigit():
        return int(ps.stdout.strip())
    return None


def set_brightness(percent: int) -> SystemActionResult:
    t0 = time.perf_counter()
    pct = max(5, min(100, int(percent)))
    try:
        ps = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                f"$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods | Select-Object -First 1; if ($m) {{ Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{{Timeout=1; Brightness={pct}}} | Out-Null; Write-Output 'OK' }}",
            ],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if ps.returncode == 0 and "OK" in ps.stdout:
            return SystemActionResult(True, "SET_BRIGHTNESS", f"Brightness set to {pct} percent.", f"Display brightness={pct}%", round((time.perf_counter() - t0) * 1000.0, 1))
        return SystemActionResult(False, "SET_BRIGHTNESS", "Display brightness control isn't supported on this monitor.", ps.stderr.strip() or "No WMI brightness method", round((time.perf_counter() - t0) * 1000.0, 1))
    except Exception as exc:
        return SystemActionResult(False, "SET_BRIGHTNESS", "Couldn't adjust brightness.", str(exc), round((time.perf_counter() - t0) * 1000.0, 1))


def step_brightness(delta_pct: int) -> SystemActionResult:
    cur = _query_wmi_brightness()
    if cur is None:
        cur = 50
    return set_brightness(max(5, min(100, cur + int(delta_pct))))


def media_control(kind: str) -> SystemActionResult:
    t0 = time.perf_counter()
    k = (kind or "play_pause").strip().lower()
    vk_map = {
        "play_pause": (_VK_MEDIA_PLAY_PAUSE, "Toggled media playback."),
        "play": (_VK_MEDIA_PLAY_PAUSE, "Toggled media playback."),
        "pause": (_VK_MEDIA_PLAY_PAUSE, "Toggled media playback."),
        "next": (_VK_MEDIA_NEXT, "Skipped to the next track."),
        "prev": (_VK_MEDIA_PREV, "Went back to the previous track."),
        "previous": (_VK_MEDIA_PREV, "Went back to the previous track."),
        "stop": (_VK_MEDIA_STOP, "Stopped media playback."),
    }
    vk, msg = vk_map.get(k, (_VK_MEDIA_PLAY_PAUSE, "Toggled media playback."))
    user32 = ctypes.windll.user32
    user32.keybd_event(vk, 0, 0, 0)
    user32.keybd_event(vk, 0, _KEYEVENTF_KEYUP, 0)
    return SystemActionResult(True, "MEDIA_CONTROL", msg, f"Win32 media key {k}", round((time.perf_counter() - t0) * 1000.0, 1))


def snap_foreground_window(side: str, win_ctrl: WindowController) -> SystemActionResult:
    t0 = time.perf_counter()
    target = win_ctrl.resolve_target_window(prefer_previous=False)
    if target is None:
        return SystemActionResult(False, "SNAP_WINDOW", "There isn't an active window to snap.", "No target HWND")
    res = win_ctrl.focus_window(target)
    if not res.ok:
        return SystemActionResult(False, "SNAP_WINDOW", res.message, res.message)
    vk_dir = _VK_LEFT if str(side).lower().startswith("left") else _VK_RIGHT
    user32 = ctypes.windll.user32
    user32.keybd_event(_VK_LWIN, 0, 0, 0)
    user32.keybd_event(vk_dir, 0, 0, 0)
    user32.keybd_event(vk_dir, 0, _KEYEVENTF_KEYUP, 0)
    user32.keybd_event(_VK_LWIN, 0, _KEYEVENTF_KEYUP, 0)
    label = "left" if vk_dir == _VK_LEFT else "right"
    return SystemActionResult(True, "SNAP_WINDOW", f"Snapped {target.title[:40]} to the {label}.", f"Snapped HWND={target.hwnd} {label}", round((time.perf_counter() - t0) * 1000.0, 1))


def lock_workstation() -> SystemActionResult:
    t0 = time.perf_counter()
    ok = bool(ctypes.windll.user32.LockWorkStation())
    return SystemActionResult(ok, "LOCK_WORKSTATION", "Locking your screen." if ok else "Failed to lock screen.", f"LockWorkStation={ok}", round((time.perf_counter() - t0) * 1000.0, 1))


def _encode_png_rgba_or_bgra(width: int, height: int, bgra_bytes: bytes) -> bytes:
    """Minimal dependency-free top-down BGRA -> RGB PNG encoder using stdlib zlib."""
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        row_off = y * stride
        for x in range(width):
            b, g, r = bgra_bytes[row_off + x * 4 : row_off + x * 4 + 3]
            raw.extend((r, g, b))

    def _chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + _chunk(b"IEND", b"")


def take_screenshot() -> SystemActionResult:
    t0 = time.perf_counter()
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    try:
        w = int(user32.GetSystemMetrics(0))
        h = int(user32.GetSystemMetrics(1))
        if w <= 0 or h <= 0:
            return SystemActionResult(False, "TAKE_SCREENSHOT", "Screen metrics unavailable.", "Zero screen size")

        hdc_screen = user32.GetDC(0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
        old = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            ok_bb = bool(gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_screen, 0, 0, 0x00CC0020))
            if not ok_bb:
                fg = user32.GetForegroundWindow()
                if fg:
                    r_fg = ctypes.wintypes.RECT()
                    if user32.GetWindowRect(fg, ctypes.byref(r_fg)):
                        fw = max(1, r_fg.right - r_fg.left)
                        fh = max(1, r_fg.bottom - r_fg.top)
                        gdi32.SelectObject(hdc_mem, old)
                        gdi32.DeleteObject(hbmp)
                        w, h = fw, fh
                        hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, w, h)
                        old = gdi32.SelectObject(hdc_mem, hbmp)
                        ok_bb = bool(user32.PrintWindow(fg, hdc_mem, 2))
            if not ok_bb:
                gdi32.SelectObject(hdc_mem, old)
                old = None
                return SystemActionResult(False, "TAKE_SCREENSHOT", "Desktop capture was blocked in the current Windows session.", "BitBlt and PrintWindow returned 0")

            gdi32.SelectObject(hdc_mem, old)
            old = None

            class _BITMAPINFOHEADER(ctypes.Structure):
                _fields_ = [
                    ("biSize", ctypes.c_uint32),
                    ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32),
                    ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16),
                    ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32),
                    ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32),
                    ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32),
                ]

            bmi = _BITMAPINFOHEADER()
            bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bmi.biWidth = w
            bmi.biHeight = -h  # top-down DIB
            bmi.biPlanes = 1
            bmi.biBitCount = 32
            bmi.biCompression = 0

            buf = (ctypes.c_ubyte * (w * h * 4))()
            gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
            png_bytes = _encode_png_rgba_or_bgra(w, h, bytes(buf))
        finally:
            if old is not None:
                gdi32.SelectObject(hdc_mem, old)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(0, hdc_screen)

        out_dir = Path(os.path.expanduser("~")) / "Pictures" / "Screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"noryx_screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
        out_file.write_bytes(png_bytes)
        return SystemActionResult(True, "TAKE_SCREENSHOT", f"Saved screenshot to {out_file.name}.", str(out_file), round((time.perf_counter() - t0) * 1000.0, 1))
    except Exception as exc:
        return SystemActionResult(False, "TAKE_SCREENSHOT", "Couldn't capture desktop screenshot.", str(exc), round((time.perf_counter() - t0) * 1000.0, 1))


def read_time_date() -> SystemActionResult:
    now = datetime.now()
    msg = f"It is {now.strftime('%I:%M %p').lstrip('0')} on {now.strftime('%A, %B %d, %Y')}."
    return SystemActionResult(True, "TIME_DATE", msg, msg, 0.2)


def read_system_status(topic: str = "all") -> SystemActionResult:
    t0 = time.perf_counter()
    tl = (topic or "all").lower()
    parts = []
    if tl in {"all", "battery"}:
        bat = psutil.sensors_battery()
        if bat is not None:
            plug = "plugged in" if bat.power_plugged else "on battery"
            parts.append(f"Battery is at {int(round(bat.percent))} percent and {plug}.")
        elif tl == "battery":
            parts.append("No battery sensor detected.")
    if tl in {"all", "cpu", "ram", "memory", "system"}:
        cpu = psutil.cpu_percent(interval=0.15)
        vm = psutil.virtual_memory()
        parts.append(f"CPU usage is {cpu:.0f} percent, and RAM is {vm.percent:.0f} percent used with {vm.available / (1024 ** 3):.1f} gigabytes available.")
    if tl in {"all", "disk", "storage", "system"}:
        disk_bits = []
        for letter in ("C:", "E:"):
            try:
                du = psutil.disk_usage(letter + "\\")
                disk_bits.append(f"drive {letter[0]} has {du.free / (1024 ** 3):.0f} gigabytes free")
            except Exception:
                pass
        if disk_bits:
            parts.append("Storage: " + ", and ".join(disk_bits) + ".")
    msg = " ".join(parts) if parts else "System metrics are healthy."
    return SystemActionResult(True, "SYSTEM_STATUS", msg, msg, round((time.perf_counter() - t0) * 1000.0, 1))


def read_clipboard_text(max_chars: int = 2400) -> str:
    try:
        import win32clipboard

        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                data = str(win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT) or "").strip()
                return data[:max_chars]
        finally:
            win32clipboard.CloseClipboard()
    except Exception:
        pass
    return ""
