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


def _resolve_external_target_window(win_ctrl: WindowController):
    fg = win_ctrl.get_foreground_info(include_own=False)
    if fg is not None:
        return fg
    target = win_ctrl.resolve_target_window(prefer_previous=True)
    if target is not None:
        return target
    wins = win_ctrl.enumerate_windows(exclude_own=True, timeout_s=1.2)
    preferred = ("chrome.exe", "msedge.exe", "firefox.exe", "code.exe", "notepad.exe", "winword.exe", "acrobat.exe")
    for pname in preferred:
        hit = next((w for w in wins if w.process_name.lower() == pname), None)
        if hit is not None:
            return hit
    return wins[0] if wins else None


def scroll_active_window(direction: str, win_ctrl: WindowController, *, amount: str = "normal") -> SystemActionResult:
    """Scroll the active external Windows/browser window via UIA ScrollPattern or Win32 fallback."""
    t0 = time.perf_counter()
    target = _resolve_external_target_window(win_ctrl)
    if target is None:
        return SystemActionResult(False, "SCROLL_PAGE", "There isn't an active window open to scroll.", "No target HWND")

    dir_low = (direction or "down").strip().lower()
    step_pct = 42.0 if amount == "more" else 24.0
    used_method = "win32"

    try:
        from pywinauto import Desktop  # noqa: PLC0415

        uia_win = Desktop(backend="uia").window(handle=target.hwnd)
        docs = uia_win.descendants(control_type="Document")
        if not docs:
            time.sleep(0.25)
            docs = uia_win.descendants(control_type="Document")
        if docs:
            sp = docs[0].iface_scroll
            if sp is not None and bool(sp.CurrentVerticallyScrollable):
                cur_pct = float(sp.CurrentVerticalScrollPercent or 0.0)
                if cur_pct < 0.0:
                    cur_pct = 0.0
                view_sz = float(sp.CurrentVerticalViewSize or 20.0)
                delta = max(step_pct, view_sz * (0.85 if amount == "more" else 0.55))
                if dir_low == "up":
                    nxt = max(0.0, cur_pct - delta)
                elif dir_low == "top":
                    nxt = 0.0
                elif dir_low == "bottom":
                    nxt = 100.0
                else:
                    nxt = min(100.0, cur_pct + delta)
                sp.SetScrollPercent(-1.0, nxt)
                used_method = "uia_scroll_pattern"
                return SystemActionResult(
                    True,
                    "SCROLL_PAGE",
                    f"Scrolled {dir_low}.",
                    f"HWND={target.hwnd} ({target.process_name}) -> {used_method} {cur_pct:.1f}%->{nxt:.1f}%",
                    round((time.perf_counter() - t0) * 1000.0, 1),
                )
    except Exception:
        pass

    # Fallback: post PageDown / PageUp / Home / End to child render controls & window
    win_ctrl.focus_window(target, backend="win32", timeout_s=1.0)
    u32 = ctypes.windll.user32
    vk = 0x22  # VK_NEXT
    if dir_low == "up":
        vk = 0x21  # VK_PRIOR
    elif dir_low == "top":
        vk = 0x24  # VK_HOME
    elif dir_low == "bottom":
        vk = 0x23  # VK_END

    children: list[int] = []
    cb = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(lambda h, _: (children.append(int(h)) is None))
    u32.EnumChildWindows(target.hwnd, cb, 0)
    repeats = 2 if (amount == "more" and dir_low in {"up", "down"}) else 1
    for _ in range(repeats):
        for ch in [target.hwnd, *children[:4]]:
            u32.PostMessageW(ch, 0x0100, vk, 0)
            u32.PostMessageW(ch, 0x0101, vk, 0)
        time.sleep(0.04)

    return SystemActionResult(
        True,
        "SCROLL_PAGE",
        f"Scrolled {dir_low}.",
        f"HWND={target.hwnd} ({target.process_name}) -> {used_method} vk=0x{vk:02X}",
        round((time.perf_counter() - t0) * 1000.0, 1),
    )


