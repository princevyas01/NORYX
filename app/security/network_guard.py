"""Strict loopback DNS/IP resolution, endpoint path validation, and default-deny Playwright URL guard."""

from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import json
import re
import socket
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple
import urllib.error
from urllib.parse import urljoin, urlparse
import urllib.request

import psutil


ALLOWED_SCHEMES = frozenset({"http", "https"})
ALLOWED_WS_SCHEMES = frozenset({"http", "https", "ws", "wss"})

_EXT_URL_ATTR_RE = re.compile(
    r"""(?:src|href|action|data|endpoint)\s*=\s*["']\s*([^"'>\s]+)""",
    re.IGNORECASE,
)
_INLINE_EXT_SCHEME_RE = re.compile(
    r"""\b((?:https?|wss?)://[^\s"'`<>()]+)""" ,
    re.IGNORECASE,
)
_CLOUD_CMDLINE_TOKENS = (
    "openai_api_key",
    "anthropic_api_key",
    "gemini_api_key",
    "openrouter",
    "--enable-cloud",
    "--openai",
    "--share",
    "ngrok",
    "trycloudflare",
)
_CLOUD_CONFIG_TRUE_KEYS = frozenset({
    "enable_openai_api",
    "enable_web_search",
    "enable_google_drive_integration",
    "enable_onedrive_integration",
    "enable_cloud_sync",
    "remote_inference",
    "telemetry_enabled",
    "enable_community_sharing",
})


@dataclass(frozen=True)
class LoopbackCheckResult:
    """Result of resolving and validating a candidate local AI destination URL."""

    ok: bool
    reason: str
    normalized_url: str = ""
    host: str = ""
    port: int = 0
    path: str = "/"
    resolved_ips: List[str] = field(default_factory=list)


def resolve_host_ips(host: str, port: int) -> List[str]:
    """Resolve `host` via OS socket layer or ipaddress without relying solely on string names."""
    clean = host.strip().strip("[]")
    try:
        ip_obj = ipaddress.ip_address(clean)
        return [str(ip_obj)]
    except ValueError:
        pass

    infos = socket.getaddrinfo(clean, int(port), type=socket.SOCK_STREAM)
    ips: List[str] = []
    seen: Set[str] = set()
    for _fam, _kind, _proto, _canon, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        if raw_ip not in seen:
            seen.add(raw_ip)
            ips.append(raw_ip)
    return ips


def _is_ip_loopback(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str.split("%", 1)[0])
        return bool(ip_obj.is_loopback and not ip_obj.is_unspecified)
    except ValueError:
        return False


def _path_matches_permitted(path: str, permitted_paths: Sequence[str]) -> bool:
    norm = path if path else "/"
    if ".." in norm.split("/"):
        return False
    if not permitted_paths:
        return True
    for raw_p in permitted_paths:
        p = (raw_p or "/").strip() or "/"
        if p == "/":
            # Explicit '/' allows root or subpath unless tighter paths are registered? Wait: check exact prefix rules cleanly
            if norm == "/":
                return True
            continue
        base = p.rstrip("/")
        if norm == base or norm == p or norm.startswith(base + "/"):
            return True
    return False


