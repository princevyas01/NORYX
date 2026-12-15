"""Structured local Task Planner & sequential PlanExecutor (no arbitrary code generation)."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence


_CLAUSE_ACTION_VERBS = (
    "open", "go to", "find", "locate", "search", "copy", "rename", "move",
    "create", "make", "read", "summarise", "summarize", "explain",
    "type", "enter", "write", "select", "click", "press", "tap",
    "toggle", "scroll", "refresh", "reload", "close", "switch",
    "check", "identify", "inspect", "minimise", "minimize", "maximise", "maximize",
)

_COMPOUND_SPLIT_RE = re.compile(
    r"\s*(?:;\s*|,\s*then\s+|\s+then\s+|,\s*and\s+then\s+|,\s+and\s+|\s+and\s+|,\s+)"
    r"(?=(?:" + "|".join(re.escape(v) for v in _CLAUSE_ACTION_VERBS) + r")\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PlanStep:
    """Single bounded step in a verified NORYX execution plan."""

    action: str
    params: Dict[str, Any] = field(default_factory=dict)
    permission_category: str = ""
    timeout_s: float = 15.0
    milestone_announcement: str = ""
    success_condition: str = ""
    failure_hint: str = "Operation did not succeed."
    mutates_ui: bool = False


@dataclass(frozen=True)
class TaskPlan:
    """Ordered multi-step operational plan produced before execution."""

    title: str
    announcement: str
    steps: List[PlanStep]
    is_multi_step: bool = False
    requires_external_web: bool = False


@dataclass
class PlanExecutionReport:
    """Complete execution trace recorded cleanly for verification & debugging (no audio/passwords)."""

    ok: bool
    plan_title: str
    step_results: List[Dict[str, Any]] = field(default_factory=list)
    final_spoken: str = ""
    detail: str = ""
    cancelled: bool = False
    waiting_for_user: bool = False
    policy_blocked: bool = False
    choices: List[Dict[str, Any]] = field(default_factory=list)
    page_context: Optional[Dict[str, Any]] = None
    total_ms: float = 0.0


def _split_compound_clauses(raw_query: str) -> List[str]:
    """Split multi-step instructions strictly at action-verb boundaries while preserving quoted text."""
    txt = (raw_query or "").strip()
    if not txt:
        return []
    # Never split inside single/double quotes or after 'type:' / 'write:'
    if re.match(r"^(?:please\s+)?(?:type|enter|write)\b", txt, re.IGNORECASE) and not re.search(
        r"(?:,\s*(?:then\s+)?(?:select|copy|undo|close|save|scroll)|;\s*)", txt, re.IGNORECASE
    ):
        return [txt]
    parts = [p.strip(" ,.") for p in _COMPOUND_SPLIT_RE.split(txt) if p and p.strip(" ,.")]
    return parts if len(parts) >= 2 else [txt]


def build_task_plan(
    raw_query: str,
    *,
    applications: Optional[Sequence[Any]] = None,
    destinations: Optional[Sequence[Any]] = None,
    external_browser_research: bool = False,
) -> Optional[TaskPlan]:
    """Detect structured multi-step goals deterministically (zero arbitrary code generation)."""
    norm = re.sub(r"[\.\!\?]+$", "", (raw_query or "").strip())
    low = norm.lower()
    if not low:
        return None

    # Pattern 1: Explicit Chrome public web research workflow ("Open Chrome, research ..., compare 3 sources, summarise")
    m_res = re.match(
        r"^(?:hey\s+noryx[,\s]+)?(?:(?:open|launch|use)\s+(?:google\s+)?chrome(?:,|\s+and)?\s+)?"
        r"(?:please\s+)?(?:search\s+(?:the\s+(?:web|internet)\s+)?for|research|look\s+up\s+online)\s+(.+)$",
        low,
    )
    has_profile_clause = bool(re.search(r"\b(?:profile|select|choose|pick|use)\b", low)) and "chrome" in low and "second result" not in low
    has_research_verb = bool(
        (
            re.search(r"\b(?:search\s+(?:the\s+)?(?:web|internet|online)|search\s+(?:on\s+)?google|open\s+chrome.*?\b(?:search|research)|compare\s+(?:three|3|two|multiple|several)\s+sources)\b", low)
            or (m_res and ("source" in low or "chrome" in low or "development" in low or "latest" in low or "recent" in low or "compare" in low or "search for" in low))
        )
        and not (has_profile_clause and "compare" not in low and "research" not in low and "sources" not in low)
    )
    if has_research_verb and "open the second result" not in low and "second result" not in low:
        topic = (m_res.group(1) if m_res else low)
        topic = re.sub(
            r",?\s*(?:compare\s+(?:two|three|\d+|multiple|several)\s+(?:reliable\s+)?sources|scroll\s+through.*|explain\s+the\s+findings|and\s+(?:summarise|summarize|give\s+me).*)$",
            "",
            topic,
            flags=re.IGNORECASE,
        ).strip(" ,.")
        if not topic:
            topic = low
        num_sources = 3
        if "five sources" in low or "5 sources" in low:
            num_sources = 5
        elif "two sources" in low or "2 sources" in low:
            num_sources = 2
        return TaskPlan(
            title=f"Browser Research: {topic[:48]}",
            announcement="Opening the browser and searching public sources for that topic.",
            is_multi_step=True,
            requires_external_web=True,
            steps=[
                PlanStep(
                    action="BROWSER_RESEARCH",
                    params={"topic": topic, "max_sources": num_sources, "raw_query": raw_query},
                    permission_category="BROWSER_RESEARCH",
                    timeout_s=55.0,
                    milestone_announcement="Searching the requested topic.",
                    success_condition="Retrieved and compared real public sources with non-empty content",
                    failure_hint="Browser research could not gather verifiable results.",
                )
            ],
        )

    # Pattern 2: Open Calculator + calculate ("open calculator and calculate 248 multiplied by 36")
    m_calc = re.search(
        r"\b(?:open|launch|start)\s+(?:the\s+)?(?:windows\s+)?calculator\b.*?\b(?:and\s+)?(?:calculate|compute|solve|evaluate|what\s+is)?\s*(.+)$",
        low,
    )
    if m_calc and re.search(r"\d|one|two|three|four|five|six|seven|eight|nine|ten|twenty|thirty|forty|fifty|hundred", m_calc.group(1)):
        expr_part = m_calc.group(1).strip()
        return TaskPlan(
            title="Calculator Operation",
            announcement="Opening Calculator and running that calculation.",
            is_multi_step=True,
            steps=[
                PlanStep(
                    action="OPEN_APPLICATION",
                    params={"target_id": "calculator", "raw_clause": "open calculator"},
                    permission_category="OPEN_APPLICATION",
                    timeout_s=8.0,
                    success_condition="Calculator window or process verified",
                    mutates_ui=True,
                ),
                PlanStep(
                    action="CALCULATE",
                    params={"target_id": expr_part, "raw_clause": expr_part},
                    permission_category="CALCULATE",
                    timeout_s=5.0,
                    success_condition="AST/Decimal evaluation succeeded cleanly",
                ),
            ],
        )

    # Pattern 3: Find PDF / file in folder -> open -> extract -> explain (unless compound copy/rename/move follows)
    if (
        re.search(r"\b(?:find|locate|get)\b.*\b(?:pdf|document|report|spreadsheet|xlsx|docx|file)\b", low)
        and any(k in low for k in ("explain", "summarise", "summarize", "read", "extract", "important information", "what does it say"))
        and not re.search(r"\b(?:copy|rename|move|create)\b", low)
    ):
        return TaskPlan(
            title="Local Document Analysis",
            announcement="I'll locate that document in your permitted folders, extract its contents, and explain it.",
            is_multi_step=True,
            steps=[
                PlanStep(
                    action="ANALYSE_LOCAL_DOCUMENT",
                    params={"target_id": raw_query, "raw_clause": raw_query},
                    permission_category="FIND_FILES",
                    timeout_s=25.0,
                    milestone_announcement="Extracting the document's contents.",
                    success_condition="Located unique local document and extracted text/tables",
                )
            ],
        )

    # Pattern 4: General multi-step workflow decomposition (2+ sequential dependent clauses)
    clauses = _split_compound_clauses(norm)
    if len(clauses) >= 2 and applications is not None:
        from app.core.command_router import route_deterministic_command  # noqa: PLC0415

        steps: List[PlanStep] = []
        requires_web = False
        planned_active_app = ""
        ui_mutators = {
            "OPEN_APPLICATION", "OPEN_KNOWN_FOLDER", "OPEN_SETTINGS_PAGE",
            "OPERATE_UI_CONTROL", "TYPE_IN_ACTIVE_APP", "BROWSER_NAV_CONTROL",
            "OPEN_PUBLIC_URL", "SWITCH_WINDOW", "MINIMISE_WINDOW", "MAXIMISE_WINDOW",
            "RESTORE_WINDOW", "CLOSE_WINDOW", "SCROLL_PAGE",
        }
        for idx, cl in enumerate(clauses, start=1):
            r = route_deterministic_command(
                cl,
                list(applications),
                destinations=destinations,
                external_browser_research=external_browser_research,
                allow_planner=False,
                active_app_id=planned_active_app,
            )
            if r is not None and r.action == "BLOCKED_POLICY":
                return None
            if r is None:
                # Allow natural active-app step inside an already-opened app (e.g. "rename the copy" or "click File")
                steps.append(
                    PlanStep(
                        action="ACTIVE_APP_CONTEXT_OP",
                        params={"raw_clause": cl, "target_id": cl},
                        permission_category="OPERATE_UI_CONTROL",
                        timeout_s=12.0,
                        milestone_announcement=f"Step {idx}: {cl}.",
                        success_condition=f"Executed contextual step '{cl}'",
                        mutates_ui=True,
                    )
                )
                continue
            if r.action in {"OPEN_APPLICATION", "SWITCH_WINDOW"} and r.target_id and r.target_id not in {"__THIS__", "__PREV__"}:
                planned_active_app = r.target_id.lower()
            if r.action in {"BROWSER_RESEARCH", "OPEN_PUBLIC_URL"}:
                requires_web = True
            steps.append(
                PlanStep(
                    action=r.action,
                    params={
                        "target_id": r.target_id,
                        "secondary_target": r.secondary_target,
                        "raw_clause": cl,
                        "detailed_llm": r.detailed_llm,
                    },
                    permission_category=r.action,
                    timeout_s=45.0 if r.action == "BROWSER_RESEARCH" else 15.0,
                    milestone_announcement=r.spoken_response or f"Step {idx}: {cl}.",
                    success_condition=f"Completed {r.action}",
                    mutates_ui=(r.action in ui_mutators),
                )
            )

        if len(steps) >= 2 and any(s.action != "ACTIVE_APP_CONTEXT_OP" for s in steps):
            return TaskPlan(
                title=f"Multi-Step Plan ({len(steps)} steps)",
                announcement=f"Running {len(steps)} steps sequentially.",
                steps=steps,
                is_multi_step=True,
                requires_external_web=requires_web,
            )

    return None


def execute_task_plan(
    plan: TaskPlan,
    action_ctrl: Any,
    *,
    raw_utterance: str = "",
    origin: str = "authenticated_owner",
    cancel_event: Optional[threading.Event] = None,
    on_progress: Optional[Callable[[str], None]] = None,
) -> PlanExecutionReport:
    """Execute a validated TaskPlan step-by-step, refreshing UI context after mutations and halting on failure."""
    from app.automation.ui_inspector import match_best_ui_control  # noqa: PLC0415
    from app.core.command_router import CommandRouteResult  # noqa: PLC0415

    t0 = time.perf_counter()
    results: List[Dict[str, Any]] = []
    last_spoken = ""
    last_page_ctx: Optional[Dict[str, Any]] = None
    plan_last_path = ""

    for idx, step in enumerate(plan.steps, start=1):
        if cancel_event is not None and cancel_event.is_set():
            return PlanExecutionReport(
                ok=False,
                plan_title=plan.title,
                step_results=results,
                final_spoken=f"Cancelled plan before step {idx} ({step.action}).",
                detail=f"Cancelled at step {idx}/{len(plan.steps)}",
                cancelled=True,
                total_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        if on_progress and step.milestone_announcement:
            on_progress(step.milestone_announcement)

        clause = str(step.params.get("raw_clause") or raw_utterance or step.action)
        tgt = str(step.params.get("target_id") or step.params.get("topic") or step.params.get("app_id") or "")
        sec = str(step.params.get("secondary_target") or "")

        # Resolve contextual UI control dynamically against freshly inspected active app
        if step.action == "ACTIVE_APP_CONTEXT_OP":
            ctx = action_ctrl.get_active_app_context(prefer_last_opened=True)
            snap = (ctx or {}).get("snap")
            matched = match_best_ui_control(snap, clause) if snap is not None else None
            if matched is None:
                results.append({"step": idx, "action": step.action, "ok": False, "detail": f"No UI control matched '{clause}'"})
                return PlanExecutionReport(
                    ok=False,
                    plan_title=plan.title,
                    step_results=results,
                    final_spoken=f"Stopped at step {idx}: couldn't match '{clause}' to an active control.",
                    detail=f"Failed at step {idx}/{len(plan.steps)}",
                    total_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                )
            route = CommandRouteResult(
                "OPERATE_UI_CONTROL",
                True,
                False,
                "",
                target_id=f"aid:{matched.automation_id}" if (matched.automation_id and not matched.name) else matched.name,
            )
        else:
            # Bind step-to-step file references ("it", "the copy", "copied file") to concrete output of earlier plan step
            if step.action in {"COPY_FILE", "RENAME_FILE", "MOVE_FILE", "OPEN_FILE"} and tgt.lower() in {
                "it", "that", "that file", "copy", "the copy", "copied file", "the copied file", "result",
            } and plan_last_path:
                tgt = plan_last_path
            route = CommandRouteResult(
                action=step.action,
                permitted=True,
                used_llm=False,
                spoken_response="",
                target_id=tgt,
                secondary_target=sec,
                detailed_llm=bool(step.params.get("detailed_llm", False)),
            )

        out = action_ctrl.execute_route(
            route,
            clause,
            origin=origin,
            cancel_event=cancel_event,
            on_progress=on_progress,
        )
        if out.ok:
            cur_last = str(getattr(action_ctrl, "_last_file_path", "") or "")
            if cur_last and step.action in {"FIND_FILES", "SEARCH_FILES", "COPY_FILE", "RENAME_FILE", "MOVE_FILE", "READ_SELECTED_ITEMS"}:
                plan_last_path = cur_last
        results.append({
            "step": idx,
            "action": out.action,
            "ok": out.ok,
            "detail": out.detail,
            "spoken": out.spoken_response,
            "latency_ms": out.latency_ms,
        })
        if out.page_context is not None:
            last_page_ctx = out.page_context

        if out.cancelled:
            return PlanExecutionReport(
                ok=False,
                plan_title=plan.title,
                step_results=results,
                final_spoken=out.spoken_response or f"Cancelled at step {idx}.",
                detail=f"Cancelled at step {idx}/{len(plan.steps)}",
                cancelled=True,
                total_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
        if out.policy_blocked:
            return PlanExecutionReport(
                ok=False,
                plan_title=plan.title,
                step_results=results,
                final_spoken=out.spoken_response,
                detail=out.detail,
                policy_blocked=True,
                total_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
        if out.waiting_for_user:
            return PlanExecutionReport(
                ok=True,
                plan_title=plan.title,
                step_results=results,
                final_spoken=out.spoken_response,
                detail=out.detail,
                waiting_for_user=True,
                choices=list(out.choices or []),
                total_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )
        if not out.ok:
            return PlanExecutionReport(
                ok=False,
                plan_title=plan.title,
                step_results=results,
                final_spoken=f"Stopped at step {idx}: {out.spoken_response}",
                detail=f"Step {idx}/{len(plan.steps)} failed ({out.action}): {out.detail}",
                total_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        last_spoken = out.spoken_response or last_spoken
        if step.mutates_ui and idx < len(plan.steps):
            time.sleep(0.25)
            try:
                action_ctrl.get_active_app_context(prefer_last_opened=True)
            except Exception:
                pass

    summary_bits = [str(r["spoken"]) for r in results if r.get("spoken")]
    final_msg = " ".join(summary_bits[-2:]) if len(summary_bits) > 1 else (last_spoken or plan.announcement)
    return PlanExecutionReport(
        ok=True,
        plan_title=plan.title,
        step_results=results,
        final_spoken=final_msg,
        detail=f"Completed {len(results)}/{len(plan.steps)} step(s)",
        page_context=last_page_ctx,
        total_ms=round((time.perf_counter() - t0) * 1000.0, 1),
    )
