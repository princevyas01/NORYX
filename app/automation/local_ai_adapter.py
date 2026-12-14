"""Isolated localhost-only AI integration, offline probe, and verified upload executor (Phase 9)."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple
import urllib.error
import urllib.request
import uuid

from app.core.configuration import LocalAiDestination
from app.security.network_guard import (
    LoopbackCheckResult,
    inspect_backend_config_json,
    inspect_port_process_isolation,
    is_request_allowed_for_destination,
    open_loopback_request,
    scan_html_for_external_dependencies,
    scan_inline_scripts_for_external_urls,
    validate_loopback_destination,
)
from app.security.policy_engine import PermissionRequest, PolicyEngine, is_sensitive_path


@dataclass(frozen=True)
class StagedUploadSpec:
    """Explicit metadata shown on-screen before any local upload can execute."""

    document_name: str
    full_path: str
    size_bytes: int
    size_label: str
    file_type: str
    sha256_prefix: str
    destination_id: str
    destination_name: str
    destination_url: str
    mode: str
    offline_verified: bool

    def to_dict(self) -> Dict[str, object]:
        return {
            "document_name": self.document_name,
            "full_path": self.full_path,
            "size_bytes": self.size_bytes,
            "size_label": self.size_label,
            "file_type": self.file_type,
            "sha256_prefix": self.sha256_prefix,
            "destination_id": self.destination_id,
            "destination_name": self.destination_name,
            "destination_url": self.destination_url,
            "mode": self.mode,
            "offline_verified": self.offline_verified,
        }


@dataclass(frozen=True)
class OfflineProbeResult:
    """Result of probing a registered loopback endpoint for external dependencies/redirects."""

    ok: bool
    offline_safe: bool
    reachable: bool
    reason: str
    status_code: int = 0
    external_refs_found: List[str] = field(default_factory=list)
    latency_ms: float = 0.0


@dataclass(frozen=True)
class LocalUploadResult:
    """Verified outcome of opening or uploading a file to a local AI destination."""

    ok: bool
    action: str
    message: str
    detail: str
    receipt_proof: str = ""
    blocked_requests: List[str] = field(default_factory=list)
    cancelled: bool = False
    policy_blocked: bool = False
    timed_out: bool = False
    missing_destination: bool = False
    opened_url: str = ""
    latency_ms: float = 0.0


def _format_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024.0:.1f} KB"
    return f"{size_bytes / (1024.0 * 1024.0):.2f} MB"


def _compute_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


class _StrictLoopbackRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP redirects to any host/port/path outside the registered loopback destination."""

    def __init__(
        self,
        allowed_ips: Set[str],
        allowed_port: int,
        permitted_paths: List[str],
        blocked_log: List[str],
        resolver_fn: Optional[Callable[[str, int], List[str]]] = None,
    ) -> None:
        super().__init__()
        self._allowed_ips = set(allowed_ips)
        self._allowed_port = int(allowed_port)
        self._permitted_paths = list(permitted_paths)
        self._blocked_log = blocked_log
        self._resolver_fn = resolver_fn

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        allowed, reason = is_request_allowed_for_destination(
            str(newurl),
            self._allowed_ips,
            self._allowed_port,
            self._permitted_paths,
            resolver_fn=self._resolver_fn,
        )
        if not allowed:
            entry = f"REDIRECT {code} -> {newurl} ({reason})"
            self._blocked_log.append(entry)
            raise urllib.error.HTTPError(
                str(newurl),
                int(code),
                f"Blocked redirect outside verified loopback destination: {reason}",
                headers,
                fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_loopback_opener(
    allowed_ips: Set[str],
    allowed_port: int,
    permitted_paths: List[str],
    blocked_log: List[str],
    resolver_fn: Optional[Callable[[str, int], List[str]]] = None,
) -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _StrictLoopbackRedirectHandler(
            allowed_ips=allowed_ips,
            allowed_port=allowed_port,
            permitted_paths=permitted_paths,
            blocked_log=blocked_log,
            resolver_fn=resolver_fn,
        ),
    )