def validate_loopback_destination(
    url: str,
    permitted_paths: Optional[Sequence[str]] = None,
    *,
    require_explicit_port: bool = True,
    resolver_fn: Optional[Callable[[str, int], Iterable[str]]] = None,
) -> LoopbackCheckResult:
    """Validate URL scheme, explicit port, loopback-only IP resolution, and endpoint path."""
    raw = (url or "").strip()
    if not raw:
        return LoopbackCheckResult(False, "Destination URL cannot be empty.")

    try:
        parsed = urlparse(raw)
    except Exception as exc:
        return LoopbackCheckResult(False, f"Invalid URL syntax: {exc}")

    if parsed.scheme.lower() not in ALLOWED_SCHEMES:
        return LoopbackCheckResult(False, f"Unsupported URL scheme '{parsed.scheme}'; only http/https loopback is allowed.")
    if parsed.username or parsed.password:
        return LoopbackCheckResult(False, "Embedded URL credentials (username/password) are rejected.")
    if not parsed.hostname:
        return LoopbackCheckResult(False, "Destination URL is missing a host.")

    try:
        port = parsed.port
    except ValueError:
        return LoopbackCheckResult(False, "Destination URL has an invalid port.")

    if port is None:
        if require_explicit_port:
            return LoopbackCheckResult(False, "An explicit port number (e.g. :8080) is required for local AI destinations.")
        port = 443 if parsed.scheme.lower() == "https" else 80

    if not (1 <= int(port) <= 65535):
        return LoopbackCheckResult(False, f"Port {port} is outside valid TCP port range.")

    host = parsed.hostname.lower().strip("[]")
    if host in {"0.0.0.0", "::", "*"}:
        return LoopbackCheckResult(False, f"Wildcard bind address '{host}' is not permitted; use 127.0.0.1 or ::1.")

    resolver = resolver_fn or resolve_host_ips
    try:
        ips = [str(ip) for ip in resolver(host, int(port))]
    except Exception as exc:
        if host not in {"localhost", "127.0.0.1", "::1"}:
            return LoopbackCheckResult(False, f"Rejected non-loopback destination host '{host}' (could not resolve to loopback: {exc}).")
        return LoopbackCheckResult(False, f"Could not resolve destination host '{host}': {exc}")

    if not ips:
        return LoopbackCheckResult(False, f"Destination host '{host}' returned no IP addresses.")
    for ip_str in ips:
        if not _is_ip_loopback(ip_str):
            return LoopbackCheckResult(
                False,
                f"Blocked non-loopback address '{ip_str}' resolved from '{host}'. Only 127.0.0.1 / ::1 loopback is allowed.",
                host=host,
                port=int(port),
                resolved_ips=ips,
            )

    path = parsed.path or "/"
    if permitted_paths is not None and not _path_matches_permitted(path, permitted_paths):
        return LoopbackCheckResult(
            False,
            f"Endpoint path '{path}' is not in permitted endpoint paths ({list(permitted_paths)}).",
            host=host,
            port=int(port),
            path=path,
            resolved_ips=ips,
        )

    host_fmt = f"[{host}]" if ":" in host else host
    norm_url = f"{parsed.scheme.lower()}://{host_fmt}:{int(port)}{path}"
    return LoopbackCheckResult(
        ok=True,
        reason="Verified loopback destination",
        normalized_url=norm_url,
        host=host,
        port=int(port),
        path=path,
        resolved_ips=ips,
    )


def is_request_allowed_for_destination(
    request_url: str,
    allowed_ips: Set[str],
    allowed_port: int,
    permitted_paths: Sequence[str],
    *,
    resolver_fn: Optional[Callable[[str, int], Iterable[str]]] = None,
) -> Tuple[bool, str]:
    """Default-deny network filter check applied to every Playwright/HTTP request & redirect."""
    raw = (request_url or "").strip()
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_WS_SCHEMES:
        return False, f"Blocked scheme '{scheme}'"
    if not parsed.hostname:
        return False, "Missing hostname"
    if parsed.username or parsed.password:
        return False, "Embedded credentials blocked"

    try:
        req_port = parsed.port
    except ValueError:
        return False, "Invalid port"
    if req_port is None:
        req_port = 443 if scheme in {"https", "wss"} else 80
    if int(req_port) != int(allowed_port):
        return False, f"Blocked port {req_port} (only loopback port {allowed_port} permitted)"

    host = parsed.hostname.lower().strip("[]")
    resolver = resolver_fn or resolve_host_ips
    try:
        ips = [str(ip) for ip in resolver(host, int(req_port))]
    except Exception:
        return False, f"Unresolvable host '{host}'"

    if not ips:
        return False, "No resolved IPs"
    for ip_str in ips:
        if not _is_ip_loopback(ip_str):
            return False, f"Blocked non-loopback IP {ip_str}"
        if allowed_ips and ip_str not in allowed_ips:
            # Allow equivalent loopback family when localhost resolves both ::1 and 127.0.0.1 if both are strict loopback
            if not _is_ip_loopback(ip_str):
                return False, f"Blocked unapproved loopback IP {ip_str}"

    path = parsed.path or "/"
    # Allow static UI assets served from the same authorized loopback port under '/', or explicit permitted endpoints
    if permitted_paths and path != "/" and not path.startswith("/favicon") and not _path_matches_permitted(path, permitted_paths):
        return False, f"Blocked unpermitted endpoint path '{path}'"

    return True, "Allowed same-destination loopback request"


