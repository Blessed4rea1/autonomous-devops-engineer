"""Autonomous DevOps Engineer CLI.

    python -m devops_agent run examples/healthy_app --out generated/
    python -m devops_agent run examples/broken_app --auto-fix
    python -m devops_agent run examples/broken_app --auto-fix --apply      # writes the fix into the repo
    python -m devops_agent generate examples/healthy_app --out deploy-out --image ghcr.io/me/inventory
    python -m devops_agent diagnose build.log
"""
from __future__ import annotations

import argparse
import os
import sys

from . import diagnose as dx
from . import metrics
from .agent import DevOpsAgent, Outcome
from .detect import detect


def report(o: Outcome) -> str:
    p = o.profile
    lines = ["# Deployment Readiness Report", "",
             f"**Verdict:** {'READY TO DEPLOY' if o.ready else 'BLOCKED'}",
             f"**Project:** {p.language} {p.version} · entrypoint `{p.entrypoint}` · port {p.port}", "",
             "| Step | Result | Time |", "|---|---|---|"]
    lines += [f"| {s.name} | {'pass' if s.ok else f'FAIL ({s.returncode})'} | {s.seconds:.1f}s |" for s in o.steps]
    if o.diagnoses:
        lines += ["", "## Root-cause analysis" + (" (resolved by agent)" if o.ready else "")]
        for d in o.diagnoses:
            lines += [f"- **{d.category}** ({d.confidence:.0%}): {d.summary}",
                      f"  - Fix: {d.suggestion}"]
            lines += [f"  - `{e}`" for e in d.evidence[:5]]
    if o.flaky:
        lines += ["", "## Flaky tests"] + [f"- {f}" for f in o.flaky]
    if o.actions:
        lines += ["", "## Actions taken"] + [f"- {a}" for a in o.actions]
    if o.artifacts:
        lines += ["", "## Generated deployment assets"] + [f"- `{k}`" for k in o.artifacts]
    return "\n".join(lines) + "\n"


TARGETS = ("docker", "ci", "k8s", "helm", "terraform", "azure")
ON_REQUEST = ("azure-model",)  # costs money with every use, so never made unless named


def _write(out_dir, files):
    for rel, text in files.items():
        path = os.path.join(out_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
        if rel.endswith(".sh"):
            os.chmod(path, 0o755)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="devops_agent", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="detect, install, test, diagnose, fix, generate")
    g = sub.add_parser("generate", help="only generate deployment assets (no build/test)")
    for x in (r, g):
        x.add_argument("path")
        x.add_argument("--out", help="directory to write generated assets into")
        x.add_argument("--name", help="service name (default: directory name)")
        x.add_argument("--image", help="image repository, e.g. ghcr.io/me/app")
        x.add_argument("--targets", default=",".join(TARGETS),
                       help=f"comma-separated subset of {','.join(TARGETS)}, or {','.join(ON_REQUEST)}")
    r.add_argument("--auto-fix", action="store_true", help="apply safe automatic fixes (scratch copy)")
    r.add_argument("--apply", action="store_true",
                   help="write fixes + missing assets into the real repo (for the auto-fix PR bot)")
    r.add_argument("--no-install", action="store_true")
    r.add_argument("--report", help="write the Markdown report here")
    r.add_argument("--metrics-file", help="write Prometheus metrics (textfile collector format)")
    r.add_argument("--pushgateway", help="push metrics to this Prometheus Pushgateway URL")
    d = sub.add_parser("diagnose", help="analyse a CI log file")
    d.add_argument("logfile")
    a = ap.parse_args(argv)

    if a.cmd == "diagnose":
        ds = dx.diagnose(open(a.logfile, errors="replace").read())
        for x in ds:
            print(f"[{x.category}] {x.summary}\n    fix: {x.suggestion}")
        return 1 if ds else 0

    targets = tuple(t.strip() for t in a.targets.split(",") if t.strip())
    unknown = set(targets) - set(TARGETS + ON_REQUEST)
    if unknown:
        ap.error(f"unknown targets: {sorted(unknown)}")
    agent = DevOpsAgent(a.path, auto_fix=getattr(a, "auto_fix", False),
                        allow_install=not getattr(a, "no_install", False),
                        name=a.name, image=a.image, targets=targets)
    if a.cmd == "generate":
        files = agent._artifacts(detect(a.path))
        _write(a.out or a.path, files)
        print("\n".join(sorted(files)))
        return 0

    o = agent.run(a.out)
    if a.apply:
        changed = agent.apply(o)
        o.actions.append(f"applied {len(changed)} file(s) to the repository: " + ", ".join(changed))
    md = report(o)
    if a.report:
        open(a.report, "w").write(md)
    reg = metrics.from_outcome(o, agent.name)
    if a.metrics_file:
        open(a.metrics_file, "w").write(reg.render())
    if a.pushgateway:
        try:
            metrics.push(reg, a.pushgateway)
        except OSError as exc:
            print(f"warning: pushgateway unreachable: {exc}", file=sys.stderr)
    print(md)
    return 0 if o.ready else 1


if __name__ == "__main__":
    sys.exit(main())
