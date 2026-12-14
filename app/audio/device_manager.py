"""Windows WASAPI microphone discovery and OS mic privacy inspection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional
import winreg

import sounddevice as sd


@dataclass(frozen=True)
class AudioDeviceInfo:
    """Validated metadata for a Windows audio input device."""

    index: int
    name: str
    hostapi_name: str
    max_input_channels: int
    default_samplerate: int
    is_default: bool


def read_windows_mic_privacy_status() -> str:
    """Read Windows OS system-wide microphone privacy consent (read-only)."""
    subkey = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "Value")
                if isinstance(val, str) and val.lower() == "deny":
                    return "Deny (Windows Global Mic Disabled)"
        except OSError:
            continue
    return "Allow (Windows Global Mic Enabled)"


class AudioDeviceManager:
    """Discovers Windows WASAPI microphone input devices cleanly."""

    def list_input_devices(self, *, refresh_portaudio: bool = False) -> List[AudioDeviceInfo]:
        """Return active Windows WASAPI input devices (or fallback if no WASAPI)."""
        if refresh_portaudio:
            self.reinitialize_portaudio()

        hostapis = sd.query_hostapis()
        wasapi_idx: Optional[int] = None
        for idx, ha in enumerate(hostapis):
            if "wasapi" in str(ha.get("name", "")).lower():
                wasapi_idx = idx
                break

        default_in_idx: Optional[int] = None
        if wasapi_idx is not None:
            default_in_idx = hostapis[wasapi_idx].get("default_input_device")
        else:
            try:
                default_in_idx = sd.default.device[0]
            except Exception:
                default_in_idx = None

        devices: List[AudioDeviceInfo] = []
        for idx, dev in enumerate(sd.query_devices()):
            max_ch = int(dev.get("max_input_channels", 0))
            if max_ch <= 0:
                continue
            ha_idx = int(dev.get("hostapi", -1))
            if wasapi_idx is not None and ha_idx != wasapi_idx:
                continue
            ha_name = str(hostapis[ha_idx].get("name", "Unknown")) if 0 <= ha_idx < len(hostapis) else "Unknown"
            devices.append(
                AudioDeviceInfo(
                    index=idx,
                    name=str(dev.get("name", f"Input Device {idx}")),
                    hostapi_name=ha_name,
                    max_input_channels=max_ch,
                    default_samplerate=int(round(float(dev.get("default_samplerate", 48000)))),
                    is_default=(idx == default_in_idx),
                )
            )

        devices.sort(key=lambda d: (not d.is_default, d.index))
        return devices

    def find_device(self, device_index: Optional[int] = None, *, refresh_portaudio: bool = False) -> Optional[AudioDeviceInfo]:
        """Resolve requested device index or fall back to the default WASAPI mic."""
        devices = self.list_input_devices(refresh_portaudio=refresh_portaudio)
        if not devices:
            return None
        if device_index is not None:
            for dev in devices:
                if dev.index == device_index:
                    return dev
        for dev in devices:
            if dev.is_default:
                return dev
        return devices[0]

    @staticmethod
    def reinitialize_portaudio() -> None:
        """Refresh PortAudio's Windows device list (call only when streams are closed)."""
        sd._terminate()
        sd._initialize()