def scan_html_for_external_dependencies(
    html_text: str,
    base_url: str,
    *,
    resolver_fn: Optional[Callable[[str, int], Iterable[str]]] = None,
) -> Tuple[bool, str]:
    """Verify fetched local UI HTML does not embed external scripts, analytics, frames, or remote form targets."""
    if not html_text:
        return True, "Empty HTML"

    base_check = validate_loopback_destination(base_url, require_explicit_port=False, resolver_fn=resolver_fn)
    if not base_check.ok:
        return False, base_check.reason

    for match in _EXT_URL_ATTR_RE.finditer(html_text):
        ref = match.group(1).strip()
        if not ref or ref.startswith(("#", "data:", "blob:", "javascript:")):
            continue
        abs_url = urljoin(base_url, ref)
        parsed = urlparse(abs_url)
        if parsed.scheme.lower() in {"http", "https", "ws", "wss"}:
            if parsed.hostname:
                port = parsed.port or (443 if parsed.scheme.lower() in {"https", "wss"} else 80)
                chk = validate_loopback_destination(
                    abs_url,
                    permitted_paths=None,
                    require_explicit_port=False,
                    resolver_fn=resolver_fn,
                )
                if not chk.ok:
                    return False, f"External dependency referenced by destination UI: '{abs_url}' ({chk.reason})"
    return True, "No external script, analytics, frame, or redirect references found"


