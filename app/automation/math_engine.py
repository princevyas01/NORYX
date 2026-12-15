"""Safe AST + Decimal local math, percentages, roots, powers, chained results, and unit conversions."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import math
import operator
import re
import time
from typing import Dict, Optional

from app.automation import ui_inspector
from app.automation.window_controller import WindowController


_WORD_NUMS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
    "pi": round(math.pi, 8),
}

_UNIT_FACTORS: Dict[tuple[str, str], tuple[str, float]] = {
    ("km", "miles"): ("miles", 0.621371),
    ("kilometers", "miles"): ("miles", 0.621371),
    ("kilometres", "miles"): ("miles", 0.621371),
    ("miles", "km"): ("kilometers", 1.60934),
    ("miles", "kilometers"): ("kilometers", 1.60934),
    ("meters", "feet"): ("feet", 3.28084),
    ("metres", "feet"): ("feet", 3.28084),
    ("feet", "meters"): ("meters", 0.3048),
    ("kg", "pounds"): ("pounds", 2.20462),
    ("kilograms", "pounds"): ("pounds", 2.20462),
    ("pounds", "kg"): ("kilograms", 0.453592),
    ("gb", "mb"): ("megabytes", 1024.0),
    ("mb", "gb"): ("gigabytes", 1.0 / 1024.0),
    ("hours", "minutes"): ("minutes", 60.0),
    ("minutes", "seconds"): ("seconds", 60.0),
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

_LAST_CALC_VALUE: Optional[str] = None


@dataclass(frozen=True)
class MathResult:
    ok: bool
    expression: str
    value_str: str
    spoken_response: str
    sent_to_calculator: bool = False
    verified_in_calc_ui: bool = False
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


def _try_unit_conversion(raw_query: str) -> Optional[MathResult]:
    low = re.sub(r"[\?\.\!]+$", "", (raw_query or "").strip().lower())
    low = re.sub(r"^(?:convert|calculate|what\s+is)\s+", "", low).strip()
    m = re.match(
        r"^(\d+(?:\.\d+)?)\s+(celsius|fahrenheit|km|kilometers|kilometres|miles|meters|metres|feet|kg|kilograms|pounds|gb|mb|hours|minutes)\s+(?:to|in|into|as)\s+"
        r"(celsius|fahrenheit|km|kilometers|kilometres|miles|meters|metres|feet|kg|kilograms|pounds|gb|mb|hours|minutes|seconds)$",
        low,
    )
    if not m:
        return None
    val = float(m.group(1))
    u1, u2 = m.group(2), m.group(3)
    if u1 == "celsius" and u2 == "fahrenheit":
        res = (val * 9.0 / 5.0) + 32.0
        vstr = f"{res:.2f}".rstrip("0").rstrip(".")
        return MathResult(True, f"{val} C -> F", vstr, f"{m.group(1)} degrees Celsius is {vstr} degrees Fahrenheit.")
    if u1 == "fahrenheit" and u2 == "celsius":
        res = (val - 32.0) * 5.0 / 9.0
        vstr = f"{res:.2f}".rstrip("0").rstrip(".")
        return MathResult(True, f"{val} F -> C", vstr, f"{m.group(1)} degrees Fahrenheit is {vstr} degrees Celsius.")
    pair = _UNIT_FACTORS.get((u1, u2))
    if pair is None:
        return None
    label, factor = pair
    res = val * factor
    vstr = f"{res:.4f}".rstrip("0").rstrip(".")
    return MathResult(True, f"{val} {u1} -> {u2}", vstr, f"{m.group(1)} {u1} equals {vstr} {label}.")


def extract_math_expression(raw_query: str, *, previous_value: Optional[str] = None) -> Optional[str]:
    """Convert spoken or typed arithmetic into a strict AST-safe expression string."""
    low = (raw_query or "").strip().lower()
    if not low:
        return None
    if _try_unit_conversion(low) is not None:
        return "__UNIT_CONV__"

    if previous_value and re.search(r"\b(?:that|previous\s+result|last\s+answer|it)\b", low):
        low = re.sub(r"\b(?:that|previous\s+result|last\s+answer|it)\b", previous_value, low)

    has_math_cue = bool(
        re.search(
            r"\b(?:calculate|compute|evaluate|solve|do\s+(?:this\s+|the\s+)?calculation|calculator|math|"
            r"plus|minus|times|multiplied\s+by|multiply|divided\s+by|divide|percent\s+of|square\s+root|squared|cubed|to\s+the\s+power)\b",
            low,
        )
        or re.search(r"\d\s*[\+\-\*\/x×÷\^%]\s*\d", low)
    )
    if not has_math_cue:
        return None

    cleaned = _words_to_numbers(low)
    cleaned = cleaned.replace(",", "")
    cleaned = re.sub(r"(\d+(?:\.\d+)?)\s*(?:percent|%)\s+of\s+(\d+(?:\.\d+)?)", r"(\1/100)*\2", cleaned)
    cleaned = re.sub(r"\b(?:the\s+)?square\s+root\s+of\s+(\d+(?:\.\d+)?)", r"sqrt(\1)", cleaned)
    cleaned = re.sub(r"\bsquared\b", "**2", cleaned)
    cleaned = re.sub(r"\bcubed\b", "**3", cleaned)
    cleaned = re.sub(r"\b(?:to\s+the\s+power\s+of|raised\s+to)\b", "**", cleaned)
    cleaned = re.sub(r"\bmultiply\s+(\d+(?:\.\d+)?|\([^\)]+\))\s+(?:by|with)\s+(\d+(?:\.\d+)?|\([^\)]+\))", r"\1*\2", cleaned)
    cleaned = re.sub(r"\bdivide\s+(\d+(?:\.\d+)?|\([^\)]+\))\s+by\s+(\d+(?:\.\d+)?|\([^\)]+\))", r"\1/\2", cleaned)
    cleaned = re.sub(r"\badd\s+(\d+(?:\.\d+)?|\([^\)]+\))\s+(?:to|and)\s+(\d+(?:\.\d+)?|\([^\)]+\))", r"\1+\2", cleaned)
    cleaned = re.sub(r"\bsubtract\s+(\d+(?:\.\d+)?|\([^\)]+\))\s+from\s+(\d+(?:\.\d+)?|\([^\)]+\))", r"\2-\1", cleaned)
    cleaned = re.sub(r"\bplus\b|\badded\s+to\b|\band\b(?=\s*\d)", "+", cleaned)
    cleaned = re.sub(r"\bminus\b|\bsubtract(?:ed)?(?:\s+by)?\b", "-", cleaned)
    cleaned = re.sub(r"\b(?:times|multiplied\s+by|multiply(?:\s+by)?|into)\b|\s+x\s+", "*", cleaned)
    cleaned = re.sub(r"\b(?:divided\s+by|divide(?:\s+by)?|over)\b", "/", cleaned)
    cleaned = cleaned.replace("×", "*").replace("÷", "/").replace("^", "**")
    cleaned = re.sub(r"\bby\b", "", cleaned)
    cleaned = re.sub(r"\bsqrt\s*\(", "__SQRT__(", cleaned)
    cleaned = re.sub(r"[a-z]+", "", cleaned)
    expr = "".join(ch for ch in cleaned if ch in "0123456789+-*/%()._SQRT ").strip()
    expr = expr.replace("__SQRT__(", "sqrt(")
    if not expr or not re.search(r"\d", expr):
        return None
    if not any(op in expr for op in ("+", "-", "*", "/", "%", "sqrt(")):
        return None
    return expr


def _safe_eval_ast(node: ast.AST) -> Decimal:
    if isinstance(node, ast.Expression):
        return _safe_eval_ast(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return Decimal(str(node.value))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_safe_eval_ast(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        left = _safe_eval_ast(node.left)
        right = _safe_eval_ast(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > Decimal("200"):
                raise ValueError("Exponent too large")
            if right == right.to_integral_value():
                return left ** int(right)
            return Decimal(str(math.pow(float(left), float(right))))
        return _BIN_OPS[type(node.op)](left, right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "sqrt" and len(node.args) == 1 and not node.keywords:
        val = _safe_eval_ast(node.args[0])
        if val < 0:
            raise ValueError("Negative square root")
        return val.sqrt()
    raise ValueError("Unsupported expression")


_CALC_CHAR_IDS = {
    "0": "num0Button", "1": "num1Button", "2": "num2Button", "3": "num3Button",
    "4": "num4Button", "5": "num5Button", "6": "num6Button", "7": "num7Button",
    "8": "num8Button", "9": "num9Button", ".": "decimalSeparatorButton",
    "+": "plusButton", "-": "minusButton", "*": "multiplyButton", "/": "divideButton",
    "=": "equalButton", "%": "percentButton",
}


def build_calculator_button_sequence(expr: str, expected_val: str) -> Optional[List[str]]:
    """Map an expression into Windows Calculator UIA button IDs when sequential evaluation matches."""
    simple = re.sub(r"\s+", "", str(expr or ""))
    # Convert percentage helper pattern "(A/100)*B" -> "A/100*B" for exact sequential calc flow
    m_pct = re.fullmatch(r"\((\d+(?:\.\d+)?)/100\)\*(\d+(?:\.\d+)?)", simple)
    if m_pct:
        simple = f"{m_pct.group(1)}/100*{m_pct.group(2)}"
    if not re.fullmatch(r"\d+(?:\.\d+)?(?:[\+\-\*\/]\d+(?:\.\d+)?)+", simple):
        return None
    tokens = re.findall(r"\d+(?:\.\d+)?|[\+\-\*\/]", simple)
    if len(tokens) < 3 or len(tokens) % 2 == 0:
        return None
    try:
        cur = Decimal(tokens[0])
        for i in range(1, len(tokens), 2):
            op = tokens[i]
            rhs = Decimal(tokens[i + 1])
            if op == "+":
                cur = cur + rhs
            elif op == "-":
                cur = cur - rhs
            elif op == "*":
                cur = cur * rhs
            elif op == "/":
                if rhs == 0:
                    return None
                cur = cur / rhs
        exp_dec = Decimal(str(expected_val).replace(",", ""))
        if abs(cur - exp_dec) > Decimal("0.0001"):
            return None
    except Exception:
        return None

    seq: List[str] = []
    for ch in simple + "=":
        aid = _CALC_CHAR_IDS.get(ch)
        if not aid:
            return None
        seq.append(aid)
    return seq


def _try_operate_calculator_uia(expr: str, expected_val: str, win_ctrl: Optional[WindowController]) -> tuple[bool, bool]:
    """Operate open Windows Calculator via single-pass UIA button Invoke() and verify CalculatorResults."""
    if win_ctrl is None:
        return False, False
    button_ids = build_calculator_button_sequence(expr, expected_val)
    if not button_ids:
        return False, False
    try:
        wins = win_ctrl.enumerate_windows(exclude_own=True, timeout_s=1.2)
        calc_win = next(
            (w for w in wins if "calculator" in w.title.lower() or "calculator" in w.process_name.lower()),
            None,
        )
        if calc_win is None:
            return False, False
        win_ctrl.focus_window(calc_win, backend="uia", timeout_s=0.9)
        sent, timed_out, disp = ui_inspector.operate_calculator_uia_fast(
            calc_win.hwnd,
            button_ids,
            timeout_s=2.4,
        )
        if timed_out or not sent:
            return False, False
        if disp:
            clean_disp = disp.lower().replace("display is", "").replace(",", "").strip()
            verified = clean_disp == expected_val or clean_disp.startswith(expected_val)
            if not verified:
                try:
                    verified = abs(Decimal(clean_disp) - Decimal(str(expected_val).replace(",", ""))) <= Decimal("0.0001")
                except Exception:
                    verified = False
            return True, verified
        return True, False
    except Exception:
        pass
    return False, False


def _format_decimal(val: Decimal) -> str:
    if val == val.to_integral_value():
        return str(int(val))
    q = val.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP).normalize()
    s = format(q, "f").rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def evaluate_spoken_math(
    raw_query: str,
    win_ctrl: Optional[WindowController] = None,
    *,
    previous_value: Optional[str] = None,
) -> MathResult:
    """Safely evaluate spoken arithmetic via Decimal + AST (zero eval/exec) and verify in Calculator."""
    global _LAST_CALC_VALUE
    t0 = time.perf_counter()

    conv = _try_unit_conversion(raw_query)
    if conv is not None:
        _LAST_CALC_VALUE = conv.value_str
        return MathResult(
            True,
            conv.expression,
            conv.value_str,
            conv.spoken_response,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    prev = previous_value if previous_value is not None else _LAST_CALC_VALUE
    expr = extract_math_expression(raw_query, previous_value=prev)
    if not expr or expr == "__UNIT_CONV__":
        return MathResult(False, "", "", "I couldn't parse a calculation from that request.", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
    try:
        tree = ast.parse(expr, mode="eval")
        val = _safe_eval_ast(tree)
        val_str = _format_decimal(val)
        _LAST_CALC_VALUE = val_str
        sent_calc, verified_ui = _try_operate_calculator_uia(expr, val_str, win_ctrl)
        spoken = f"The answer is {val_str}."
        return MathResult(
            True,
            expr,
            val_str,
            spoken,
            sent_to_calculator=sent_calc,
            verified_in_calc_ui=verified_ui,
            latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )
    except (ZeroDivisionError, InvalidOperation):
        return MathResult(False, expr, "", "You cannot divide by zero or evaluate an undefined number.", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
    except Exception as exc:
        return MathResult(False, expr, "", f"I couldn't evaluate that calculation safely: {exc}", latency_ms=round((time.perf_counter() - t0) * 1000.0, 1))
