"""Central Phase 8 execution coordinator enforcing PolicyEngine + UIA/Win32 + read-only files."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from app.automation.app_adapters import (
    ApplicationAdapterRegistry,
    ApplicationSession,
    SessionRegistry,
    UiOperationRequest,
    identify_active_window_context,
    move_or_resize_active_window,
    open_settings_subpage,
    operate_active_ui_control,
    send_active_app_shortcut,
    type_into_active_window,
    validate_and_execute_ui_operation,
)
from app.automation.app_launcher import AppLaunchResult, launch_verified_application, match_registered_application
from app.automation.browser_operator import BrowserOperator
from app.automation.document_reader import create_safe_new_document, read_local_document
from app.automation.file_operations import (
    copy_local_item,
    create_local_folder,
    move_local_item,
    open_known_folder,
    open_selected_or_named_file,
    read_selected_explorer_items,
    rename_local_item,
)
from app.automation.file_search import FileMatchItem, FileSearchResult, open_local_target, search_local_files
from app.automation.local_ai_adapter import (
    StagedUploadSpec,
    build_staged_upload_spec,
    execute_local_upload,
    open_local_ai_interface,
)
from app.automation.window_controller import WindowActionResult, WindowController
from app.automation.math_engine import evaluate_spoken_math
from app.automation import system_control as sysctrl
from app.core.command_router import CommandRouteResult
from app.core.configuration import ApplicationEntry, ConfigManager, LocalAiDestination
from app.core.state_machine import SubActivity
from app.core.task_planner import build_task_plan, execute_task_plan
from app.security.policy_engine import PermissionRequest, PolicyEngine


@dataclass(frozen=True)
class ActionExecutionOutcome:
    """Verified outcome returned by background worker execution."""

    ok: bool
    action: str
    spoken_response: str
    detail: str
    waiting_for_user: bool = False
    cancelled: bool = False
    timed_out: bool = False
    policy_blocked: bool = False
    sub_activity: SubActivity = SubActivity.NONE
    choices: List[Dict[str, Any]] = field(default_factory=list)
    draft_text: str = ""
    evidence_kind: str = ""
    latency_ms: float = 0.0
    staged_upload: Optional[Dict[str, Any]] = None
    blocked_requests: List[str] = field(default_factory=list)
    receipt_proof: str = ""
    page_context: Optional[Dict[str, Any]] = None
    calc_value: str = ""


class ActionController:
    """Executes only PolicyEngine-authorized Windows actions with verified OS outcomes."""

    def __init__(
        self,
        config: ConfigManager,
        window_controller: Optional[WindowController] = None,
        policy_engine: Optional[PolicyEngine] = None,
        *,
        headless_browser: bool = False,
        external_browser_research_provider: Any = None,
    ) -> None:
        self._config = config
        self._headless_browser = bool(headless_browser)
        self.window_controller = window_controller or WindowController()
        self.policy = policy_engine or PolicyEngine(
            applications_provider=lambda: self._config.all_applications,
            search_roots_provider=lambda: self._config.search_roots,
            destinations_provider=lambda: self._config.registered_ai_destinations,
            external_browser_research_provider=external_browser_research_provider,
        )
        local_app = Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")))
        self.adapter_registry = ApplicationAdapterRegistry(local_app / "NORYX" / "app_profiles.json")
        self.sessions = SessionRegistry()
        self.browser_operator = BrowserOperator(
            window_controller=self.window_controller,
            headless=self._headless_browser,
            max_sources=int(self._config.defaults.get("browser", {}).get("max_sources", 3)),
        )
        self._lock = threading.RLock()
        self._pending_choices: List[FileMatchItem] = []
        self._pending_upload_dest_id: str = ""
        self._staged_upload: Optional[StagedUploadSpec] = None
        self._last_blocked_requests: List[str] = []
        self._last_receipt_proof: str = ""
        self._last_draft_text: str = ""
        self._last_calc_value: str = ""
        self._last_file_path: str = ""
        self._last_opened_app_id: str = ""
        self._active_browser_hwnd: int = 0
        self._pending_disambig_mode: str = "open"
        self._pending_fileop_target: str = ""
        self._last_app_refresh_mono: float = -999.0

    @property
    def pending_choices(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [asdict(item) for item in self._pending_choices]

    @property
    def has_pending_choices(self) -> bool:
        with self._lock:
            return len(self._pending_choices) > 0

    @property
    def staged_upload(self) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._staged_upload.to_dict() if self._staged_upload is not None else None

    @property
    def has_staged_upload(self) -> bool:
        with self._lock:
            return self._staged_upload is not None

    @property
    def last_blocked_requests(self) -> List[str]:
        with self._lock:
            return list(self._last_blocked_requests)

    @property
    def last_receipt_proof(self) -> str:
        with self._lock:
            return self._last_receipt_proof

    def get_active_app_context(self, *, prefer_last_opened: bool = True, max_controls: int = 36) -> Optional[Dict[str, Any]]:
        """Inspect real foreground external window (never stale context) for live LLM/UI mapping."""
        try:
            from app.automation.ui_inspector import inspect_window  # noqa: PLC0415

            fg = self.window_controller.get_foreground_info(include_own=False)
            win = fg
            is_fg = fg is not None
            if win is None and prefer_last_opened and self._last_opened_app_id:
                sess = self.sessions.get_by_app(self._last_opened_app_id)
                if sess is not None and sess.hwnd:
                    win = self.window_controller.resolve_target_window(hwnd=sess.hwnd)
                if win is None:
                    win = self.window_controller.resolve_target_window(title_query=self._last_opened_app_id)
            if win is None:
                win = self.window_controller.resolve_target_window(prefer_previous=True)
            if win is None:
                return None
            snap = inspect_window(win.hwnd, process_name=win.process_name, title=win.title, timeout_s=2.0, max_controls=120)
            app_key = win.process_name.lower().replace(".exe", "") or "active"
            prof = None
            try:
                if snap.ok:
                    prof = self.adapter_registry.record_inspection(app_key, win.title or win.process_name, snap)
            except Exception:
                pass
            sess = self.sessions.bind_window(
                app_key,
                hwnd=win.hwnd,
                pid=win.pid,
                window_title=win.title,
                display_name=win.title or win.process_name,
                executable_path=win.process_name,
                is_foreground=is_fg,
                snap=snap if snap.ok else None,
                profile=prof,
            )
            pool = snap.all_controls or snap.controls
            priority_types = {
                "Button", "MenuItem", "TabItem", "Edit", "Document", "ComboBox",
                "CheckBox", "RadioButton", "Slider", "ListItem", "TreeItem",
                "Hyperlink", "SplitButton",
            }
            ordered_pool = [c for c in pool if c.control_type in priority_types] + [
                c for c in pool if c.control_type not in priority_types
            ]
            limit_ctrl = max(max_controls, 48)
            ctrls = [
                {
                    "name": c.name,
                    "aid": c.automation_id,
                    "type": c.control_type,
                    "patterns": list(c.patterns),
                    "focused": c.has_focus,
                    "selected": c.is_selected,
                }
                for c in ordered_pool
                if c.is_enabled and c.control_type != "Text" and (c.name or c.automation_id)
            ][:limit_ctrl]
            return {
                "session_id": sess.session_id,
                "snapshot_id": snap.snapshot_id,
                "hwnd": win.hwnd,
                "pid": win.pid,
                "title": win.title,
                "process_name": win.process_name,
                "is_foreground": is_fg,
                "focused_name": snap.focused_name,
                "tabs": snap.tabs[:10],
                "menus": snap.menus[:12],
                "buttons": snap.buttons[:16],
                "text_fields": snap.text_fields[:8],
                "lists": snap.lists[:8],
                "tables": snap.tables[:8],
                "trees": snap.trees[:8],
                "dialogs": snap.dialogs[:5],
                "snap": snap,
                "controls": ctrls,
            }
        except Exception:
            return None

    def clear_pending_choices(self) -> None:
        with self._lock:
            self._pending_choices = []
            self._pending_upload_dest_id = ""
            self._pending_disambig_mode = "open"
            self._pending_fileop_target = ""

    def clear_staged_upload(self) -> None:
        with self._lock:
            self._staged_upload = None

    def _find_dest(self, dest_id: str) -> tuple[Optional[LocalAiDestination], str]:
        dests = self._config.registered_ai_destinations
        if not dests:
            return None, "No verified local AI application is registered. Add one under Local AI Integrations."
        clean = (dest_id or "").strip()
        if clean.startswith("__UNKNOWN_DEST__:"):
            unknown_name = clean.split(":", 1)[1]
            return None, f"No registered local AI destination matches '{unknown_name}'."
        if not clean:
            enabled = next((d for d in dests if d.enabled), None)
            chosen = enabled or dests[0]
            return chosen, ""
        low = clean.lower()
        found = next((d for d in dests if d.id.lower() == low or low in d.name.lower()), None)
        if found is None:
            return None, f"No registered local AI destination matches '{clean}'."
        return found, ""

    def set_external_browser_research_provider(self, provider: Any) -> None:
        self.policy._external_research_provider = provider  # noqa: SLF001

    @property
    def last_calc_value(self) -> str:
        with self._lock:
            return self._last_calc_value

    def _find_app(self, app_id: str, *, allow_refresh: bool = True) -> Optional[ApplicationEntry]:
        low = (app_id or "").strip().lower()
        apps = self._config.all_applications
        found = next((a for a in apps if a.id.lower() == low), None)
        if found is None and low:
            found = match_registered_application(app_id, apps)
        if found is None and low and allow_refresh:
            now = time.monotonic()
            if (now - self._last_app_refresh_mono) >= 60.0:
                self._last_app_refresh_mono = now
                # Refresh Start Menu + Store StartApps discovery cleanly when an app wasn't indexed yet
                from app.automation.app_launcher import refresh_start_apps_cache_sync  # noqa: PLC0415

                refresh_start_apps_cache_sync()
                refreshed = self._config.refresh_discovered_applications()
                found = next((a for a in refreshed if a.id.lower() == low), None)
                if found is None:
                    found = match_registered_application(app_id, refreshed)
        return found

    def execute_route(
        self,
        route: CommandRouteResult,
        raw_utterance: str,
        *,
        origin: str = "authenticated_owner",
        cancel_event: Optional[threading.Event] = None,
        on_progress: Optional[Callable[[str], None]] = None,
    ) -> ActionExecutionOutcome:
        """Authorize via central PolicyEngine and perform the validated local operation."""
        t0 = time.perf_counter()
        action = route.action.upper()

        decision = self.policy.authorize(
            PermissionRequest(
                action=action,
                target=route.target_id,
                raw_utterance=raw_utterance,
                origin=origin,
            )
        )
        if not decision.allowed:
            return ActionExecutionOutcome(
                ok=False,
                action="BLOCKED_POLICY",
                spoken_response=decision.reason,
                detail=f"Blocked ({decision.category}): {decision.reason}",
                policy_blocked=True,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "OPEN_APPLICATION":
            entry = self._find_app(route.target_id)
            if entry is None:
                return ActionExecutionOutcome(False, action, "I couldn't find that application in the local registry.", "Unregistered app")
            res: AppLaunchResult = launch_verified_application(
                entry,
                self.policy,
                self.window_controller,
                origin=origin,
                raw_utterance=raw_utterance,
                cancel_event=cancel_event,
            )
            if res.ok:
                with self._lock:
                    self._last_opened_app_id = entry.id.lower()
                    if entry.id.lower() in {"chrome", "edge", "google_chrome", "uwp:google_chrome"} and res.hwnd > 0:
                        self._active_browser_hwnd = int(res.hwnd)
                if res.hwnd > 0:
                    from app.automation.ui_inspector import inspect_window  # noqa: PLC0415

                    snap = inspect_window(res.hwnd, process_name=entry.resolved_target or entry.id, title=res.window_title, timeout_s=1.2)
                    prof = self.adapter_registry.record_inspection(entry.id, entry.display_name, snap) if snap.ok else None
                    self.sessions.bind_window(
                        entry.id,
                        hwnd=res.hwnd,
                        pid=res.pid,
                        window_title=res.window_title or res.display_name,
                        display_name=res.display_name,
                        executable_path=entry.resolved_target,
                        is_foreground=True,
                        snap=snap if snap.ok else None,
                        profile=prof,
                    )
            detail = f"{res.display_name} [{res.evidence_kind} pid={res.pid} hwnd={res.hwnd}]" if res.ok else res.message
            return ActionExecutionOutcome(
                ok=res.ok,
                action=action,
                spoken_response=res.message,
                detail=detail,
                cancelled=res.cancelled,
                evidence_kind=res.evidence_kind,
                latency_ms=res.latency_ms,
            )

        if action in {
            "SWITCH_WINDOW",
            "MINIMISE_WINDOW",
            "MAXIMISE_WINDOW",
            "RESTORE_WINDOW",
            "CLOSE_WINDOW",
            "SHOW_DESKTOP",
            "RETURN_PREVIOUS_WINDOW",
        }:
            return self._execute_window_action(
                action,
                route.target_id,
                secondary_target=route.secondary_target,
                cancel_event=cancel_event,
            )

        if action in {"FIND_FILES", "SHOW_RECENT_DOCUMENTS"}:
            fres: FileSearchResult = search_local_files(
                route.target_id or raw_utterance,
                self._config.search_roots,
                self.policy,
                known_folders=self._config.known_folders,
                origin=origin,
                cancel_event=cancel_event,
            )
            if fres.cancelled:
                self.clear_pending_choices()
                return ActionExecutionOutcome(False, action, fres.message, fres.message, cancelled=True, sub_activity=SubActivity.FILE_SEARCH, latency_ms=fres.latency_ms)
            with self._lock:
                self._pending_upload_dest_id = ""
                self._pending_choices = list(fres.matches) if fres.matches and not fres.opened_path else []
                waiting = fres.ok and len(self._pending_choices) > 0 and (fres.ambiguous or len(self._pending_choices) >= 1) and not fres.opened_path
                choices_dicts = [asdict(m) for m in self._pending_choices]
                if fres.opened_path:
                    self._last_file_path = fres.opened_path
                    if os.path.isdir(fres.opened_path):
                        self._last_opened_app_id = "explorer"
                elif len(fres.matches) == 1:
                    self._last_file_path = fres.matches[0].full_path
            detail = fres.opened_path or (f"{len(fres.matches)} match(es)" if fres.matches else fres.message)
            return ActionExecutionOutcome(
                ok=fres.ok,
                action=action,
                spoken_response=fres.message,
                detail=detail,
                waiting_for_user=waiting and fres.ambiguous,
                sub_activity=SubActivity.FILE_SEARCH,
                choices=choices_dicts,
                latency_ms=fres.latency_ms,
            )

        if action == "OPEN_LOCAL_AI":
            dest, dest_err = self._find_dest(route.target_id)
            if dest is None:
                return ActionExecutionOutcome(
                    False,
                    action,
                    dest_err,
                    dest_err,
                    sub_activity=SubActivity.LOCAL_UPLOAD,
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            ares = open_local_ai_interface(
                dest,
                self.policy,
                origin=origin,
                raw_utterance=raw_utterance,
                cancel_event=cancel_event,
                headless=self._headless_browser,
            )
            with self._lock:
                if ares.blocked_requests:
                    self._last_blocked_requests = list(ares.blocked_requests)
            return ActionExecutionOutcome(
                ok=ares.ok,
                action=action,
                spoken_response=ares.message,
                detail=ares.detail,
                cancelled=ares.cancelled,
                policy_blocked=ares.policy_blocked,
                sub_activity=SubActivity.LOCAL_UPLOAD,
                blocked_requests=list(ares.blocked_requests),
                latency_ms=ares.latency_ms,
            )

        if action == "STAGE_LOCAL_UPLOAD":
            dest, dest_err = self._find_dest(route.secondary_target)
            if dest is None:
                return ActionExecutionOutcome(False, action, dest_err, dest_err, sub_activity=SubActivity.LOCAL_UPLOAD)
            dest_dec = self.policy.authorize(
                PermissionRequest(action="OPEN_LOCAL_AI", target=dest.id, origin=origin)
            )
            if not dest_dec.allowed:
                return ActionExecutionOutcome(
                    False,
                    action,
                    dest_dec.reason,
                    dest_dec.reason,
                    policy_blocked=True,
                    sub_activity=SubActivity.LOCAL_UPLOAD,
                )

            file_query = (route.target_id or raw_utterance).strip()
            fres = search_local_files(
                file_query,
                self._config.search_roots,
                self.policy,
                known_folders=self._config.known_folders,
                origin=origin,
                cancel_event=cancel_event,
            )
            if fres.cancelled:
                self.clear_pending_choices()
                return ActionExecutionOutcome(
                    False, action, "Upload staging cancelled.", "Cancelled", cancelled=True, sub_activity=SubActivity.LOCAL_UPLOAD, latency_ms=fres.latency_ms
                )
            files_only = [m for m in fres.matches if not m.is_dir]
            if not files_only:
                msg = "I couldn't find a matching file to upload in your permitted local folders."
                return ActionExecutionOutcome(False, action, msg, fres.message, sub_activity=SubActivity.LOCAL_UPLOAD, latency_ms=fres.latency_ms)

            wants_latest = any(w in file_query.lower() for w in ("latest", "newest", "most recent"))
            if len(files_only) > 1 and not wants_latest:
                reindexed = [
                    FileMatchItem(i + 1, m.name, m.full_path, False, m.size_bytes, m.modified_ts, m.modified_label, m.score)
                    for i, m in enumerate(files_only)
                ]
                with self._lock:
                    self._pending_choices = reindexed
                    self._pending_upload_dest_id = dest.id
                    self._staged_upload = None
                opts = "; ".join(f"option {m.index}: {m.name}" for m in reindexed[:4])
                msg = f"I found {len(reindexed)} matching documents: {opts}. Which one would you like to upload to {dest.name}?"
                return ActionExecutionOutcome(
                    ok=True,
                    action=action,
                    spoken_response=msg,
                    detail=f"{len(reindexed)} file candidates for {dest.name}",
                    waiting_for_user=True,
                    sub_activity=SubActivity.FILE_SEARCH,
                    choices=[asdict(m) for m in reindexed],
                    latency_ms=fres.latency_ms,
                )

            chosen = files_only[0]
            spec = build_staged_upload_spec(chosen.full_path, dest)
            with self._lock:
                self._pending_choices = []
                self._pending_upload_dest_id = ""
                self._staged_upload = spec
            msg = f"Selected {spec.document_name} for {dest.name}. Confirm on screen to upload."
            return ActionExecutionOutcome(
                ok=True,
                action=action,
                spoken_response=msg,
                detail=f"Staged {spec.document_name} ({spec.size_label}) -> {spec.destination_url}",
                waiting_for_user=True,
                sub_activity=SubActivity.LOCAL_UPLOAD,
                staged_upload=spec.to_dict(),
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "CANCEL_UPLOAD":
            with self._lock:
                had_stage = self._staged_upload is not None or bool(self._pending_upload_dest_id)
                self._staged_upload = None
                self._pending_upload_dest_id = ""
                self._pending_choices = []
            msg = "Upload cancelled." if had_stage else "There is no active or staged upload to cancel."
            return ActionExecutionOutcome(
                ok=True,
                action=action,
                spoken_response=msg,
                detail=msg,
                cancelled=had_stage,
                sub_activity=SubActivity.LOCAL_UPLOAD,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "SHOW_SELECTED_DOCUMENT":
            with self._lock:
                spec = self._staged_upload
            if spec is None:
                return ActionExecutionOutcome(
                    False,
                    action,
                    "No document is currently selected for upload.",
                    "Nothing staged",
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            msg = f"Selected document: {spec.document_name}, {spec.size_label}, targeted for {spec.destination_name}."
            return ActionExecutionOutcome(
                ok=True,
                action=action,
                spoken_response=msg,
                detail=f"{spec.full_path} -> {spec.destination_url}",
                waiting_for_user=True,
                sub_activity=SubActivity.LOCAL_UPLOAD,
                staged_upload=spec.to_dict(),
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "SELECT_DISAMBIGUATION_OPTION":
            try:
                idx = int(route.target_id)
            except Exception:
                return ActionExecutionOutcome(False, action, "Please say an option number.", "Invalid option index")
            return self.open_disambiguation_choice(idx, origin=origin)

        if action == "PREPARE_EMAIL_DRAFT":
            clean_req = (raw_utterance or "").strip()
            draft = (
                "LOCAL EMAIL DRAFT (Offline Only — NORYX never sends emails)\n"
                f"Prompt: {clean_req}\n"
                "Subject: Follow-up\n\n"
                "Hello,\n\n"
                "[Write your message details here before copying manually.]\n\n"
                "Best regards,\n"
            )
            with self._lock:
                self._last_draft_text = draft
            return ActionExecutionOutcome(
                ok=True,
                action=action,
                spoken_response=route.spoken_response,
                detail="Local clipboard draft ready",
                draft_text=draft,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        # Safe deterministic local calculations (+ single-instance Calculator UIA entry + chained "that" memory)
        if action == "CALCULATE":
            if cancel_event is not None and cancel_event.is_set():
                return ActionExecutionOutcome(False, action, "Cancelled calculation.", "Cancelled", cancelled=True)
            low_u = (raw_utterance or "").lower()
            import psutil as _ps  # noqa: PLC0415

            calc_wins = [
                w
                for w in self.window_controller.enumerate_windows(exclude_own=True, timeout_s=1.0)
                if "calculator" in w.title.lower() or "calculator" in w.process_name.lower()
            ]
            calc_proc_running = any(
                (p.info.get("name") or "").lower() == "calculatorapp.exe"
                for p in _ps.process_iter(["name"])
            )
            wants_calc_app = bool(
                calc_wins
                or "calculator" in low_u
                or self._last_opened_app_id == "calculator"
            )
            if not calc_wins and calc_proc_running:
                # Existing Calculator process may still be materialising its HWND: wait briefly, NEVER spawn a duplicate!
                for _ in range(10):
                    time.sleep(0.12)
                    calc_wins = [
                        w
                        for w in self.window_controller.enumerate_windows(exclude_own=True, timeout_s=0.9)
                        if "calculator" in w.title.lower() or "calculator" in w.process_name.lower()
                    ]
                    if calc_wins:
                        break
            elif not calc_wins and not calc_proc_running and wants_calc_app:
                calc_entry = next((a for a in self._config.all_applications if a.id == "calculator" and a.available), None)
                if calc_entry is not None:
                    launch_verified_application(
                        calc_entry,
                        self.policy,
                        self.window_controller,
                        origin=origin,
                        raw_utterance=raw_utterance,
                        reuse_existing=True,
                        cancel_event=cancel_event,
                    )
                    for _ in range(12):
                        time.sleep(0.12)
                        calc_wins = [
                            w
                            for w in self.window_controller.enumerate_windows(exclude_own=True, timeout_s=0.9)
                            if "calculator" in w.title.lower() or "calculator" in w.process_name.lower()
                        ]
                        if calc_wins:
                            break
            prev_val = self.last_calc_value or None
            mres = evaluate_spoken_math(raw_utterance or route.target_id, self.window_controller, previous_value=prev_val)
            if mres.ok and mres.value_str:
                with self._lock:
                    self._last_calc_value = mres.value_str
            return ActionExecutionOutcome(
                mres.ok,
                "CALCULATE",
                mres.spoken_response,
                f"expr={mres.expression} calc_ui={mres.sent_to_calculator} verified_ui={mres.verified_in_calc_ui}",
                latency_ms=mres.latency_ms,
                calc_value=mres.value_str,
            )

        # NORYX 2.0: Universal UI inspection, safe control operation, window resize/move
        if action == "INSPECT_ACTIVE_APP":
            ok_id, msg_id, snap = identify_active_window_context(self.window_controller)
            if ok_id and snap is not None:
                self.adapter_registry.record_inspection(
                    snap.process_name.lower().replace(".exe", "") or "active",
                    snap.title,
                    snap,
                )
            return ActionExecutionOutcome(
                ok=ok_id,
                action=action,
                spoken_response=msg_id,
                detail=f"{snap.title if snap else msg_id}",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "OPERATE_UI_CONTROL":
            if route.target_id == "__CHROME_PROFILE__":
                from app.automation.app_adapters import handle_chrome_profile_request  # noqa: PLC0415

                prof_ok, prof_msg, _prof_wait, prof_opts, prof_det = handle_chrome_profile_request(
                    self.window_controller,
                    self.sessions,
                    route.secondary_target or raw_utterance,
                    preferred_hwnd=self._active_browser_hwnd,
                )
                m_hwnd = re.search(r"hwnd=(\d+)", str(prof_det or ""))
                if prof_ok and m_hwnd:
                    with self._lock:
                        self._active_browser_hwnd = int(m_hwnd.group(1))
                        self._last_opened_app_id = "chrome"
                return ActionExecutionOutcome(
                    ok=prof_ok,
                    action=action,
                    spoken_response=prof_msg,
                    detail=prof_det,
                    waiting_for_user=bool(_prof_wait),
                    choices=list(prof_opts),
                    latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            prefer = "" if self.window_controller.get_foreground_info(include_own=False) is not None else self._last_opened_app_id
            sess_cur = self.sessions.get_by_app(prefer) if prefer else None
            ok_op, msg_op, det_op = operate_active_ui_control(
                self.window_controller,
                route.target_id,
                text_value=route.secondary_target,
                prefer_app=prefer,
                session=sess_cur,
            )
            return ActionExecutionOutcome(
                ok=ok_op,
                action=action,
                spoken_response=msg_op,
                detail=det_op,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "RESIZE_MOVE_WINDOW":
            tgt = (route.target_id or "").lower()
            w_num, h_num = None, None
            m_sz = re.search(r"(\d{3,4})\s*(?:by|x|×)\s*(\d{3,4})", tgt)
            if m_sz:
                w_num, h_num = int(m_sz.group(1)), int(m_sz.group(2))
            elif "smaller" in tgt or "half" in tgt:
                w_num, h_num = 960, 720
            elif "larger" in tgt:
                w_num, h_num = 1400, 920
            ok_mv, msg_mv, det_mv = move_or_resize_active_window(self.window_controller, width=w_num, height=h_num)
            return ActionExecutionOutcome(
                ok=ok_mv,
                action=action,
                spoken_response=msg_mv,
                detail=det_mv,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        # NORYX 2.0: Workflow C — Public web research (multi-source Playwright)
        if action == "BROWSER_RESEARCH":
            _plan = build_task_plan(raw_utterance)
            res = self.browser_operator.run_public_browser_research(
                route.target_id or raw_utterance,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
            if res.cancelled:
                return ActionExecutionOutcome(False, action, res.message, "Cancelled", cancelled=True, sub_activity=SubActivity.BROWSER_NAVIGATION, latency_ms=res.latency_ms)
            if not res.ok:
                return ActionExecutionOutcome(False, action, res.message or res.error, res.error, sub_activity=SubActivity.BROWSER_NAVIGATION, latency_ms=res.latency_ms)
            src_dicts = [
                {
                    "index": str(s.index),
                    "title": s.title,
                    "url": s.url,
                    "domain": s.domain,
                    "text": s.full_text,
                    "headings": ", ".join(s.headings[:6]),
                }
                for s in res.sources
            ]
            combined_text = "\n\n".join(f"{s.title} ({s.domain}):\n{s.full_text[:3200]}" for s in res.sources)
            all_heads = [h for s in res.sources for h in s.headings[:4]][:12]
            lim_note = ""
            if res.skipped_sources:
                lim_note = f"Note: {len(res.skipped_sources)} candidate page(s) were skipped due to protection or sparse content."
            pg_ctx = {
                "kind": "web_research",
                "title": f"Web Research: {res.query}",
                "url": res.sources[0].url if res.sources else "",
                "query": raw_utterance,
                "sources": src_dicts,
                "headings": all_heads,
                "full_text": combined_text,
                "limitation": lim_note,
            }
            return ActionExecutionOutcome(
                ok=True,
                action=action,
                spoken_response=res.message,
                detail=f"{len(res.sources)} sources via {res.search_engine} ({res.latency_ms:.0f} ms)",
                sub_activity=SubActivity.READING,
                evidence_kind="playwright_multi_source",
                latency_ms=res.latency_ms,
                page_context=pg_ctx,
            )

        if action == "OPEN_PUBLIC_URL":
            with self._lock:
                pref_hwnd = int(self._active_browser_hwnd or 0)
            if pref_hwnd <= 0:
                chr_sess = self.sessions.get_by_app("chrome") or self.sessions.get_by_app("edge")
                if chr_sess is not None and chr_sess.hwnd > 0:
                    pref_hwnd = int(chr_sess.hwnd)
            ok_u, msg_u, url_or_err = self.browser_operator.open_url_in_chrome(
                route.target_id,
                preferred_hwnd=pref_hwnd,
                open_new_tab=True,
            )
            m_hwnd_u = re.search(r"hwnd=(\d+)", str(url_or_err or ""))
            if ok_u and m_hwnd_u:
                with self._lock:
                    self._active_browser_hwnd = int(m_hwnd_u.group(1))
                    self._last_opened_app_id = "chrome"
            if ok_u and route.secondary_target == "chrome_tab_search" and "search?q=" in str(route.target_id):
                from urllib.parse import parse_qs, urlparse as _up  # noqa: PLC0415

                q_txt = (parse_qs(_up(route.target_id).query).get("q") or [""])[0]
                if q_txt:
                    msg_u = f"Searching for '{q_txt}' in Chrome."
            return ActionExecutionOutcome(
                ok=ok_u,
                action=action,
                spoken_response=msg_u,
                detail=url_or_err,
                sub_activity=SubActivity.BROWSER_NAVIGATION,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        # NORYX 2.0: Stage 6 — Local PDF/DOCX/XLSX/TXT document analysis & safe create-new document
        if action == "ANALYSE_LOCAL_DOCUMENT":
            fres = search_local_files(
                route.target_id or raw_utterance,
                self._config.search_roots,
                self.policy,
                known_folders=self._config.known_folders,
                origin=origin,
                cancel_event=cancel_event,
            )
            if fres.cancelled:
                return ActionExecutionOutcome(False, action, "Document search cancelled.", "Cancelled", cancelled=True, sub_activity=SubActivity.FILE_SEARCH)
            files_only = [m for m in fres.matches if not m.is_dir]
            if not files_only:
                msg = f"I couldn't find '{route.target_id}' in your permitted local folders."
                return ActionExecutionOutcome(False, action, msg, fres.message, sub_activity=SubActivity.FILE_SEARCH, latency_ms=fres.latency_ms)
            if len(files_only) > 1 and not any(w in (raw_utterance or "").lower() for w in ("latest", "newest", "most recent")):
                with self._lock:
                    self._pending_choices = list(files_only)
                    self._pending_disambig_mode = "analyse"
                opts = "; ".join(f"option {m.index}: {m.name}" for m in files_only[:4])
                return ActionExecutionOutcome(
                    ok=True,
                    action=action,
                    spoken_response=f"I found {len(files_only)} matching documents: {opts}. Which option should I explain?",
                    detail=f"{len(files_only)} matches",
                    waiting_for_user=True,
                    sub_activity=SubActivity.FILE_SEARCH,
                    choices=[asdict(m) for m in files_only],
                    latency_ms=fres.latency_ms,
                )
            chosen = files_only[0]
            dc = read_local_document(chosen.full_path, self._config.search_roots)
            if not dc.ok:
                return ActionExecutionOutcome(False, action, dc.error or f"Could not read {chosen.name}.", dc.error, sub_activity=SubActivity.READING, latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
            rich_txt = dc.full_text
            if dc.tables_summary:
                rich_txt = f"Table statistics: {dc.tables_summary}\n\n{rich_txt}"
            pg_ctx = {
                "kind": "local_document",
                "title": dc.title,
                "url": dc.file_path,
                "query": raw_utterance,
                "headings": dc.sections[:10] if dc.sheet_names else [],
                "sheet_names": dc.sheet_names,
                "tables_summary": dc.tables_summary,
                "full_text": rich_txt,
                "limitation": dc.limitation,
            }
            return ActionExecutionOutcome(
                ok=True,
                action=action,
                spoken_response=f"Loaded {dc.file_name}.",
                detail=f"{dc.file_type} ({dc.page_count} page/sheet(s), {len(dc.full_text)} chars)",
                sub_activity=SubActivity.READING,
                evidence_kind="local_document_read",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                page_context=pg_ctx,
            )

        if action == "OPEN_KNOWN_FOLDER":
            fop = open_known_folder(
                route.target_id or raw_utterance,
                self._config.search_roots,
                self._config.known_folders,
                self.policy,
                win_ctrl=self.window_controller,
                origin=origin,
            )
            if fop.ok and fop.dest_path:
                with self._lock:
                    self._last_file_path = fop.dest_path
                    self._last_opened_app_id = "explorer"
            return ActionExecutionOutcome(
                ok=fop.ok,
                action=fop.action if fop.policy_blocked else action,
                spoken_response=fop.spoken_response,
                detail=fop.detail,
                policy_blocked=fop.policy_blocked,
                sub_activity=SubActivity.FILE_SEARCH,
                latency_ms=fop.latency_ms,
            )

        if action == "READ_SELECTED_ITEMS":
            fop = read_selected_explorer_items(
                self.window_controller,
                self._config.search_roots,
                policy=self.policy,
                origin=origin,
            )
            if fop.ok and fop.source_path:
                with self._lock:
                    self._last_file_path = fop.source_path
            if fop.waiting_for_user and fop.choices:
                with self._lock:
                    self._pending_choices = [FileMatchItem(**c) for c in fop.choices]
                    self._pending_disambig_mode = "open"
            return ActionExecutionOutcome(
                ok=fop.ok,
                action=fop.action if fop.policy_blocked else action,
                spoken_response=fop.spoken_response,
                detail=fop.detail,
                waiting_for_user=fop.waiting_for_user,
                policy_blocked=fop.policy_blocked,
                sub_activity=SubActivity.FILE_SEARCH,
                choices=fop.choices,
                latency_ms=fop.latency_ms,
            )

        if action == "OPEN_FILE":
            fop = open_selected_or_named_file(
                route.target_id or raw_utterance,
                self._config.search_roots,
                self.policy,
                known_folders=self._config.known_folders,
                win_ctrl=self.window_controller,
                origin=origin,
                last_path=self._last_file_path,
            )
            if fop.ok and fop.dest_path:
                with self._lock:
                    self._last_file_path = fop.dest_path
            return ActionExecutionOutcome(
                ok=fop.ok,
                action=fop.action if fop.policy_blocked else action,
                spoken_response=fop.spoken_response,
                detail=fop.detail,
                waiting_for_user=fop.waiting_for_user,
                policy_blocked=fop.policy_blocked,
                sub_activity=SubActivity.FILE_SEARCH,
                choices=fop.choices,
                latency_ms=fop.latency_ms,
            )

        if action == "EXECUTE_TASK_PLAN":
            plan = build_task_plan(
                route.target_id or raw_utterance,
                applications=self._config.all_applications,
                destinations=self._config.registered_ai_destinations,
                external_browser_research=self.policy.external_browser_research_enabled(),
            )
            if plan is None:
                return ActionExecutionOutcome(False, action, "I couldn't build an execution plan for that multi-step request.", "Empty plan")
            rep = execute_task_plan(
                plan,
                self,
                raw_utterance=raw_utterance,
                origin=origin,
                cancel_event=cancel_event,
                on_progress=on_progress,
            )
            return ActionExecutionOutcome(
                ok=rep.ok,
                action=action,
                spoken_response=rep.final_spoken,
                detail=rep.detail,
                waiting_for_user=rep.waiting_for_user,
                cancelled=rep.cancelled,
                policy_blocked=rep.policy_blocked,
                choices=rep.choices,
                page_context=rep.page_context,
                latency_ms=rep.total_ms,
            )

        if action in {"COPY_FILE", "RENAME_FILE", "MOVE_FILE", "CREATE_FOLDER"}:
            roots = self._config.search_roots
            kf = self._config.known_folders
            if action == "COPY_FILE":
                fop = copy_local_item(
                    route.target_id,
                    route.secondary_target,
                    roots,
                    self.policy,
                    known_folders=kf,
                    win_ctrl=self.window_controller,
                    origin=origin,
                    last_path=self._last_file_path,
                )
            elif action == "RENAME_FILE":
                fop = rename_local_item(
                    route.target_id,
                    route.secondary_target,
                    roots,
                    self.policy,
                    known_folders=kf,
                    win_ctrl=self.window_controller,
                    origin=origin,
                    last_path=self._last_file_path,
                )
            elif action == "MOVE_FILE":
                fop = move_local_item(
                    route.target_id,
                    route.secondary_target,
                    roots,
                    self.policy,
                    known_folders=kf,
                    win_ctrl=self.window_controller,
                    origin=origin,
                    last_path=self._last_file_path,
                )
            else:  # CREATE_FOLDER
                fop = create_local_folder(
                    route.target_id,
                    route.secondary_target,
                    roots,
                    self.policy,
                    known_folders=kf,
                    win_ctrl=self.window_controller,
                    origin=origin,
                )
            if fop.ok and fop.dest_path:
                with self._lock:
                    self._last_file_path = fop.dest_path
            if fop.waiting_for_user and fop.choices:
                with self._lock:
                    self._pending_choices = [FileMatchItem(**c) for c in fop.choices]
                    self._pending_disambig_mode = action
                    self._pending_fileop_target = route.secondary_target
            return ActionExecutionOutcome(
                ok=fop.ok,
                action=fop.action if fop.policy_blocked else action,
                spoken_response=fop.spoken_response,
                detail=fop.detail,
                waiting_for_user=fop.waiting_for_user,
                policy_blocked=fop.policy_blocked,
                sub_activity=SubActivity.FILE_SEARCH,
                choices=fop.choices,
                latency_ms=fop.latency_ms,
            )

        if action == "CREATE_DOCUMENT":
            docs_dir = self._config.known_folders.get("Documents") or self._config.local_data_dir
            body = route.secondary_target or self._last_draft_text or f"NORYX local note created {time.strftime('%Y-%m-%d %H:%M')}.\n"
            ok_c, msg_c, path_c = create_safe_new_document(docs_dir, route.target_id or "noryx_summary.txt", body, self._config.search_roots)
            return ActionExecutionOutcome(
                ok=ok_c,
                action=action,
                spoken_response=msg_c,
                detail=path_c,
                policy_blocked=(path_c in {"OUTSIDE_SEARCH_ROOT", "OVERWRITE_GUARD"}),
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "BROWSER_NAV_CONTROL":
            tgt_bn = str(route.target_id or "")
            if tgt_bn.startswith("open_result:"):
                try:
                    r_idx = int(tgt_bn.split(":", 1)[1])
                except Exception:
                    r_idx = 1
                ok_bn, msg_bn, det_bn = self.browser_operator.open_search_result(r_idx)
            else:
                ok_bn, msg_bn, det_bn = send_active_app_shortcut(
                    self.window_controller,
                    tgt_bn,
                    prefer_app=route.secondary_target,
                )
            return ActionExecutionOutcome(
                ok=ok_bn,
                action=action,
                spoken_response=msg_bn,
                detail=det_bn,
                policy_blocked=("Blocked sensitive process" in det_bn),
                sub_activity=SubActivity.BROWSER_NAVIGATION,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "TYPE_IN_ACTIVE_APP":
            sec = str(route.secondary_target or "")
            if sec.startswith("__SHORTCUT__:"):
                ok_tp, msg_tp, det_tp = send_active_app_shortcut(
                    self.window_controller,
                    sec.split(":", 1)[1],
                )
            else:
                ok_tp, msg_tp, det_tp = type_into_active_window(
                    self.window_controller,
                    route.target_id,
                    prefer_app=sec,
                )
            return ActionExecutionOutcome(
                ok=ok_tp,
                action=action,
                spoken_response=msg_tp,
                detail=det_tp,
                policy_blocked=("Blocked sensitive process" in det_tp),
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if action == "OPEN_SETTINGS_PAGE":
            ok_sp, msg_sp, det_sp = open_settings_subpage(route.target_id, self.window_controller)
            return ActionExecutionOutcome(
                ok=ok_sp,
                action=action,
                spoken_response=msg_sp,
                detail=det_sp,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        # Native local Windows system & hardware actions
        if action in {
            "SET_VOLUME",
            "VOLUME_STEP",
            "MUTE_AUDIO",
            "SET_BRIGHTNESS",
            "BRIGHTNESS_STEP",
            "MEDIA_CONTROL",
            "SNAP_WINDOW",
            "TAKE_SCREENSHOT",
            "LOCK_WORKSTATION",
            "SYSTEM_STATUS",
            "TIME_DATE",
            "SCROLL_PAGE",
            "FIND_IN_PAGE",
        }:
            return self._execute_system_action(action, route.target_id, raw_utterance, extra=route.secondary_target)

        return ActionExecutionOutcome(False, action, "That operation isn't handled by the action controller.", "Unsupported")

    def _parse_int_target(self, val: str, default: int) -> int:
        m = re.search(r"-?\d+", str(val or ""))
        if not m:
            return default
        try:
            return int(m.group(0))
        except Exception:
            return default

    def _execute_system_action(self, action: str, target_id: str, raw_utterance: str, *, extra: str = "") -> ActionExecutionOutcome:
        res: sysctrl.SystemActionResult
        if action == "SET_VOLUME":
            res = sysctrl.set_system_volume(self._parse_int_target(target_id, 30))
        elif action == "VOLUME_STEP":
            res = sysctrl.step_system_volume(self._parse_int_target(target_id, 10))
        elif action == "MUTE_AUDIO":
            res = sysctrl.set_system_mute(str(target_id or "mute").lower() != "unmute")
        elif action == "SET_BRIGHTNESS":
            res = sysctrl.set_brightness(self._parse_int_target(target_id, 60))
        elif action == "BRIGHTNESS_STEP":
            res = sysctrl.step_brightness(self._parse_int_target(target_id, 15))
        elif action == "MEDIA_CONTROL":
            res = sysctrl.media_control(target_id or "play_pause")
        elif action == "SNAP_WINDOW":
            res = sysctrl.snap_foreground_window(target_id or "left", self.window_controller)
        elif action == "TAKE_SCREENSHOT":
            res = sysctrl.take_screenshot()
        elif action == "LOCK_WORKSTATION":
            res = sysctrl.lock_workstation()
        elif action == "TIME_DATE":
            res = sysctrl.read_time_date()
        elif action == "SCROLL_PAGE":
            res = sysctrl.scroll_active_window(target_id or "down", self.window_controller, amount=extra or "normal")
        elif action == "FIND_IN_PAGE":
            res = sysctrl.find_in_active_window(target_id or raw_utterance, self.window_controller)
        else:  # SYSTEM_STATUS
            res = sysctrl.read_system_status(target_id or "all")
        return ActionExecutionOutcome(
            ok=res.ok,
            action=action,
            spoken_response=res.spoken_response,
            detail=res.detail,
            latency_ms=res.latency_ms,
        )

    def open_disambiguation_choice(self, one_based_index: int, *, origin: str = "authenticated_owner") -> ActionExecutionOutcome:
        """Open a user-selected file/folder candidate cleanly OR stage it for local AI upload confirmation."""
        with self._lock:
            if not self._pending_choices:
                return ActionExecutionOutcome(False, "OPEN_FILE", "There are no pending file options to select.", "No pending choices")
            chosen = next((c for c in self._pending_choices if c.index == one_based_index), None)
            if chosen is None and 1 <= one_based_index <= len(self._pending_choices):
                chosen = self._pending_choices[one_based_index - 1]
            if chosen is None:
                return ActionExecutionOutcome(
                    False,
                    "OPEN_FILE",
                    f"Option {one_based_index} isn't available. Please choose between 1 and {len(self._pending_choices)}.",
                    "Choice out of range",
                    waiting_for_user=True,
                    choices=[asdict(m) for m in self._pending_choices],
                )
            pending_dest_id = self._pending_upload_dest_id
            disambig_mode = self._pending_disambig_mode
            fileop_target = self._pending_fileop_target

        if disambig_mode in {"COPY_FILE", "RENAME_FILE", "MOVE_FILE"} and not pending_dest_id:
            roots = self._config.search_roots
            kf = self._config.known_folders
            self.clear_pending_choices()
            if disambig_mode == "COPY_FILE":
                fop = copy_local_item(chosen.full_path, fileop_target, roots, self.policy, known_folders=kf, win_ctrl=self.window_controller, origin=origin)
            elif disambig_mode == "RENAME_FILE":
                fop = rename_local_item(chosen.full_path, fileop_target, roots, self.policy, known_folders=kf, origin=origin)
            else:
                fop = move_local_item(chosen.full_path, fileop_target, roots, self.policy, known_folders=kf, win_ctrl=self.window_controller, origin=origin)
            if fop.ok and fop.dest_path:
                with self._lock:
                    self._last_file_path = fop.dest_path
            return ActionExecutionOutcome(ok=fop.ok, action=disambig_mode, spoken_response=fop.spoken_response, detail=fop.detail, policy_blocked=fop.policy_blocked, sub_activity=SubActivity.FILE_SEARCH, latency_ms=fop.latency_ms)

        if disambig_mode == "analyse" and not pending_dest_id and not chosen.is_dir:
            dc = read_local_document(chosen.full_path, self._config.search_roots)
            self.clear_pending_choices()
            if not dc.ok:
                return ActionExecutionOutcome(False, "ANALYSE_LOCAL_DOCUMENT", dc.error or f"Could not read {chosen.name}.", dc.error, sub_activity=SubActivity.READING)
            rich_txt = f"Table statistics: {dc.tables_summary}\n\n{dc.full_text}" if dc.tables_summary else dc.full_text
            return ActionExecutionOutcome(
                ok=True,
                action="ANALYSE_LOCAL_DOCUMENT",
                spoken_response=f"Loaded {dc.file_name}.",
                detail=f"{dc.file_type} ({dc.page_count} page/sheet(s), {len(dc.full_text)} chars)",
                sub_activity=SubActivity.READING,
                evidence_kind="local_document_read",
                page_context={
                    "kind": "local_document",
                    "title": dc.title,
                    "url": dc.file_path,
                    "query": f"Summarise {dc.file_name}",
                    "headings": dc.sections[:10] if dc.sheet_names else [],
                    "sheet_names": dc.sheet_names,
                    "tables_summary": dc.tables_summary,
                    "full_text": rich_txt,
                    "limitation": dc.limitation,
                },
            )

        if pending_dest_id:
            dest, dest_err = self._find_dest(pending_dest_id)
            if dest is None:
                self.clear_pending_choices()
                return ActionExecutionOutcome(False, "STAGE_LOCAL_UPLOAD", dest_err, dest_err)
            spec = build_staged_upload_spec(chosen.full_path, dest)
            with self._lock:
                self._pending_choices = []
                self._pending_upload_dest_id = ""
                self._staged_upload = spec
            msg = f"Selected {spec.document_name} for {dest.name}. Review and confirm on screen."
            return ActionExecutionOutcome(
                ok=True,
                action="STAGE_LOCAL_UPLOAD",
                spoken_response=msg,
                detail=f"Staged {spec.document_name} ({spec.size_label}) -> {spec.destination_url}",
                waiting_for_user=True,
                sub_activity=SubActivity.LOCAL_UPLOAD,
                staged_upload=spec.to_dict(),
            )

        res = open_local_target(chosen.full_path, self.policy, origin=origin, is_dir=chosen.is_dir)
        if res.ok:
            self.clear_pending_choices()
        return ActionExecutionOutcome(
            ok=res.ok,
            action=res.action,
            spoken_response=res.message,
            detail=res.opened_path or res.message,
            policy_blocked=(res.action == "BLOCKED_POLICY"),
            latency_ms=res.latency_ms,
        )

    def confirm_staged_upload(
        self,
        *,
        origin: str = "control_center",
        on_screen_confirmed: bool = False,
        cancel_event: Optional[threading.Event] = None,
        headless: Optional[bool] = None,
    ) -> ActionExecutionOutcome:
        """Execute an already-staged local AI upload only after explicit on-screen confirmation."""
        with self._lock:
            spec = self._staged_upload
        if spec is None:
            return ActionExecutionOutcome(False, "LOCAL_AI_UPLOAD", "No document is staged for upload.", "Nothing staged")
        dest, dest_err = self._find_dest(spec.destination_id)
        if dest is None:
            return ActionExecutionOutcome(False, "LOCAL_AI_UPLOAD", dest_err, dest_err)

        use_headless = self._headless_browser if headless is None else bool(headless)
        ures = execute_local_upload(
            spec.full_path,
            dest,
            self.policy,
            origin=origin,
            on_screen_confirmed=on_screen_confirmed,
            cancel_event=cancel_event,
            headless=use_headless,
        )
        with self._lock:
            if ures.ok or ures.cancelled or ures.policy_blocked:
                self._staged_upload = None
            if ures.blocked_requests:
                self._last_blocked_requests = list(ures.blocked_requests)
            if ures.receipt_proof:
                self._last_receipt_proof = ures.receipt_proof
        return ActionExecutionOutcome(
            ok=ures.ok,
            action=ures.action,
            spoken_response=ures.message,
            detail=ures.detail,
            cancelled=ures.cancelled,
            timed_out=ures.timed_out,
            policy_blocked=ures.policy_blocked,
            sub_activity=SubActivity.LOCAL_UPLOAD,
            evidence_kind="receipt_verified" if ures.ok else "",
            latency_ms=ures.latency_ms,
            blocked_requests=list(ures.blocked_requests),
            receipt_proof=ures.receipt_proof,
        )

    def _execute_window_action(
        self,
        action: str,
        target_id: str,
        *,
        secondary_target: str = "",
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionExecutionOutcome:
        app_entry: Optional[ApplicationEntry] = None
        title_q = ""
        prefer_prev = False
        if target_id == "__PREV__":
            prefer_prev = True
        elif target_id and target_id != "__THIS__":
            app_entry = self._find_app(target_id, allow_refresh=False)
            if app_entry is None:
                title_q = target_id

        res: WindowActionResult
        if action == "SWITCH_WINDOW":
            res = self.window_controller.switch_to_app(app_entry, title_query=title_q, cancel_event=cancel_event)
        elif action == "MINIMISE_WINDOW":
            res = self.window_controller.minimise_window(app_entry=app_entry, title_query=title_q, cancel_event=cancel_event)
        elif action == "MAXIMISE_WINDOW":
            res = self.window_controller.maximise_window(app_entry=app_entry, title_query=title_q, cancel_event=cancel_event)
        elif action == "RESTORE_WINDOW":
            res = self.window_controller.restore_window(app_entry=app_entry, title_query=title_q, prefer_previous=prefer_prev, cancel_event=cancel_event)
        elif action == "CLOSE_WINDOW":
            res = self.window_controller.close_window(
                app_entry=app_entry,
                title_query=title_q,
                close_all=(secondary_target == "all"),
                cancel_event=cancel_event,
            )
        elif action == "SHOW_DESKTOP":
            res = self.window_controller.show_desktop(cancel_event=cancel_event)
        else:  # RETURN_PREVIOUS_WINDOW
            res = self.window_controller.restore_window(prefer_previous=True, cancel_event=cancel_event)

        detail = f"{res.title or res.action} ({res.backend_used or 'win32'}, {res.latency_ms:.0f} ms)"
        return ActionExecutionOutcome(
            ok=res.ok,
            action=action,
            spoken_response=res.message,
            detail=detail,
            cancelled=res.cancelled,
            timed_out=res.timed_out,
            latency_ms=res.latency_ms,
        )