def find_cached_chromium_executable() -> Optional[str]:
    """Locate NORYX's existing Playwright Chromium binary without launching user Chrome."""
    env_path = os.environ.get("NORYX_CHROMIUM_PATH", "").strip()
    if env_path and Path(env_path).is_file():
        return env_path

    pw_root = Path.home() / "AppData" / "Local" / "ms-playwright"
    if pw_root.is_dir():
        for exe in sorted(pw_root.glob("chromium-*/chrome-win/chrome.exe"), reverse=True):
            if exe.is_file():
                return str(exe)
    return None


def build_staged_upload_spec(file_path: str, dest: LocalAiDestination) -> StagedUploadSpec:
    """Build exact file and destination summary required before on-screen confirmation."""
    resolved = Path(os.path.expandvars(file_path)).resolve(strict=False)
    size_bytes = resolved.stat().st_size if resolved.is_file() else 0
    sha_hex = _compute_file_sha256(resolved) if resolved.is_file() else ""
    suffix = resolved.suffix.upper().lstrip(".") or "FILE"
    upload_path = dest.upload_path if dest.upload_path.startswith("/") else f"/{dest.upload_path}"
    target_url = dest.base_url.rstrip("/") + upload_path
    chk = validate_loopback_destination(target_url, dest.permitted_paths, require_explicit_port=True)
    display_url = chk.normalized_url if chk.ok else target_url
    return StagedUploadSpec(
        document_name=resolved.name,
        full_path=str(resolved),
        size_bytes=size_bytes,
        size_label=_format_size(size_bytes),
        file_type=f"{suffix} Document",
        sha256_prefix=sha_hex[:12],
        destination_id=dest.id,
        destination_name=dest.name,
        destination_url=display_url,
        mode=dest.mode,
        offline_verified=bool(dest.offline_verified and dest.no_cloud_plugins and dest.no_external_sync),
    )


