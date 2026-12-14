"""Central Phase 8 execution coordinator enforcing PolicyEngine + UIA/Win32 + read-only files."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import threading
import time
from typing import Any, Dict, List, Optional

from app.automation.app_launcher import AppLaunchResult, launch_verified_application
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


class ActionController:
    """Executes only PolicyEngine-authorized Windows actions with verified OS outcomes."""

    def __init__(
        self,
        config: ConfigManager,
        window_controller: Optional[WindowController] = None,
        policy_engine: Optional[PolicyEngine] = None,
        *,
        headless_browser: bool = False,
    ) -> None:
        self._config = config
        self._headless_browser = bool(headless_browser)
        self.window_controller = window_controller or WindowController()
        self.policy = policy_engine or PolicyEngine(
            applications_provider=lambda: self._config.all_applications,
            search_roots_provider=lambda: self._config.search_roots,
            destinations_provider=lambda: self._config.registered_ai_destinations,
        )
        self._lock = threading.RLock()
        self._pending_choices: List[FileMatchItem] = []
        self._pending_upload_dest_id: str = ""
        self._staged_upload: Optional[StagedUploadSpec] = None
        self._last_blocked_requests: List[str] = []
        self._last_receipt_proof: str = ""
        self._last_draft_text: str = ""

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

    def clear_pending_choices(self) -> None:
        with self._lock:
            self._pending_choices = []
            self._pending_upload_dest_id = ""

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

    def _find_app(self, app_id: str) -> Optional[ApplicationEntry]:
        low = (app_id or "").strip().lower()
        return next((a for a in self._config.all_applications if a.id.lower() == low), None)

    def execute_route(
        self,
        route: CommandRouteResult,
        raw_utterance: str,
        *,
        origin: str = "authenticated_owner",
        cancel_event: Optional[threading.Event] = None,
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
            return self._execute_window_action(action, route.target_id, cancel_event=cancel_event)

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

        # Safe deterministic local calculations (+ optional Calculator UI entry)
        if action == "CALCULATE":
            if cancel_event is not None and cancel_event.is_set():
                return ActionExecutionOutcome(False, action, "Cancelled calculation.", "Cancelled", cancelled=True)
            low_u = (raw_utterance or "").lower()
            if "calculator" in low_u:
                calc_wins = [
                    w
                    for w in self.window_controller.enumerate_windows(exclude_own=True, timeout_s=1.0)
                    if "calculator" in w.title.lower() or "calculator" in w.process_name.lower()
                ]
                if not calc_wins:
                    calc_entry = next((a for a in self._config.all_applications if a.id == "calculator" and a.available), None)
                    if calc_entry is not None:
                        launch_verified_application(
                            calc_entry,
                            self.window_controller,
                            self._policy,
                            reuse_existing=True,
                            cancel_event=cancel_event,
                        )
                        time.sleep(0.35)
            mres = evaluate_spoken_math(raw_utterance or route.target_id, self.window_controller)
            return ActionExecutionOutcome(
                mres.ok,
                "CALCULATE",
                mres.spoken_response,
                f"expr={mres.expression} calc_ui={mres.sent_to_calculator}",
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
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionExecutionOutcome:
        app_entry: Optional[ApplicationEntry] = None
        title_q = ""
        prefer_prev = False
        if target_id == "__PREV__":
            prefer_prev = True
        elif target_id and target_id != "__THIS__":
            app_entry = self._find_app(target_id)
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
            res = self.window_controller.close_window(app_entry=app_entry, title_query=title_q, cancel_event=cancel_event)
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
