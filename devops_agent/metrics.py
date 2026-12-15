"""Prometheus metrics for agent runs (text exposition format 0.0.4).

Write them to a file for the node-exporter textfile collector, or push them to a
Pushgateway so CI pipelines become observable: success rate, step durations and
which failure categories recur across repositories.
"""
from __future__ import annotations

import urllib.request
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from .agent import Outcome

Labels = dict[str, str]


def _esc(v: str) -> str:
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt(labels: Labels) -> str:
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in sorted(labels.items())) + "}" if labels else ""


class Registry:
    def __init__(self):
        self._meta: dict[str, tuple[str, str]] = {}
        self._samples: list[tuple[str, Labels, float]] = []

    def add(self, name: str, kind: str, help_: str, value: float, **labels):
        self._meta.setdefault(name, (kind, help_))
        self._samples.append((name, labels, float(value)))

    def render(self) -> str:
        out = []
        for name, (kind, help_) in self._meta.items():
            out += [f"# HELP {name} {help_}", f"# TYPE {name} {kind}"]
            out += [f"{n}{_fmt(lbl)} {v:g}" for n, lbl, v in self._samples if n == name]
        return "\n".join(out) + "\n"


def from_outcome(o: Outcome, repo: str) -> Registry:
    r = Registry()
    base = {"repo": repo, "language": o.profile.language}
    r.add("devops_agent_ready", "gauge", "1 if the project is ready to deploy", int(o.ready), **base)
    r.add("devops_agent_steps_total", "gauge", "Steps executed in the run", len(o.steps), **base)
    for s in o.steps:
        r.add("devops_agent_step_duration_seconds", "gauge", "Wall-clock duration per step",
              round(s.seconds, 4), step=s.name, result="pass" if s.ok else "fail", **base)
    for d in o.diagnoses:
        r.add("devops_agent_failure_category", "gauge", "Diagnosed failure categories (confidence)",
              d.confidence, category=d.category, **base)
    r.add("devops_agent_flaky_tests", "gauge", "Tests found to be flaky", len(o.flaky), **base)
    r.add("devops_agent_autofixes_total", "gauge", "Automatic fixes applied",
          sum(a.startswith("auto-fix") for a in o.actions), **base)
    return r


def push(registry: Registry, gateway: str, job: str = "devops_agent", timeout: float = 5.0) -> int:
    """PUT to a Prometheus Pushgateway: replaces this job's metric group."""
    url = f"{gateway.rstrip('/')}/metrics/job/{job}"
    req = urllib.request.Request(url, registry.render().encode(), method="PUT",
                                 headers={"Content-Type": "text/plain; version=0.0.4"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status
