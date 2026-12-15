"""Failure log analysis: turn raw build/test output into a root cause + fix."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Diagnosis:
    category: str
    summary: str
    suggestion: str
    confidence: float
    evidence: List[str] = field(default_factory=list)
    auto_fixable: bool = False
    data: dict = field(default_factory=dict)


# (category, regex, summary template, suggestion, confidence, auto_fixable)
PATTERNS = [
    ("missing_dependency", r"ModuleNotFoundError: No module named '([\w\.]+)'",
     "Python module '{0}' is not installed", "Add '{pkg}' to requirements.txt", 0.95, True),
    ("missing_dependency", r"Cannot find module '([^']+)'",
     "Node module '{0}' is missing", "npm install --save {0}", 0.9, False),
    ("syntax_error", r'File "([^"]+)", line (\d+).*?\n(?:.*\n){0,3}?\s*SyntaxError: (.+)',
     "Syntax error in {0} line {1}: {2}", "Fix the syntax at the reported line", 0.95, False),
    ("import_error", r"ImportError: cannot import name '(\w+)' from '([\w\.]+)'",
     "'{0}' no longer exists in '{1}' (API change / version drift)",
     "Pin the dependency to a compatible version or update the import", 0.85, False),
    ("port_in_use", r"(?:EADDRINUSE|Address already in use).*?(\d{2,5})?",
     "Port already in use", "Stop the process holding the port or make the port configurable", 0.8, False),
    ("permission_denied", r"(?:PermissionError|EACCES|Permission denied)[^\n]*",
     "Permission denied", "Avoid writing outside the workspace; check file modes / run as non-root", 0.75, False),
    ("out_of_memory", r"(MemoryError|Killed|exit code 137|JavaScript heap out of memory)",
     "Process ran out of memory", "Reduce parallelism / batch size or raise the runner memory limit", 0.8, False),
    ("network", r"(ConnectionError|Temporary failure in name resolution|ETIMEDOUT|Could not resolve host)",
     "Network failure during build", "Retry with backoff; cache dependencies; pin a mirror", 0.7, False),
    ("timeout", r"(TimeoutExpired|timed out after)",
     "Step exceeded its time limit", "Profile slow tests; increase the timeout only if justified", 0.7, False),
]

_FAILED_TEST = re.compile(r"^FAILED ([\w/\.\-]+::[\w\[\]\-\.]+)(?: - (.+))?$", re.M)
_PIP_NAMES = {"yaml": "pyyaml", "cv2": "opencv-python", "PIL": "pillow", "sklearn": "scikit-learn",
              "bs4": "beautifulsoup4", "dateutil": "python-dateutil"}


def failed_tests(log: str) -> List[str]:
    return [m[1] for m in _FAILED_TEST.finditer(log)]


def diagnose(log: str) -> List[Diagnosis]:
    out: List[Diagnosis] = []
    for cat, rx, summary, suggestion, conf, fixable in PATTERNS:
        m = re.search(rx, log, re.S if cat == "syntax_error" else 0)
        if not m:
            continue
        groups = [g or "" for g in m.groups()]
        data = {}
        if cat == "missing_dependency" and fixable:
            pkg = _PIP_NAMES.get(groups[0].split(".")[0], groups[0].split(".")[0])
            data["package"] = pkg
            suggestion_txt = suggestion.format(pkg=pkg)
        else:
            suggestion_txt = suggestion.format(*groups)
        out.append(Diagnosis(cat, summary.format(*groups), suggestion_txt, conf,
                             [m[0].strip()[:200]], fixable, data))
    tests = failed_tests(log)
    if tests and not any(d.category in ("missing_dependency", "syntax_error", "import_error") for d in out):
        reasons = [m[2] for m in _FAILED_TEST.finditer(log) if m[2]]
        out.append(Diagnosis("test_failure", f"{len(tests)} test(s) failing",
                             "Inspect the assertions below; re-run to rule out flakiness", 0.9,
                             tests[:10] + reasons[:5], False, {"tests": tests}))
    return sorted(out, key=lambda d: -d.confidence)


def primary(log: str) -> Optional[Diagnosis]:
    ds = diagnose(log)
    return ds[0] if ds else None