def find_in_active_window(query: str, win_ctrl: WindowController) -> SystemActionResult:
    """Open local in-page Find (Ctrl+F) inside the active desktop/browser window and search locally."""
    t0 = time.perf_counter()
    clean_q = (query or "").strip()[:120]
    if not clean_q:
        return SystemActionResult(False, "FIND_IN_PAGE", "What would you like me to search for on this page?", "Empty query")

    target = _resolve_external_target_window(win_ctrl)
    if target is None:
        return SystemActionResult(False, "FIND_IN_PAGE", "There isn't an active window open to search inside.", "No target HWND")

    res = win_ctrl.focus_window(target, backend="win32", timeout_s=1.2)
    if not res.ok:
        return SystemActionResult(False, "FIND_IN_PAGE", res.message, res.message)

    u32 = ctypes.windll.user32
    time.sleep(0.08)
    # Press Ctrl+F locally in active window
    u32.keybd_event(0x11, 0, 0, 0)  # VK_CONTROL
    u32.keybd_event(0x46, 0, 0, 0)  # 'F'
    u32.keybd_event(0x46, 0, _KEYEVENTF_KEYUP, 0)
    u32.keybd_event(0x11, 0, _KEYEVENTF_KEYUP, 0)
    time.sleep(0.10)

    # Clear prior find input via Ctrl+A then send Unicode characters safely via SendInput
    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_uint16),
            ("wScan", ctypes.c_uint16),
            ("dwFlags", ctypes.c_uint32),
            ("time", ctypes.c_uint32),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            _fields_ = [("ki", _KEYBDINPUT), ("_pad", ctypes.c_ubyte * 32)]

        _fields_ = [("type", ctypes.c_uint32), ("u", _U)]

    inputs: list[_INPUT] = []
    for ch in clean_q:
        code = ord(ch)
        for flags in (0x0004, 0x0006):  # KEYEVENTF_UNICODE | (KEYUP)
            inp = _INPUT()
            inp.type = 1
            inp.u.ki = _KEYBDINPUT(0, code, flags, 0, 0)
            inputs.append(inp)
    if inputs:
        arr = (_INPUT * len(inputs))(*inputs)
        u32.SendInput(len(inputs), ctypes.byref(arr), ctypes.sizeof(_INPUT))
    time.sleep(0.04)
    u32.keybd_event(0x0D, 0, 0, 0)  # VK_RETURN
    u32.keybd_event(0x0D, 0, _KEYEVENTF_KEYUP, 0)

    return SystemActionResult(
        True,
        "FIND_IN_PAGE",
        f"Searching this page for {clean_q}.",
        f"Ctrl+F in HWND={target.hwnd} ({target.title[:48]}) query={clean_q!r}",
        round((time.perf_counter() - t0) * 1000.0, 1),
    )


def extract_active_window_text(win_ctrl: WindowController, max_chars: int = 2200) -> tuple[str, str]:
    """Read visible page or document text locally via Windows UI Automation (zero network access)."""
    target = _resolve_external_target_window(win_ctrl)
    if target is None:
        return "", ""

    collected: list[str] = []
    seen: set[str] = set()
    try:
        from pywinauto import Desktop  # noqa: PLC0415

        uia_win = Desktop(backend="uia").window(handle=target.hwnd)
        docs = uia_win.descendants(control_type="Document")
        if not docs:
            time.sleep(0.25)
            docs = uia_win.descendants(control_type="Document")

        roots = docs if docs else [uia_win]
        total_len = 0
        for root in roots[:2]:
            for node in root.descendants():
                try:
                    ctype = str(node.element_info.control_type or "")
                    if ctype in {"Button", "MenuItem", "TabItem", "ToolBar", "ScrollBar"}:
                        continue
                    txt = str(node.window_text() or "").strip()
                    if not txt and ctype == "Edit":
                        try:
                            vp = node.iface_value
                            if vp is not None:
                                txt = str(vp.CurrentValue or "").strip()
                        except Exception:
                            pass
                    if not txt or len(txt) < 3:
                        continue
                    norm_line = " ".join(txt.split())
                    if norm_line in seen or norm_line.startswith(("http://", "https://")):
                        continue
                    seen.add(norm_line)
                    collected.append(norm_line)
                    total_len += len(norm_line) + 1
                    if total_len >= max_chars or len(collected) >= 40:
                        break
                except Exception:
                    continue
            if total_len >= max_chars or len(collected) >= 40:
                break
    except Exception:
        pass

    joined = "\n".join(collected)[:max_chars].strip()
    if len(joined) < 30:
        clip = read_clipboard_text(max_chars=max_chars)
        if len(clip) > len(joined):
            return clip, target.title
    return joined, target.title
