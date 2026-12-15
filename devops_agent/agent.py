"""The autonomous loop: detect -> install -> test -> diagnose -> (fix | flaky-check)
-> re-test -> generate deployment pipeline -> readiness report."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from typing import List, Optional

from . import diagnose as dx
from . import pipeline
from .detect import ProjectProfile, detect


@dataclass
class Step:
    name: str
    cmd: List[str]
    returncode: int
    seconds: float
    log: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass
class Outcome:
    profile: ProjectProfile
    steps: List[Step] = field(default_factory=list)
    diagnoses: List[dx.Diagnosis] = field(default_factory=list)
    actions: List[str] = field(default_factory=list)
    flaky: List[str] = field(default_factory=list)
    artifacts: dict = field(default_factory=dict)

    @property
    def ready(self) -> bool:
        tests = [s for s in self.steps if s.name.startswith("test")]
        return bool(tests) and tests[-1].ok


def _run(name, cmd, cwd, timeout=600) -> Step:
    if cmd and cmd[0] == "python":
        cmd = [sys.executable, *cmd[1:]]
    t0 = time.perf_counter()
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        rc, log = p.returncode, p.stdout + p.stderr
    except subprocess.TimeoutExpired as e:
        rc, log = 124, f"TimeoutExpired: {name} timed out after {timeout}s\n{e.stdout or ''}"
    except FileNotFoundError as e:
        rc, log = 127, f"command not found: {e}"
    return Step(name, cmd, rc, time.perf_counter() - t0, log)


class DevOpsAgent:
    def __init__(self, root: str, auto_fix: bool = False, allow_install: bool = True,
                 max_iterations: int = 3, timeout: int = 600):
        self.src = os.path.abspath(root)
        self.auto_fix, self.allow_install = auto_fix, allow_install
        self.max_iterations, self.timeout = max_iterations, timeout

    def run(self, out_dir: Optional[str] = None) -> Outcome:
        # Work on a scratch copy: the agent never mutates the user's tree.
        work = tempfile.mkdtemp(prefix="devops-agent-")
        shutil.copytree(self.src, work, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__", "node_modules", ".venv"))
        prof = detect(work)
        res = Outcome(prof)
        if prof.language == "unknown":
            res.actions.append("Could not detect a supported project type (python/node/go).")
            return res
        if self.allow_install:
            for i, cmd in enumerate(prof.install):
                st = _run(f"install-{i}", cmd, work, self.timeout)
                res.steps.append(st)
                if not st.ok:
                    res.diagnoses = dx.diagnose(st.log)
                    return res

        for it in range(1, self.max_iterations + 1):
            st = _run(f"test-{it}", prof.test, work, self.timeout)
            res.steps.append(st)
            if st.ok:
                break
            res.diagnoses = dx.diagnose(st.log)
            top = res.diagnoses[0] if res.diagnoses else None
            if top and top.auto_fixable and self.auto_fix and top.category == "missing_dependency":
                pkg = top.data["package"]
                with open(os.path.join(work, "requirements.txt"), "a") as fh:
                    fh.write(f"\n{pkg}\n")
                res.actions.append(f"auto-fix: added '{pkg}' to requirements.txt (patch in report)")
                if self.allow_install:
                    res.steps.append(_run(f"install-fix-{it}",
                                          ["python", "-m", "pip", "install", "-q", pkg], work, self.timeout))
                continue
            if top and top.category == "test_failure":
                self._flaky_check(res, work, top.data["tests"])
            break

        res.artifacts = {"Dockerfile": pipeline.dockerfile(prof),
                         ".github/workflows/ci-cd.yml": pipeline.github_actions(prof),
                         "docker-compose.yml": pipeline.compose(prof)}
        if out_dir:
            for rel, text in res.artifacts.items():
                path = os.path.join(out_dir, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, "w").write(text)
        shutil.rmtree(work, ignore_errors=True)
        return res

    def _flaky_check(self, res: Outcome, work: str, tests: List[str], reruns: int = 3):
        """Re-run each failing test; one that passes on some runs but not all is flaky."""
        for t in tests[:10]:
            passes = sum(_run("rerun", ["python", "-m", "pytest", "-q", t], work, self.timeout).ok
                         for _ in range(reruns))
            if 0 < passes:
                res.flaky.append(f"{t} (passed {passes}/{reruns} reruns)")
        if res.flaky:
            res.actions.append(f"quarantine candidates: {len(res.flaky)} flaky test(s)")
