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

from . import azure, azure_model, k8s, llm, pipeline, terraform
from . import diagnose as dx
from .detect import ProjectProfile, detect


@dataclass
class Step:
    name: str
    cmd: list[str]
    returncode: int
    seconds: float
    log: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


@dataclass
class Outcome:
    profile: ProjectProfile
    steps: list[Step] = field(default_factory=list)
    diagnoses: list[dx.Diagnosis] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)
    flaky: list[str] = field(default_factory=list)
    artifacts: dict = field(default_factory=dict)
    patches: dict = field(default_factory=dict)   # rel path -> new content (fixes to source files)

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
                 max_iterations: int = 3, timeout: int = 600, name: str | None = None,
                 image: str | None = None, targets: tuple = ("docker", "ci", "k8s", "helm", "terraform", "azure")):
        self.src = os.path.abspath(root)
        self.name = k8s.dns_name(name or os.path.basename(self.src.rstrip(os.sep)))
        self.image = image or f"ghcr.io/OWNER/{self.name}"
        self.tag = os.getenv("GITHUB_SHA", "")[:12] or "0.1.0"  # immutable tag, never "latest"
        self.targets = set(targets)
        self.auto_fix, self.allow_install = auto_fix, allow_install
        self.max_iterations, self.timeout = max_iterations, timeout

    def run(self, out_dir: str | None = None) -> Outcome:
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
                    res.diagnoses = self._diagnose(st.log)
                    return res

        for it in range(1, self.max_iterations + 1):
            st = _run(f"test-{it}", prof.test, work, self.timeout)
            res.steps.append(st)
            if st.ok:
                break
            res.diagnoses = self._diagnose(st.log)
            top = res.diagnoses[0] if res.diagnoses else None
            if top and top.auto_fixable and self.auto_fix and top.category == "missing_dependency":
                pkg = top.data["package"]
                req = os.path.join(work, "requirements.txt")
                with open(req, "a") as fh:
                    fh.write(f"\n{pkg}\n")
                res.patches["requirements.txt"] = open(req).read().strip() + "\n"
                res.actions.append(f"auto-fix: added '{pkg}' to requirements.txt (patch in report)")
                if self.allow_install:
                    res.steps.append(_run(f"install-fix-{it}",
                                          ["python", "-m", "pip", "install", "-q", pkg], work, self.timeout))
                continue
            if top and top.category == "test_failure":
                self._flaky_check(res, work, top.data["tests"])
            break

        res.artifacts = self._artifacts(prof)
        if out_dir:
            for rel, text in res.artifacts.items():
                path = os.path.join(out_dir, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                open(path, "w").write(text)
        shutil.rmtree(work, ignore_errors=True)
        return res

    def _diagnose(self, log: str) -> list[dx.Diagnosis]:
        ds = dx.diagnose(log)
        if not ds and llm.enabled():
            d = llm.diagnose_with_llm(log)
            if d:
                ds = [d]
        return ds

    def _artifacts(self, prof: ProjectProfile) -> dict:
        a: dict = {}
        if "docker" in self.targets:
            a["Dockerfile"] = pipeline.dockerfile(prof)
            a[".dockerignore"] = pipeline.dockerignore(prof)
            a["docker-compose.yml"] = pipeline.compose(prof, self.name)
        if "ci" in self.targets:
            a[".github/workflows/ci-cd.yml"] = pipeline.github_actions(prof, self.image)
        if "k8s" in self.targets:
            a["deploy/k8s/manifests.yaml"] = k8s.manifests_yaml(prof, self.name, f"{self.image}:{self.tag}")
        if "helm" in self.targets:
            a.update({f"deploy/helm/{k}": v for k, v in k8s.helm_chart(prof, self.name, self.image).items()})
        if "terraform" in self.targets:
            a.update({f"deploy/{k}": v for k, v in terraform.ecs_fargate(prof, self.name).items()})
        if "azure" in self.targets:
            a.update({f"deploy/{k}": v for k, v in azure.container_apps(prof, self.name).items()})
        if "azure-model" in self.targets:
            a.update({f"deploy/{k}": v for k, v in azure_model.model(self.name).items()})
        return a

    def apply(self, res: Outcome, include_artifacts: bool = True) -> list[str]:
        """Write fixes (and optionally generated assets) into the real source tree.
        Explicit opt-in: used by the auto-fix pull-request workflow."""
        files = dict(res.patches)
        if include_artifacts:
            for rel, text in res.artifacts.items():
                if not os.path.exists(os.path.join(self.src, rel)):  # never clobber hand-written files
                    files[rel] = text
        for rel, text in files.items():
            path = os.path.join(self.src, rel)
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            with open(path, "w") as fh:
                fh.write(text)
        return sorted(files)

    def _flaky_check(self, res: Outcome, work: str, tests: list[str], reruns: int = 3):
        """Re-run each failing test; one that passes on some runs but not all is flaky."""
        for t in tests[:10]:
            passes = sum(_run("rerun", ["python", "-m", "pytest", "-q", t], work, self.timeout).ok
                         for _ in range(reruns))
            if 0 < passes:
                res.flaky.append(f"{t} (passed {passes}/{reruns} reruns)")
        if res.flaky:
            res.actions.append(f"quarantine candidates: {len(res.flaky)} flaky test(s)")
