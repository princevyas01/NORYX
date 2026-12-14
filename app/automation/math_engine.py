"""Safe AST-only local arithmetic & spoken calculation engine with optional Calculator UI entry."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import math
import operator
import re
import time
from typing import Optional

from app.automation.window_controller import WindowController


_WORD_NUMS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
    "pi": round(math.pi, 6),
}

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


@dataclass(frozen=True)
class MathResult:
    ok: bool
    expression: str
    value_str: str
    spoken_response: str
    sent_to_calculator: bool = False
    latency_ms: float = 0.0


def _words_to_numbers(text: str) -> str:
    tokens = re.findall(r"[a-z]+|\d+(?:\.\d+)?|[\+\-\*\/\%\(\)\^\.]", text.lower())
    out: list[str] = []
    acc: Optional[int] = None
    cur = 0
    in_num = False
    for tok in tokens:
        if tok == "and" and in_num:
            continue
        if tok in _WORD_NUMS and tok != "pi":
            val = _WORD_NUMS[tok]
            in_num = True
            if val == 100:
                cur = max(1, cur) * 100
            elif val == 1000:
                acc = (acc or 0) + max(1, cur) * 1000
                cur = 0
            else:
                cur += val
            continue
        if in_num:
            out.append(str((acc or 0) + cur))
            acc = None
            cur = 0
            in_num = False
        if tok == "pi":
            out.append(str(_WORD_NUMS["pi"]))
        else:
            out.append(tok)
    if in_num:
        out.append(str((acc or 0) + cur))
    return " ".join(out)


def extract_math_expression(raw_query: str) -> Optional[str]:
    """Convert spoken or typed arithmetic into a strict math expression string, or None if not math."""
    low = (raw_query or "").strip().lower()
    if not low:
        return None
    has_math_cue = bool(
        re.search(
            r"\b(?:calculate|compute|evaluate|solve|do\s+(?:this\s+|the\s+)?calculation|calculator|math|"
            r"plus|minus|times|multiplied\s+by|multiply|divided\s+by|divide|percent\s+of|square\s+root|squared|cubed)\b",
            low,
        )
        or re.search(r"\d\s*[\+\-\*\/x×÷\^%]\s*\d", low)
    )
    if not has_math_cue:
        return None

    cleaned = re.sub(
        r"\b(?:please|can\s+you|could\s+you|hey\s+noryx|what\s+is|whats|what's|calculate|compute|evaluate|solve|"
        r"do\s+(?:this|the)\s+calculation|on\s+calculator|in\s+calculator|open\s+calculator\s+and)\b",
        " ",
        low,
    )
    cleaned = _words_to_numbers(cleaned)
    # Handle "15 percent of 800" -> "(15 / 100) * 800"
    cleaned = re.sub(r"(\d+(?:\.\d+)?)\s*(?:percent|%)\s+of\s+(\d+(?:\.\d+)?)", r"(\1/100)*\2", cleaned)
    # Handle "square root of N" -> "sqrt(N)"
    cleaned = re.sub(r"\bsquare\s+root\s+(?:of\s+)?(\d+(?:\.\d+)?|\([^\)]+\))", r"sqrt(\1)", cleaned)
    cleaned = re.sub(r"\bsquared\b", "**2", cleaned)
    cleaned = re.sub(r"\bcubed\b", "**3", cleaned)
    cleaned = re.sub(r"\bplus\b|\badded\s+to\b|\band\b(?=\s*\d)", "+", cleaned)
    cleaned = re.sub(r"\bminus\b|\bsubtract(?:ed)?(?:\s+by)?\b", "-", cleaned)
    cleaned = re.sub(r"\b(?:times|multiplied\s+by|multiply(?:\s+by)?|into)\b|\s+x\s+", "*", cleaned)
    cleaned = re.sub(r"\b(?:divided\s+by|divide(?:\s+by)?|over)\b", "/", cleaned)
    cleaned = cleaned.replace("×", "*").replace("÷", "/").replace("^", "**")
    # Also support "multiply 25 by 4" / "divide 144 by 12"
    cleaned = re.sub(r"\bby\b", "", cleaned)
    # Preserve sqrt( cleanly, strip stray English words/letters
    cleaned = re.sub(r"\bsqrt\s*\(", "__SQRT__(", cleaned)
    cleaned = re.sub(r"[a-z]+", "", cleaned)
    expr = "".join(ch for ch in cleaned if ch in "0123456789+-*/%()._SQRT ").strip()
    expr = expr.replace("__SQRT__(", "sqrt(")
    if not expr or not re.search(r"\d", expr):
        return None
    if not any(op in expr for op in ("+", "-", "*", "/", "%", "sqrt(")):
        return None
    return expr


def _safe_eval_ast(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _safe_eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_safe_eval_ast(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _safe_eval_ast(node.left)
        right = _safe_eval_ast(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 1000:
            raise ValueError("Exponent too large")
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt" and len(node.args) == 1 and not node.keywords:
        val = _safe_eval_ast(node.args[0])
        if val < 0:
            raise ValueError("Negative square root")
        return math.sqrt(val)
    raise ValueError("Unsupported expression")


def _try_send_to_open_calculator(expr: str, win_ctrl: Optional[WindowController]) -> bool:
    """If Windows Calculator is visibly open, enter simple arithmetic keystrokes into it."""
    if win_ctrl is None:
        return False
    try:
        wins = win_ctrl.enumerate_windows(exclude_own=True, timeout_s=1.2)
        calc_win = next(
            (w for w in wins if "calculator" in w.title.lower() or "calculator" in w.process_name.lower()),
            None,
        )
        if calc_win is None:
            return False
        res = win_ctrl.focus_window(calc_win, backend="win32", timeout_s=1.0)
        if not res.ok:
            return False
        import ctypes  # noqa: PLC0415

        u32 = ctypes.windll.user32
        WM_CHAR = 0x0102
        WM_KEYDOWN = 0x0100
        WM_KEYUP = 0x0101
        # Send Escape to clear prior entry, then simple calculator tokens + '='
        u32.PostMessageW(calc_win.hwnd, WM_KEYDOWN, 0x1B, 0)
        u32.PostMessageW(calc_win.hwnd, WM_KEYUP, 0x1B, 0)
        time.sleep(0.03)
        simple = expr.replace("**2", "*").replace(" ", "")
        for ch in simple:
            if ch in "0123456789+-*/.":
                u32.PostMessageW(calc_win.hwnd, WM_CHAR, ord(ch), 0)
                time.sleep(0.01)
        u32.PostMessageW(calc_win.hwnd, WM_CHAR, ord("="), 0)
        return True
    except Exception:
        return False


def evaluate_spoken_math(raw_query: str, win_ctrl: Optional[WindowController] = None) -> MathResult:
    """Safely evaluate spoken arithmetic via Python AST (zero eval/exec)."""
    t0 = time.perf_counter()
    expr = extract_math_expression(raw_query)
    if not expr:
        return MathResult(False, "", "", "I couldn't parse a calculation from that request.", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
    try:
        tree = ast.parse(expr, mode="eval")
        val = _safe_eval_ast(tree)
        if math.isnan(val) or math.isinf(val):
            raise ValueError("Out of range")
        if abs(val - round(val)) < 1e-9:
            val_str = str(int(round(val)))
        else:
            val_str = f"{val:.6f}".rstrip("0").rstrip(".")
        sent_calc = _try_send_to_open_calculator(expr, win_ctrl)
        spoken = f"The answer is {val_str}."
        return MathResult(True, expr, val_str, spoken, sent_to_calculator=sent_calc, latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
    except ZeroDivisionError:
        return MathResult(False, expr, "", "You cannot divide by zero.", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
    except Exception as exc:
        return MathResult(False, expr, "", f"I couldn't evaluate that calculation safely: {exc}", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
