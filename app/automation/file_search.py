"""On-demand read-only local file and folder search strictly within permitted roots."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import threading
import time
from typing import Dict, Iterable, List, Optional, Sequence

from app.security.policy_engine import PermissionRequest, PolicyEngine, is_path_within_roots, is_sensitive_path


_SKIP_DIR_NAMES = frozenset({
    ".venv",
    "venv",
    ".env",
    "node_modules",
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "$recycle.bin",
    "system volume information",
    ".toolchain",
    "_internal",
    "site-packages",
})

_DOC_EXTENSIONS = frozenset({".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".xlsx", ".csv", ".pptx"})

_EXT_KEYWORDS: Dict[str, tuple[str, ...]] = {
    ".pdf": ("pdf", "pdfs"),
    ".docx": ("word", "docx", "doc"),
    ".doc": ("word", "doc"),
    ".txt": ("text", "txt"),
    ".md": ("markdown", "md"),
    ".xlsx": ("excel", "spreadsheet", "xlsx"),
    ".pptx": ("powerpoint", "presentation", "slides", "pptx"),
}

_STOP_TOKENS = frozenset({
    "find", "locate", "search", "open", "show", "me", "my", "the", "a", "an",
    "file", "files", "document", "documents", "folder", "directory", "in", "on", "from",
    "latest", "newest", "most", "recent", "please", "can", "you", "for",
    "where", "is", "cant", "can't", "cannot", "able", "unable", "which", "that",
    "called", "named", "about", "missing", "lost", "help",
})


@dataclass(frozen=True)
class FileMatchItem:
    """Single read-only discovered file or folder candidate."""

    index: int
    name: str
    full_path: str
    is_dir: bool
    size_bytes: int
    modified_ts: float
    modified_label: str
    score: float


@dataclass(frozen=True)
class FileSearchResult:
    """Structured result of an on-demand search or safe open operation."""

    ok: bool
    action: str
    query: str
    message: str
    matches: List[FileMatchItem]
    ambiguous: bool = False
    opened_path: str = ""
    cancelled: bool = False
    latency_ms: float = 0.0


def _format_mtime(ts: float) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except Exception:
        return ""


def _resolve_root_hint(query_low: str, roots: Sequence[Path], known_folders: Dict[str, Path]) -> Optional[Path]:
    for label in ("downloads", "documents", "desktop", "pictures", "music", "videos"):
        if re.search(rf"\b{label}\b", query_low):
            kf = known_folders.get(label.title())
            if kf is not None and is_path_within_roots(kf, roots):
                return kf
            for r in roots:
                if r.name.lower() == label:
                    return r
    for r in roots:
        if r.name.lower() in query_low and len(r.name) >= 3:
            return r
    return None


def search_local_files(
    raw_query: str,
    roots: Sequence[Path],
    policy: PolicyEngine,
    *,
    known_folders: Optional[Dict[str, Path]] = None,
    origin: str = "authenticated_owner",
    cancel_event: Optional[threading.Event] = None,
    max_depth: int = 6,
    max_entries: int = 24000,
    max_results: int = 8,
) -> FileSearchResult:
    """Search permitted local folders on demand (read-only metadata only; never reads file contents)."""
    t0 = time.perf_counter()
    query = (raw_query or "").strip()
    perm = policy.authorize(
        PermissionRequest(
            action="FIND_FILES",
            target=query,
            raw_utterance=query,
            origin=origin,
        )
    )
    if not perm.allowed:
        return FileSearchResult(False, "BLOCKED_POLICY", query, perm.reason, [])

    if not roots:
        return FileSearchResult(False, "FIND_FILES", query, "No permitted local search folders are configured.", [])

    q_low = re.sub(r"[\.\!\?,]+$", "", query.lower()).strip()
    kf_map = known_folders or {}

    # Detect explicit "open/find/locate <Known> [folder]" intent (works with or without the word "folder"!)
    kf_aliases = {
        "downloads": "Downloads",
        "download": "Downloads",
        "documents": "Documents",
        "document": "Documents",
        "docs": "Documents",
        "desktop": "Desktop",
        "pictures": "Pictures",
        "photos": "Pictures",
        "music": "Music",
        "videos": "Videos",
        "screenshots": "Screenshots",
    }
    m_folder = re.search(r"\b(?:open|find|locate|show(?:\s+me)?)\s+(?:my\s+|the\s+)?(.+?)(?:\s+(?:folder|directory))?$", q_low)
    has_folder_kw = bool(re.search(r"\b(?:folder|directory)\b", q_low))
    if m_folder:
        folder_name = re.sub(r"\s+", " ", m_folder.group(1)).strip()
        is_open_cmd = q_low.startswith(("open ", "show "))
        mapped_lbl = kf_aliases.get(folder_name)
        named_cands = [(r.name.lower(), r) for r in roots] + [
            (_lbl.lower(), kp) for _lbl, kp in kf_map.items() if is_path_within_roots(kp, roots)
        ]
        if mapped_lbl == "Screenshots" and "Pictures" in kf_map:
            sc_dir = kf_map["Pictures"] / "Screenshots"
            if sc_dir.is_dir() and is_path_within_roots(sc_dir, roots):
                named_cands.append(("screenshots", sc_dir))
        for lbl, cand in named_cands:
            if (cand.name.lower() == folder_name or lbl == folder_name or (mapped_lbl and lbl == mapped_lbl.lower())) and cand.is_dir():
                if is_open_cmd and (has_folder_kw or folder_name in kf_aliases or cand.name.lower() == folder_name):
                    return open_local_target(str(cand), policy, origin=origin, is_dir=True, latency_base_ms=(time.perf_counter() - t0) * 1000.0)
                if has_folder_kw:
                    st = cand.stat()
                    item = FileMatchItem(1, cand.name, str(cand), True, 0, float(st.st_mtime), _format_mtime(float(st.st_mtime)), 120.0)
                    return FileSearchResult(
                        True,
                        "FIND_FILES",
                        query,
                        f"Located the {cand.name} folder. Say open option 1 or click it in the Control Center to open it.",
                        [item],
                        ambiguous=False,
                        latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    )

    wants_folder_only = any(w in q_low for w in ("folder", "directory"))
    wants_latest = any(w in q_low for w in ("latest", "newest", "most recent"))
    wants_recent_list = "recent document" in q_low or "recent file" in q_low

    ext_filter: Optional[str] = None
    for ext, kws in _EXT_KEYWORDS.items():
        if any(re.search(rf"\b{re.escape(k)}\b", q_low) for k in kws):
            ext_filter = ext
            break

    hint_root = _resolve_root_hint(q_low, roots, kf_map)
    if hint_root is not None:
        active_roots = [hint_root]
    else:
        priority_names = {"downloads": 0, "documents": 1, "dokumen": 1, "desktop": 2, "pictures": 3, "gambar": 3, "music": 4, "videos": 5}
        active_roots = sorted(
            list(roots),
            key=lambda p: (
                2 if p.name.lower() == "onedrive" else (0 if p.name.lower() in priority_names else 1),
                priority_names.get(p.name.lower(), 50),
            ),
        )

    raw_tokens = [tok for tok in re.findall(r"[a-z0-9_.-]+", q_low) if len(tok) >= 2]
    search_tokens = [
        tok for tok in raw_tokens
        if tok not in _STOP_TOKENS
        and (hint_root is None or tok != hint_root.name.lower())
        and (ext_filter is None or tok not in _EXT_KEYWORDS.get(ext_filter, ()))
    ]

    if wants_recent_list and not search_tokens and ext_filter is None:
        doc_roots = [r for r in active_roots if r.name.lower() in {"documents", "downloads", "desktop"}] or active_roots
        active_roots = doc_roots

    raw_hits: List[tuple[float, int, str, bool, int, float]] = []
    search_deadline = t0 + 4.5
    per_root_cap = max(2500, max_entries // max(1, len(active_roots)))

    # Level-by-level (breadth-first) traversal across ALL active roots; deduplicate dirs (e.g. OneDrive children)
    from collections import deque  # noqa: PLC0415

    seen_dirs: set[str] = set()
    queues: List[tuple[Path, "deque[tuple[Path, int]]", int]] = []
    for root in active_roots:
        if root.is_dir() and not is_sensitive_path(root):
            try:
                rkey = str(root.resolve(strict=False)).lower()
            except OSError:
                rkey = str(root).lower()
            if rkey not in seen_dirs:
                seen_dirs.add(rkey)
                queues.append((root, deque([(root, 0)]), 0))

    scanned = 0
    exact_hit_found = False
    while any(q for _, q, cnt in queues if cnt < per_root_cap) and scanned < max_entries:
        if cancel_event is not None and cancel_event.is_set():
            return FileSearchResult(False, "SEARCH_FILES", query, "File search cancelled.", [], cancelled=True, latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
        if time.perf_counter() >= search_deadline:
            break
        for idx_q in range(len(queues)):
            root, q, root_cnt = queues[idx_q]
            if not q or root_cnt >= per_root_cap or time.perf_counter() >= search_deadline:
                continue
            cur_path, depth = q.popleft()
            if cancel_event is not None and cancel_event.is_set():
                return FileSearchResult(False, "SEARCH_FILES", query, "File search cancelled.", [], cancelled=True, latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
            try:
                entries = list(os.scandir(cur_path))
            except OSError:
                continue

            sub_dirs: List[os.DirEntry[str]] = []
            for ent in entries:
                scanned += 1
                root_cnt += 1
                if scanned % 64 == 0 and cancel_event is not None and cancel_event.is_set():
                    return FileSearchResult(False, "SEARCH_FILES", query, "File search cancelled.", [], cancelled=True, latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
                en_name = ent.name
                if en_name.startswith("."):
                    continue
                fp = Path(ent.path)
                try:
                    is_d = ent.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_d:
                    d_low = en_name.lower()
                    if d_low in _SKIP_DIR_NAMES or (d_low in {"dist", "build"} and ((cur_path / "app").is_dir() or (cur_path / "NORYX.spec").is_file())):
                        continue
                    if is_sensitive_path(fp) or not is_path_within_roots(fp, roots):
                        continue
                    try:
                        dkey = str(fp.resolve(strict=False)).lower()
                    except OSError:
                        dkey = str(fp).lower()
                    if dkey in seen_dirs:
                        continue
                    seen_dirs.add(dkey)
                    if depth + 1 < max_depth:
                        sub_dirs.append(ent)
                    if wants_folder_only or search_tokens:
                        if not search_tokens and not wants_folder_only:
                            continue
                        if search_tokens and not all(tok in d_low for tok in search_tokens):
                            continue
                        try:
                            st = ent.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        score = 110.0 - depth * 4.0 + (15.0 if m_folder and d_low == m_folder.group(1) else 0.0)
                        raw_hits.append((score, 1 if wants_folder_only else 0, str(fp), True, 0, float(st.st_mtime)))
                elif not wants_folder_only:
                    if is_sensitive_path(fp):
                        continue
                    ext = fp.suffix.lower()
                    if ext_filter is not None and ext != ext_filter:
                        continue
                    if wants_recent_list and not search_tokens and ext_filter is None and ext not in _DOC_EXTENSIONS:
                        continue
                    fn_low = en_name.lower()
                    stem_low = fp.stem.lower()
                    if search_tokens:
                        matched_toks = sum(1 for tok in search_tokens if tok in fn_low)
                        if matched_toks == 0:
                            continue
                        if len(search_tokens) > 1 and (matched_toks / len(search_tokens)) < 0.5:
                            continue
                    elif not wants_latest and not wants_recent_list and ext_filter is None:
                        continue
                    if not is_path_within_roots(fp, roots):
                        continue
                    try:
                        st = ent.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    phrase = " ".join(search_tokens)
                    score = 0.0
                    if phrase and (fn_low == phrase or stem_low == phrase):
                        score += 120.0
                        exact_hit_found = True
                    elif phrase and phrase in stem_low:
                        score += 85.0
                    if search_tokens:
                        score += 45.0 * (sum(1 for t in search_tokens if t in fn_low) / len(search_tokens))
                    if ext_filter is not None and ext == ext_filter:
                        score += 20.0
                    score -= depth * 2.5
                    raw_hits.append((score, 0, str(fp), False, int(st.st_size), float(st.st_mtime)))
            if root_cnt < per_root_cap:
                for sd_ent in sub_dirs:
                    q.append((Path(sd_ent.path), depth + 1))
            queues[idx_q] = (root, q, root_cnt)
        if exact_hit_found and not wants_latest and len(raw_hits) >= 1:
            break

    if not raw_hits:
        return FileSearchResult(
            False,
            "FIND_FILES",
            query,
            "I couldn't find any matching files in your permitted folders.",
            [],
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    if wants_latest or wants_recent_list:
        raw_hits.sort(key=lambda h: (h[5], h[0]), reverse=True)
    else:
        raw_hits.sort(key=lambda h: (h[0], h[5]), reverse=True)

    # Deduplicate resolved paths
    dedup: List[FileMatchItem] = []
    seen_p: set[str] = set()
    for score, _prio, fpath, is_d, sz, mtime in raw_hits:
        key = fpath.lower()
        if key in seen_p:
            continue
        seen_p.add(key)
        dedup.append(
            FileMatchItem(
                index=len(dedup) + 1,
                name=Path(fpath).name,
                full_path=fpath,
                is_dir=is_d,
                size_bytes=sz,
                modified_ts=mtime,
                modified_label=_format_mtime(mtime),
                score=round(score, 1),
            )
        )
        if len(dedup) >= max_results:
            break

    lat = round((time.perf_counter() - t0) * 1000.0, 1)

    if wants_recent_list:
        spoken_names = ", ".join(m.name for m in dedup[:3])
        return FileSearchResult(
            True,
            "SHOW_RECENT_DOCUMENTS",
            query,
            f"I found {len(dedup)} recent document{'s' if len(dedup) != 1 else ''}: {spoken_names}. Select one if you'd like me to open it.",
            dedup,
            ambiguous=(len(dedup) > 1),
            latency_ms=lat,
        )

    if len(dedup) == 1 or wants_latest:
        top = dedup[0]
        if wants_latest and not wants_recent_list:
            # Even for "latest", if command says "Find the latest PDF", report clearly & offer quick open / if "Open latest..." open cleanly
            if q_low.startswith("open "):
                return open_local_target(top.full_path, policy, origin=origin, is_dir=top.is_dir, extra_matches=dedup, latency_base_ms=lat)
            return FileSearchResult(
                True,
                "FIND_FILES",
                query,
                f"The latest match is {top.name} ({top.modified_label}). Say open option 1 or select it in the Control Center to open it.",
                dedup,
                ambiguous=(len(dedup) > 1),
                latency_ms=lat,
            )
        if len(dedup) == 1:
            if q_low.startswith("open ") or top.is_dir:
                return open_local_target(top.full_path, policy, origin=origin, is_dir=top.is_dir, extra_matches=dedup, latency_base_ms=lat)
            return FileSearchResult(
                True,
                "FIND_FILES",
                query,
                f"I found {top.name}. Say open option 1 or click it in the Control Center to open it.",
                dedup,
                ambiguous=False,
                latency_ms=lat,
            )

    # Multiple matches: NEVER guess between similarly named files — ask the user!
    preview_opts = "; ".join(f"option {m.index}: {m.name}" for m in dedup[:4])
    return FileSearchResult(
        True,
        "FIND_FILES",
        query,
        f"I found {len(dedup)} matching items: {preview_opts}. Which one would you like?",
        dedup,
        ambiguous=True,
        latency_ms=lat,
    )


def open_local_target(
    path_str: str,
    policy: PolicyEngine,
    *,
    origin: str = "authenticated_owner",
    is_dir: Optional[bool] = None,
    extra_matches: Optional[List[FileMatchItem]] = None,
    latency_base_ms: float = 0.0,
) -> FileSearchResult:
    """Validate and open a local file or folder cleanly using PolicyEngine + Win32 ShellExecute."""
    t0 = time.perf_counter()
    p = Path(os.path.expandvars((path_str or "").strip())).resolve(strict=False)
    is_folder = p.is_dir() if is_dir is None else bool(is_dir)
    action = "OPEN_FOLDER" if is_folder else "OPEN_FILE"

    decision = policy.authorize(
        PermissionRequest(action=action, target=str(p), origin=origin)
    )
    if not decision.allowed:
        return FileSearchResult(
            False,
            "BLOCKED_POLICY",
            str(p),
            decision.reason,
            list(extra_matches or []),
            latency_ms=round(latency_base_ms + (time.perf_counter() - t0) * 1000.0, 1),
        )

    try:
        if is_folder:
            import subprocess  # noqa: PLC0415

            cflags = int(getattr(subprocess, "DETACHED_PROCESS", 0)) | int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            subprocess.Popen(
                [r"C:\Windows\explorer.exe", str(p)],
                shell=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                close_fds=True,
                creationflags=cflags,
            )
        else:
            os.startfile(str(p))  # noqa: S606
    except Exception as exc:
        return FileSearchResult(
            False,
            action,
            str(p),
            f"Failed to open {p.name}: {exc}",
            list(extra_matches or []),
            latency_ms=round(latency_base_ms + (time.perf_counter() - t0) * 1000.0, 1),
        )

    item = FileMatchItem(
        index=1,
        name=p.name,
        full_path=str(p),
        is_dir=is_folder,
        size_bytes=0 if is_folder else p.stat().st_size,
        modified_ts=float(p.stat().st_mtime),
        modified_label=_format_mtime(float(p.stat().st_mtime)),
        score=100.0,
    )
    return FileSearchResult(
        True,
        action,
        str(p),
        f"Opening {p.name}.",
        list(extra_matches or [item]),
        ambiguous=False,
        opened_path=str(p),
        latency_ms=round(latency_base_ms + (time.perf_counter() - t0) * 1000.0, 1),
    )
