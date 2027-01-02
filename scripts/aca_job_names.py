"""Azure Container Apps job-name guard (R170). Offline; no Azure access.

Azure accepts a Container Apps job name only if it is 2-32 characters of
lowercase letters, digits and hyphens, starts with a letter, ends with a
letter or digit, and has no "--". What-if does not catch a too-long name
(Dec 12, 2026: the 5.0.1 copy job); Provider Validate and apply do. This
module refuses such names before deployment.

Two checks:
  check_name(name)         one concrete name, for scripts that create jobs
  check_infra(directory)   every Microsoft.App/jobs resource in the Bicep files,
                           using the longest value each name can take

Command line:
  python scripts/aca_job_names.py name <job-name>
  python scripts/aca_job_names.py infra [infra-dir]
Exit 0 = pass, 2 = refused.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

MIN_LEN, MAX_LEN = 2, 32
_SHAPE = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")


def check_name(name: str) -> list[str]:
    """Problems with one concrete job name; an empty list means Azure accepts it."""
    if not isinstance(name, str):
        return ["name is not a string"]
    problems = []
    if not MIN_LEN <= len(name) <= MAX_LEN:
        problems.append(f"length {len(name)} is outside {MIN_LEN}-{MAX_LEN}")
    if not _SHAPE.match(name):
        problems.append("must be lowercase letters, digits and hyphens, start with a letter "
                        "and end with a letter or digit")
    if "--" in name:
        problems.append("must not contain '--'")
    return problems


class Unbounded(ValueError):
    """A name part whose longest value can't be determined from the template."""


@dataclass(frozen=True)
class JobName:
    file: str
    resource: str
    expression: str
    longest: str
    problems: tuple[str, ...]


_RESOURCE = re.compile(r"^resource\s+(\w+)\s+'Microsoft\.App/jobs@[^']+'\s*=\s*(.*)$", re.M)
_FOR = re.compile(r"\[\s*for\s+(\w+)\s+in\s+(\w+)\s*:")
_STRING = re.compile(r"'((?:[^'\\]|\\.)*)'")


def _param_block(text: str, name: str):
    """Decorators and declaration of `param <name>` (decorators may span lines)."""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.match(rf"^param\s+{re.escape(name)}\s+\w+", line):
            j = i - 1
            decorators = []
            while j >= 0 and (lines[j].lstrip().startswith("@") or lines[j].strip() == ""):
                if lines[j].strip():
                    decorators.append(lines[j].strip())
                j -= 1
            return decorators, line
    return None


def _var_value(text: str, name: str):
    m = re.search(rf"^var\s+{re.escape(name)}\s*=\s*", text, re.M)
    if not m:
        return None
    rest = text[m.end():]
    if rest.startswith("'"):
        s = _STRING.match(rest)
        return ("string", s.group(1)) if s else None
    if rest.startswith("["):
        depth, k = 0, 0
        for k, ch in enumerate(rest):
            depth += ch == "["
            depth -= ch == "]"
            if depth == 0:
                break
        return ("array", rest[:k + 1])
    return None


def _longest_param(text: str, name: str, depth: int) -> str:
    found = _param_block(text, name)
    if not found:
        raise Unbounded(f"'{name}' is not a param or var in this file")
    decorators, declaration = found
    for d in decorators:
        if d.startswith("@allowed("):
            values = _STRING.findall(d)
            if not values:
                raise Unbounded(f"param '{name}': @allowed has no string values")
            return max(values, key=len)
    for d in decorators:
        m = re.match(r"@maxLength\((\d+)\)", d)
        if m:
            return "a" * int(m.group(1))
    raise Unbounded(f"param '{name}' has no @allowed or @maxLength, so its length is unbounded")


def _longest_loop_field(text: str, array: str, field: str) -> str:
    value = _var_value(text, array)
    if not value or value[0] != "array":
        raise Unbounded(f"loop source '{array}' is not a literal array")
    values = re.findall(rf"\b{re.escape(field)}\s*:\s*'([^']*)'", value[1])
    if not values:
        raise Unbounded(f"'{array}' has no literal '{field}' values")
    return max(values, key=len)


def _longest_expr(expr: str, text: str, loops: dict, depth: int = 0) -> str:
    if depth > 8:
        raise Unbounded("expression nests too deeply")
    expr = expr.strip()
    m = re.fullmatch(r"take\(\s*(.+?)\s*,\s*(\d+)\s*\)", expr)
    if m:
        inner = _longest_expr(m.group(1), text, loops, depth + 1)
        return inner[: int(m.group(2))]
    m = re.fullmatch(r"(\w+)\.(\w+)", expr)
    if m and m.group(1) in loops:
        return _longest_loop_field(text, loops[m.group(1)], m.group(2))
    if re.fullmatch(r"\w+", expr):
        value = _var_value(text, expr)
        if value and value[0] == "string":
            return _longest_template(value[1], text, loops, depth + 1)
        return _longest_param(text, expr, depth + 1)
    raise Unbounded(f"can't bound the expression '{expr}'")


def _longest_template(template: str, text: str, loops: dict, depth: int = 0) -> str:
    out, i = [], 0
    while i < len(template):
        if template.startswith("${", i):
            end = template.index("}", i)
            out.append(_longest_expr(template[i + 2:end], text, loops, depth + 1))
            i = end + 1
        else:
            out.append(template[i])
            i += 1
    return "".join(out)


def job_names(text: str, file: str = "<bicep>") -> list[JobName]:
    results = []
    for m in _RESOURCE.finditer(text):
        symbol, head = m.group(1), m.group(2)
        loops = {f.group(1): f.group(2) for f in _FOR.finditer(head)}
        body = text[m.end():]
        n = re.search(r"^\s*name:\s*(.+?)\s*$", body, re.M)
        if not n:
            results.append(JobName(file, symbol, "", "", ("no name property found",)))
            continue
        expr = n.group(1)
        try:
            if expr.startswith("'") and expr.endswith("'"):
                longest = _longest_template(expr[1:-1], text, loops)
            else:
                longest = _longest_expr(expr, text, loops)
        except Unbounded as e:
            results.append(JobName(file, symbol, expr, "", (str(e),)))
            continue
        results.append(JobName(file, symbol, expr, longest, tuple(check_name(longest))))
    return results


def check_infra(directory: Path) -> list[JobName]:
    found = []
    for path in sorted(Path(directory).glob("*.bicep")):
        found.extend(job_names(path.read_text(encoding="utf-8"), path.name))
    return found


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "name":
        problems = check_name(argv[1])
        print("PASS" if not problems else "REFUSED: " + "; ".join(problems))
        return 0 if not problems else 2
    if argv and argv[0] == "infra" and len(argv) <= 2:
        directory = Path(argv[1]) if len(argv) == 2 else Path(__file__).resolve().parents[1] / "infra"
        results = check_infra(directory)
        bad = [r for r in results if r.problems]
        for r in results:
            status = "REFUSED" if r.problems else "PASS"
            detail = f" ({'; '.join(r.problems)})" if r.problems else ""
            print(f"{status} {r.file}:{r.resource} longest={r.longest!r} len={len(r.longest)}{detail}")
        return 2 if bad or not results else 0
    print(__doc__.strip().splitlines()[-4], file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