def probe_destination_offline_safety(
    dest: LocalAiDestination,
    *,
    resolver_fn: Optional[Callable[[str, int], List[str]]] = None,
    timeout_s: float = 3.0,
) -> OfflineProbeResult:
    """Verify destination resolves strictly to loopback and serves zero external dependencies or redirects."""
    t0 = time.perf_counter()
    chk: LoopbackCheckResult = validate_loopback_destination(
        dest.base_url,
        dest.permitted_paths,
        require_explicit_port=True,
        resolver_fn=resolver_fn,
    )
    if not chk.ok:
        return OfflineProbeResult(
            ok=False,
            offline_safe=False,
            reachable=False,
            reason=chk.reason,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    blocked_log: List[str] = []
    opener = _build_loopback_opener(
        set(chk.resolved_ips),
        chk.port,
        list(dest.permitted_paths),
        blocked_log,
        resolver_fn=resolver_fn,
    )
    req = urllib.request.Request(chk.normalized_url, method="GET")
    try:
        with opener.open(req, timeout=timeout_s) as resp:
            status = int(getattr(resp, "status", 200))
            final_url = str(resp.geturl() or chk.normalized_url)
            allowed_final, final_reason = is_request_allowed_for_destination(
                final_url,
                set(chk.resolved_ips),
                chk.port,
                list(dest.permitted_paths),
                resolver_fn=resolver_fn,
            )
            if not allowed_final:
                return OfflineProbeResult(
                    ok=False,
                    offline_safe=False,
                    reachable=True,
                    reason=f"Blocked post-navigation URL '{final_url}': {final_reason}",
                    status_code=status,
                    external_refs_found=[final_url],
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            content_type = str(resp.headers.get("Content-Type", "")).lower()
            raw_bytes = resp.read(256 * 1024)
            if "html" in content_type or b"<html" in raw_bytes[:512].lower():
                html_text = raw_bytes.decode("utf-8", errors="replace")
                safe_html, html_reason = scan_html_for_external_dependencies(
                    html_text,
                    chk.normalized_url,
                    resolver_fn=resolver_fn,
                )
                if not safe_html:
                    return OfflineProbeResult(
                        ok=False,
                        offline_safe=False,
                        reachable=True,
                        reason=html_reason,
                        status_code=status,
                        external_refs_found=[html_reason],
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    )
                safe_js, js_reason = scan_inline_scripts_for_external_urls(
                    html_text,
                    chk.normalized_url,
                    resolver_fn=resolver_fn,
                )
                if not safe_js:
                    return OfflineProbeResult(
                        ok=False,
                        offline_safe=False,
                        reachable=True,
                        reason=js_reason,
                        status_code=status,
                        external_refs_found=[js_reason],
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    )

            # Live OS socket/listener/process-tree check on target port
            iso_ok, iso_reason, _iso_info = inspect_port_process_isolation(chk.port)
            if not iso_ok:
                return OfflineProbeResult(
                    ok=False,
                    offline_safe=False,
                    reachable=True,
                    reason=iso_reason,
                    status_code=status,
                    external_refs_found=[iso_reason],
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )

            # Inspect optional backend config/health metadata endpoints for cloud plugins/sync/telemetry flags
            host_fmt = f"[{chk.host}]" if ":" in chk.host else chk.host
            scheme = "https" if chk.normalized_url.startswith("https://") else "http"
            for meta_ep in ("/api/config", "/health", "/openapi.json"):
                meta_url = f"{scheme}://{host_fmt}:{chk.port}{meta_ep}"
                try:
                    with open_loopback_request(meta_url, timeout=1.2) as mresp:
                        mraw = mresp.read(128 * 1024).decode("utf-8", errors="replace")
                        cfg_ok, cfg_reason = inspect_backend_config_json(
                            mraw,
                            chk.normalized_url,
                            resolver_fn=resolver_fn,
                        )
                        if not cfg_ok:
                            return OfflineProbeResult(
                                ok=False,
                                offline_safe=False,
                                reachable=True,
                                reason=cfg_reason,
                                status_code=status,
                                external_refs_found=[cfg_reason],
                                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                            )
                except urllib.error.HTTPError:
                    pass
                except Exception:
                    pass

            return OfflineProbeResult(
                ok=True,
                offline_safe=True,
                reachable=True,
                reason=f"Verified offline loopback destination & isolated backend ({chk.normalized_url}, HTTP {status}).",
                status_code=status,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
    except urllib.error.HTTPError as exc:
        if blocked_log:
            return OfflineProbeResult(
                ok=False,
                offline_safe=False,
                reachable=True,
                reason=blocked_log[0],
                status_code=int(exc.code),
                external_refs_found=list(blocked_log),
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
        return OfflineProbeResult(
            ok=False,
            offline_safe=False,
            reachable=True,
            reason=f"Loopback service returned HTTP {exc.code}: {exc.reason}",
            status_code=int(exc.code),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
    except Exception as exc:
        return OfflineProbeResult(
            ok=False,
            offline_safe=False,
            reachable=False,
            reason=f"Unverified — service unreachable at {chk.normalized_url}; offline isolation cannot be confirmed ({exc})",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )


def open_local_ai_interface(
    dest: LocalAiDestination,
    policy: PolicyEngine,
    *,
    origin: str = "authenticated_owner",
    raw_utterance: str = "",
    cancel_event: Optional[threading.Event] = None,
    headless: bool = False,
    resolver_fn: Optional[Callable[[str, int], List[str]]] = None,
    url_opener: Optional[Callable[[str], None]] = None,
) -> LocalUploadResult:
    """Authorize, offline-probe, and open a verified local AI interface in an isolated window."""
    t0 = time.perf_counter()
    dec = policy.authorize(
        PermissionRequest(
            action="OPEN_LOCAL_AI",
            target=dest.id,
            raw_utterance=raw_utterance,
            origin=origin,
        )
    )
    if not dec.allowed:
        return LocalUploadResult(
            ok=False,
            action="OPEN_LOCAL_AI",
            message=dec.reason,
            detail=dec.reason,
            policy_blocked=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    if cancel_event is not None and cancel_event.is_set():
        return LocalUploadResult(
            ok=False,
            action="OPEN_LOCAL_AI",
            message="Opening the local AI interface was cancelled.",
            detail="Cancelled",
            cancelled=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    probe = probe_destination_offline_safety(dest, resolver_fn=resolver_fn)
    if not probe.reachable:
        return LocalUploadResult(
            ok=False,
            action="OPEN_LOCAL_AI",
            message=f"{dest.name} isn't running or reachable at {dest.base_url}.",
            detail=probe.reason,
            missing_destination=True,
            latency_ms=probe.latency_ms,
        )
    if not probe.offline_safe:
        return LocalUploadResult(
            ok=False,
            action="OPEN_LOCAL_AI",
            message=f"{dest.name} was blocked because it references an external host or redirect.",
            detail=probe.reason,
            policy_blocked=True,
            blocked_requests=list(probe.external_refs_found),
            latency_ms=probe.latency_ms,
        )

    chk = validate_loopback_destination(dest.base_url, dest.permitted_paths, require_explicit_port=True, resolver_fn=resolver_fn)
    target_url = chk.normalized_url

    if headless:
        blocked: List[str] = []
        ok_dom, dom_msg, _, _ = _playwright_verify_or_upload(
            target_url=target_url,
            allowed_ips=set(chk.resolved_ips),
            allowed_port=chk.port,
            permitted_paths=list(dest.permitted_paths),
            blocked_log=blocked,
            cancel_event=cancel_event,
            headless=True,
            resolver_fn=resolver_fn,
            upload_file=None,
            file_sha="",
            file_input_selector=dest.file_input_selector,
            submit_selector=dest.submit_selector,
            confirm_selector=dest.confirm_selector,
        )
        return LocalUploadResult(
            ok=ok_dom,
            action="OPEN_LOCAL_AI",
            message=f"{dest.name} verified and ready." if ok_dom else dom_msg,
            detail=dom_msg,
            blocked_requests=blocked,
            policy_blocked=bool(blocked) and not ok_dom,
            opened_url=target_url if ok_dom else "",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    if url_opener is not None:
        url_opener(target_url)
        return LocalUploadResult(
            ok=True,
            action="OPEN_LOCAL_AI",
            message=f"Opening {dest.name}.",
            detail=f"Opened isolated interface {target_url}",
            opened_url=target_url,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    chromium_exe = find_cached_chromium_executable() or shutil.which("msedge") or shutil.which("chrome")
    if chromium_exe and Path(chromium_exe).is_file():
        isolated_profile = Path(tempfile.mkdtemp(prefix="noryx_isolated_ai_"))
        cmd = [
            chromium_exe,
            f"--app={target_url}",
            f"--user-data-dir={isolated_profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-domain-reliability",
            "--dns-prefetch-disable",
            "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE localhost , EXCLUDE ::1",
            "--proxy-bypass-list=<-loopback>",
        ]
        subprocess.Popen(
            cmd,
            shell=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return LocalUploadResult(
            ok=True,
            action="OPEN_LOCAL_AI",
            message=f"Opening {dest.name}.",
            detail=f"Launched isolated loopback window for {target_url} (profile {isolated_profile.name})",
            opened_url=target_url,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    return LocalUploadResult(
        ok=False,
        action="OPEN_LOCAL_AI",
        message="No isolated local browser executable was available to open the AI window.",
        detail="Isolated Chromium binary missing",
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )


def execute_local_upload(
    file_path: str,
    dest: LocalAiDestination,
    policy: PolicyEngine,
    *,
    origin: str = "control_center",
    on_screen_confirmed: bool = False,
    raw_utterance: str = "",
    cancel_event: Optional[threading.Event] = None,
    headless: bool = True,
    resolver_fn: Optional[Callable[[str, int], List[str]]] = None,
) -> LocalUploadResult:
    """Execute a policy-approved, on-screen-confirmed upload to a verified local AI loopback endpoint."""
    t0 = time.perf_counter()
    decision = policy.authorize(
        PermissionRequest(
            action="LOCAL_AI_UPLOAD",
            target=dest.id,
            raw_utterance=raw_utterance,
            params={
                "on_screen_confirmed": bool(on_screen_confirmed),
                "file_path": file_path,
                "destination_id": dest.id,
            },
            origin=origin,
        )
    )
    if not decision.allowed:
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=decision.reason,
            detail=f"Blocked ({decision.category}): {decision.reason}",
            policy_blocked=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    if is_sensitive_path(file_path):
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message="Sensitive credential files cannot be uploaded.",
            detail="CREDENTIAL_ACCESS blocked",
            policy_blocked=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    resolved_file = Path(os.path.expandvars(file_path)).resolve(strict=False)
    if not resolved_file.is_file():
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=f"Selected file '{resolved_file.name}' no longer exists.",
            detail=f"Missing file: {resolved_file}",
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    if cancel_event is not None and cancel_event.is_set():
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message="Upload cancelled before transfer began.",
            detail="Cancelled before start",
            cancelled=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    upload_path = dest.upload_path if dest.upload_path.startswith("/") else f"/{dest.upload_path}"
    full_url = dest.base_url.rstrip("/") + upload_path
    chk = validate_loopback_destination(
        full_url,
        dest.permitted_paths,
        require_explicit_port=True,
        resolver_fn=resolver_fn,
    )
    if not chk.ok:
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=chk.reason,
            detail=chk.reason,
            policy_blocked=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    iso_ok, iso_reason, _iso_info = inspect_port_process_isolation(chk.port)
    if not iso_ok:
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=iso_reason,
            detail=iso_reason,
            policy_blocked=True,
            blocked_requests=[iso_reason],
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    file_sha = _compute_file_sha256(resolved_file)

    if dest.mode == "local_api":
        return _execute_local_api_upload(
            resolved_file=resolved_file,
            file_sha=file_sha,
            dest=dest,
            chk=chk,
            cancel_event=cancel_event,
            resolver_fn=resolver_fn,
            t0=t0,
        )

    blocked_log: List[str] = []
    ok_dom, detail_msg, receipt_text, flags = _playwright_verify_or_upload(
        target_url=chk.normalized_url,
        allowed_ips=set(chk.resolved_ips),
        allowed_port=chk.port,
        permitted_paths=list(dest.permitted_paths),
        blocked_log=blocked_log,
        cancel_event=cancel_event,
        headless=headless,
        resolver_fn=resolver_fn,
        upload_file=resolved_file,
        file_sha=file_sha,
        file_input_selector=dest.file_input_selector,
        submit_selector=dest.submit_selector,
        confirm_selector=dest.confirm_selector,
    )
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    if flags.get("cancelled"):
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message="The local upload was cancelled.",
            detail=detail_msg,
            blocked_requests=blocked_log,
            cancelled=True,
            latency_ms=elapsed_ms,
        )
    if flags.get("missing_destination"):
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=f"{dest.name} isn't running or reachable at {chk.normalized_url}.",
            detail=detail_msg,
            blocked_requests=blocked_log,
            missing_destination=True,
            latency_ms=elapsed_ms,
        )
    if flags.get("policy_blocked"):
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=detail_msg,
            detail=detail_msg,
            blocked_requests=blocked_log,
            policy_blocked=True,
            latency_ms=elapsed_ms,
        )
    if flags.get("timed_out"):
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=f"Timed out waiting for {dest.name} to confirm the upload.",
            detail=detail_msg,
            blocked_requests=blocked_log,
            timed_out=True,
            latency_ms=elapsed_ms,
        )
    if not ok_dom:
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=f"Upload could not be confirmed by {dest.name}.",
            detail=detail_msg,
            receipt_proof=receipt_text,
            blocked_requests=blocked_log,
            latency_ms=elapsed_ms,
        )

    return LocalUploadResult(
        ok=True,
        action="LOCAL_AI_UPLOAD",
        message=f"Uploaded {resolved_file.name} to {dest.name}. Receipt verified.",
        detail=f"{dest.name} confirmed receipt of {resolved_file.name}: {receipt_text}",
        receipt_proof=receipt_text,
        blocked_requests=blocked_log,
        opened_url=chk.normalized_url,
        latency_ms=elapsed_ms,
    )


def _execute_local_api_upload(
    *,
    resolved_file: Path,
    file_sha: str,
    dest: LocalAiDestination,
    chk: LoopbackCheckResult,
    cancel_event: Optional[threading.Event],
    resolver_fn: Optional[Callable[[str, int], List[str]]],
    t0: float,
) -> LocalUploadResult:
    boundary = f"----NoryxBoundary{uuid.uuid4().hex}"
    mime_type = mimetypes.guess_type(resolved_file.name)[0] or "application/octet-stream"
    file_bytes = resolved_file.read_bytes()
    if cancel_event is not None and cancel_event.is_set():
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message="The local upload was cancelled.",
            detail="Cancelled prior to HTTP POST",
            cancelled=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{resolved_file.name}"\r\n'
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

    blocked_log: List[str] = []
    opener = _build_loopback_opener(
        set(chk.resolved_ips),
        chk.port,
        list(dest.permitted_paths),
        blocked_log,
        resolver_fn=resolver_fn,
    )
    req = urllib.request.Request(
        chk.normalized_url,
        data=body,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
    )
    try:
        with opener.open(req, timeout=8.0) as resp:
            status = int(getattr(resp, "status", 200))
            raw_text = resp.read(65536).decode("utf-8", errors="replace")
            if status not in {200, 201, 202}:
                return LocalUploadResult(
                    ok=False,
                    action="LOCAL_AI_UPLOAD",
                    message=f"{dest.name} rejected the upload (HTTP {status}).",
                    detail=raw_text[:200],
                    blocked_requests=blocked_log,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            if not _verify_api_receipt(raw_text, resolved_file.name, file_sha):
                return LocalUploadResult(
                    ok=False,
                    action="LOCAL_AI_UPLOAD",
                    message=f"Upload receipt from {dest.name} could not be confirmed.",
                    detail=f"Unverified API response: {raw_text[:200]}",
                    receipt_proof=raw_text[:200],
                    blocked_requests=blocked_log,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            return LocalUploadResult(
                ok=True,
                action="LOCAL_AI_UPLOAD",
                message=f"Uploaded {resolved_file.name} to {dest.name}. Receipt verified.",
                detail=f"API receipt verified ({resolved_file.name}, sha256:{file_sha[:12]}...)",
                receipt_proof=raw_text.strip(),
                blocked_requests=blocked_log,
                opened_url=chk.normalized_url,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
    except urllib.error.HTTPError as exc:
        if blocked_log:
            return LocalUploadResult(
                ok=False,
                action="LOCAL_AI_UPLOAD",
                message=f"Blocked external redirect during upload to {dest.name}.",
                detail=blocked_log[0],
                blocked_requests=blocked_log,
                policy_blocked=True,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=f"{dest.name} returned HTTP {exc.code}.",
            detail=str(exc),
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
    except Exception as exc:
        return LocalUploadResult(
            ok=False,
            action="LOCAL_AI_UPLOAD",
            message=f"{dest.name} isn't reachable at {chk.normalized_url}.",
            detail=str(exc),
            missing_destination=True,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )


def _verify_api_receipt(raw_text: str, filename: str, file_sha: str) -> bool:
    """Require concrete acceptance + filename/digest match from a local API response."""
    low = (raw_text or "").lower()
    if filename.lower() not in low and file_sha[:12].lower() not in low:
        return False
    try:
        payload = json.loads(raw_text)
    except Exception:
        return "uploaded" in low or "received" in low or "accepted" in low
    if isinstance(payload, dict):
        if payload.get("ok") is False:
            return False
        status = str(payload.get("status", "")).lower()
        if status and status not in {"ok", "uploaded", "received", "accepted", "success"}:
            return False
        resp_sha = str(payload.get("sha256", "")).lower()
        if resp_sha and not file_sha.lower().startswith(resp_sha) and not resp_sha.startswith(file_sha[:12].lower()):
            return False
        resp_name = str(payload.get("filename", payload.get("name", ""))).lower()
        if resp_name and resp_name != filename.lower():
            return False
        return bool(payload.get("ok") is True or status in {"ok", "uploaded", "received", "accepted", "success"})
    return False


def _verify_dom_receipt(receipt_text: str, filename: str, file_sha: str) -> bool:
    """Verify DOM confirmation element genuinely proves acceptance of the chosen document."""
    clean = (receipt_text or "").strip()
    if not clean:
        return False
    low = clean.lower()
    if any(bad in low for bad in ("failed", "rejected", "error uploading", "not received")):
        return False
    has_marker = any(tok in low for tok in ("uploaded", "received", "accepted", "verified", "complete"))
    has_identity = (filename.lower() in low) or (file_sha[:8].lower() in low)
    return bool(has_marker and has_identity)


def _playwright_verify_or_upload(
    *,
    target_url: str,
    allowed_ips: Set[str],
    allowed_port: int,
    permitted_paths: List[str],
    blocked_log: List[str],
    cancel_event: Optional[threading.Event],
    headless: bool,
    resolver_fn: Optional[Callable[[str, int], List[str]]],
    upload_file: Optional[Path],
    file_sha: str,
    file_input_selector: str,
    submit_selector: str,
    confirm_selector: str,
) -> Tuple[bool, str, str, Dict[str, bool]]:
    """Run an isolated ephemeral Playwright context with default-deny network enforcement."""
    flags: Dict[str, bool] = {}
    try:
        from playwright.sync_api import TimeoutError as PwTimeoutError, sync_playwright
    except Exception as exc:
        return False, f"Playwright is unavailable: {exc}", "", flags

    exe_path = find_cached_chromium_executable()
    launch_kwargs: Dict[str, object] = {
        "headless": bool(headless),
        "args": [
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-domain-reliability",
            "--dns-prefetch-disable",
            "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1 , EXCLUDE localhost , EXCLUDE ::1",
            "--proxy-bypass-list=<-loopback>",
        ],
    }
    if exe_path:
        launch_kwargs["executable_path"] = exe_path

    def _cancelled() -> bool:
        return bool(cancel_event is not None and cancel_event.is_set())

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(**launch_kwargs)
            context = browser.new_context(
                accept_downloads=False,
                bypass_csp=False,
                ignore_https_errors=False,
            )
            page = context.new_page()

            def _route_handler(route) -> None:  # noqa: ANN001
                req = route.request
                req_url = str(req.url)
                allowed, reason = is_request_allowed_for_destination(
                    req_url,
                    allowed_ips,
                    allowed_port,
                    permitted_paths,
                    resolver_fn=resolver_fn,
                )
                if not allowed:
                    blocked_log.append(f"{req.method} {req_url} ({reason})")
                    try:
                        route.abort("blockedbyclient")
                    except Exception:
                        pass
                    return
                try:
                    route.continue_()
                except Exception:
                    pass

            def _on_response(resp) -> None:  # noqa: ANN001
                try:
                    status = int(resp.status)
                    if 300 <= status < 400:
                        loc = resp.headers.get("location", "")
                        if loc:
                            allowed, reason = is_request_allowed_for_destination(
                                str(loc),
                                allowed_ips,
                                allowed_port,
                                permitted_paths,
                                resolver_fn=resolver_fn,
                            )
                            if not allowed:
                                blocked_log.append(f"HTTP {status} Location -> {loc} ({reason})")
                except Exception:
                    pass

            def _ws_route_handler(ws) -> None:  # noqa: ANN001
                ws_url = str(ws.url)
                allowed, reason = is_request_allowed_for_destination(
                    ws_url,
                    allowed_ips,
                    allowed_port,
                    permitted_paths,
                    resolver_fn=resolver_fn,
                )
                if not allowed:
                    blocked_log.append(f"WS {ws_url} ({reason})")
                    try:
                        ws.close(code=1008, reason="Blocked external WebSocket")
                    except Exception:
                        pass
                    return
                try:
                    ws.connect_to_server()
                except Exception:
                    pass

            context.route("**/*", _route_handler)
            context.route_web_socket("**/*", _ws_route_handler)
            page.on("response", _on_response)

            try:
                if _cancelled():
                    flags["cancelled"] = True
                    return False, "Cancelled prior to navigation", "", flags

                try:
                    page.goto(target_url, wait_until="domcontentloaded", timeout=8000)
                except PwTimeoutError:
                    flags["timed_out"] = True
                    return False, f"Timed out loading {target_url}", "", flags
                except Exception as exc:
                    err_s = str(exc)
                    if blocked_log or "ERR_BLOCKED_BY_CLIENT" in err_s:
                        flags["policy_blocked"] = True
                        reason = blocked_log[0] if blocked_log else err_s
                        return False, f"Blocked external request or redirect: {reason}", "", flags
                    flags["missing_destination"] = True
                    return False, f"Could not connect to {target_url}: {err_s}", "", flags

                # Allow asynchronous initial scripts on page to trigger & hit route guard cleanly
                page.wait_for_timeout(150)

                if _cancelled():
                    flags["cancelled"] = True
                    return False, "Cancelled after page load", "", flags

                allowed_now, nav_reason = is_request_allowed_for_destination(
                    page.url,
                    allowed_ips,
                    allowed_port,
                    permitted_paths,
                    resolver_fn=resolver_fn,
                )
                if not allowed_now:
                    blocked_log.append(f"NAVIGATION {page.url} ({nav_reason})")
                    flags["policy_blocked"] = True
                    return False, f"Blocked off-loopback navigation to {page.url}", "", flags

                html_ok, html_reason = scan_html_for_external_dependencies(
                    page.content(),
                    target_url,
                    resolver_fn=resolver_fn,
                )
                if not html_ok:
                    blocked_log.append(html_reason)
                    flags["policy_blocked"] = True
                    return False, html_reason, "", flags

                # Detect login or CAPTCHA/bot gate and never attempt bypass
                if (
                    page.locator("input[type='password']").count() > 0
                    or page.locator("iframe[src*='captcha'], [class*='recaptcha'], [class*='hcaptcha']").count() > 0
                ):
                    return (
                        False,
                        "Destination requires authentication or CAPTCHA verification; NORYX never bypasses access controls.",
                        "",
                        flags,
                    )

                if upload_file is None:
                    return True, f"Verified isolated page at {target_url}", "", flags

                file_input = page.locator(file_input_selector or "input[type='file']").first
                try:
                    file_input.wait_for(state="attached", timeout=5000)
                except PwTimeoutError:
                    flags["timed_out"] = True
                    return False, f"Upload file control '{file_input_selector}' not found on {target_url}.", "", flags

                if _cancelled():
                    flags["cancelled"] = True
                    return False, "Cancelled before attaching document", "", flags

                file_input.set_input_files(str(upload_file), timeout=5000)
                page.wait_for_timeout(80)

                if _cancelled():
                    flags["cancelled"] = True
                    return False, "Cancelled before submitting upload", "", flags

                if submit_selector:
                    submit_btn = page.locator(submit_selector).first
                    try:
                        submit_btn.wait_for(state="visible", timeout=5000)
                        submit_btn.click(timeout=5000)
                    except PwTimeoutError:
                        flags["timed_out"] = True
                        return False, f"Submit button '{submit_selector}' was unavailable.", "", flags

                # Wait briefly in cancellable slices for the confirm selector to show receipt proof
                deadline = time.monotonic() + 8.0
                receipt_text = ""
                confirm_loc = page.locator(confirm_selector or "#upload-status").first
                while time.monotonic() < deadline:
                    if _cancelled():
                        flags["cancelled"] = True
                        return False, "Upload cancelled while awaiting confirmation", "", flags
                    try:
                        if confirm_loc.count() > 0 and confirm_loc.is_visible():
                            candidate = (confirm_loc.inner_text(timeout=500) or "").strip()
                            if candidate and _verify_dom_receipt(candidate, upload_file.name, file_sha):
                                receipt_text = candidate
                                break
                            receipt_text = candidate
                    except Exception:
                        pass
                    page.wait_for_timeout(120)

                if not receipt_text or not _verify_dom_receipt(receipt_text, upload_file.name, file_sha):
                    return (
                        False,
                        f"Destination did not provide verified receipt matching {upload_file.name}. Observed: '{receipt_text}'",
                        receipt_text,
                        flags,
                    )
                return True, f"Verified DOM upload receipt: {receipt_text}", receipt_text, flags
            finally:
                try:
                    context.close()
                except Exception:
                    pass
                try:
                    browser.close()
                except Exception:
                    pass
    except Exception as exc:
        return False, f"Isolated browser error: {exc}", "", flags