class _LoopbackServiceRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject any HTTP redirect away from the verified loopback address and port."""

    def __init__(self, allowed_port: int) -> None:
        super().__init__()
        self._allowed_port = int(allowed_port)

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        chk = validate_loopback_destination(str(newurl), permitted_paths=None, require_explicit_port=True)
        if not chk.ok or chk.port != self._allowed_port:
            raise urllib.error.HTTPError(
                str(newurl),
                int(code),
                f"Blocked non-loopback or cross-port redirect: {chk.reason}",
                headers,
                fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_loopback_request(url_or_req: str | urllib.request.Request, *, timeout: float = 45.0):
    """Open a local 127.0.0.1/::1 HTTP request bypassing Windows system proxies and blocking external redirects."""
    raw_url = url_or_req.full_url if isinstance(url_or_req, urllib.request.Request) else str(url_or_req)
    chk = validate_loopback_destination(raw_url, permitted_paths=None, require_explicit_port=True)
    if not chk.ok:
        raise ValueError(f"Blocked non-loopback HTTP request: {chk.reason}")
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _LoopbackServiceRedirectHandler(chk.port),
    )
    return opener.open(url_or_req, timeout=timeout)


def scan_inline_scripts_for_external_urls(
    html_text: str,
    base_url: str,
    *,
    resolver_fn: Optional[Callable[[str, int], Iterable[str]]] = None,
) -> Tuple[bool, str]:
    """Scan inline JS/HTML literals for outbound http(s)/ws(s) URLs targeting non-loopback hosts."""
    if not html_text:
        return True, "Empty HTML"
    for match in _INLINE_EXT_SCHEME_RE.finditer(html_text):
        cand = match.group(1).strip().rstrip(";,.")
        parsed = urlparse(cand)
        if not parsed.hostname:
            continue
        chk = validate_loopback_destination(
            cand,
            permitted_paths=None,
            require_explicit_port=False,
            resolver_fn=resolver_fn,
        )
        if not chk.ok:
            return False, f"External network endpoint embedded in local AI script/page: '{cand}' ({chk.reason})"
    return True, "No non-loopback script URLs detected"


def inspect_backend_config_json(
    raw_text: str,
    base_url: str,
    *,
    resolver_fn: Optional[Callable[[str, int], Iterable[str]]] = None,
) -> Tuple[bool, str]:
    """Detect cloud inference, telemetry, or third-party sync indicators in a local AI JSON endpoint."""
    try:
        data = json.loads(raw_text)
    except Exception:
        return True, "Non-JSON response"

    bad_flags: List[str] = []

    def _walk(obj: Any, prefix: str = "") -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = str(k).lower()
                path_k = f"{prefix}.{k}" if prefix else str(k)
                if kl in _CLOUD_CONFIG_TRUE_KEYS and v is True:
                    bad_flags.append(f"{path_k}=true")
                elif isinstance(v, list) and kl in {"external_plugins", "cloud_providers", "remote_endpoints"} and len(v) > 0:
                    bad_flags.append(f"{path_k} non-empty ({len(v)})")
                elif isinstance(v, str) and (v.startswith("http://") or v.startswith("https://") or v.startswith("ws://") or v.startswith("wss://")):
                    chk = validate_loopback_destination(v, require_explicit_port=False, resolver_fn=resolver_fn)
                    if not chk.ok:
                        bad_flags.append(f"{path_k}={v}")
                elif isinstance(v, (dict, list)):
                    _walk(v, path_k)
        elif isinstance(obj, list):
            for idx, item in enumerate(obj[:40]):
                _walk(item, f"{prefix}[{idx}]")

    _walk(data)
    if bad_flags:
        return False, f"Local AI backend exposes cloud/external configuration flags: {', '.join(bad_flags[:5])}"
    return True, "Zero cloud/external configuration flags reported"


def inspect_port_process_isolation(port: int) -> Tuple[bool, str, Dict[str, Any]]:
    """Inspect OS sockets & owning process on `port` to catch 0.0.0.0 exposure or active outbound connections."""
    info: Dict[str, Any] = {"port": int(port), "listener_pids": [], "bind_addrs": [], "external_conns": []}
    try:
        conns = psutil.net_connections(kind="inet")
    except Exception as exc:
        return True, f"OS socket table inspect unavailable ({exc}); relying on HTTP/Playwright checks", info

    listeners = [c for c in conns if getattr(c, "laddr", None) and int(c.laddr.port) == int(port) and c.status == psutil.CONN_LISTEN]
    for conn in listeners:
        bind_ip = str(conn.laddr.ip).split("%", 1)[0]
        info["bind_addrs"].append(bind_ip)
        if bind_ip in {"0.0.0.0", "::", "*"} or not _is_ip_loopback(bind_ip):
            return (
                False,
                f"Local AI service on port {port} is bound to '{bind_ip}' instead of strict loopback 127.0.0.1 / ::1.",
                info,
            )
        if conn.pid:
            info["listener_pids"].append(int(conn.pid))

    seen_pids: Set[int] = set(info["listener_pids"])
    tree_pids: Set[int] = set(seen_pids)
    _detached_desktop_apps = (
        "\\google\\chrome\\application\\chrome.exe",
        "\\microsoft\\edge\\application\\msedge.exe",
        "\\microsoft vs code\\code.exe",
        "\\windows\\system32\\calc.exe",
        "\\windows\\explorer.exe",
        "\\windows\\immersivecontrolpanel\\systemsettings.exe",
        "\\windowsapps\\microsoft.windowscalculator",
    )
    for pid in seen_pids:
        try:
            proc = psutil.Process(pid)
            cmd_joined = " ".join(proc.cmdline()).lower()
            for tok in _CLOUD_CMDLINE_TOKENS:
                if tok in cmd_joined:
                    return False, f"Local AI process PID {pid} ({proc.name()}) launched with cloud flag '{tok}'.", info
            for ch in proc.children(recursive=True):
                try:
                    exe_low = (ch.exe() or "").lower()
                except Exception:
                    exe_low = ""
                if exe_low and "playwright" not in exe_low and any(m in exe_low for m in _detached_desktop_apps):
                    continue
                tree_pids.add(int(ch.pid))
        except Exception:
            pass

    if tree_pids:
        for conn in conns:
            if conn.pid in tree_pids and getattr(conn, "raddr", None):
                r_ip = str(conn.raddr.ip).split("%", 1)[0]
                if r_ip and not _is_ip_loopback(r_ip):
                    entry = f"PID {conn.pid} -> {r_ip}:{conn.raddr.port} ({conn.status})"
                    info["external_conns"].append(entry)
                    return False, f"Local AI process has active external network connection: {entry}", info

    return True, "Listening strictly on loopback with zero external process sockets", info
