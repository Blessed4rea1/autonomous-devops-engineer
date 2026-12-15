"""Autonomous DevOps Engineer CLI.

    python -m devops_agent run examples/healthy_app --out generated/
    python -m devops_agent run examples/broken_app --auto-fix
    python -m devops_agent diagnose build.log
"""
from __future__ import annotations

import argparse
import sys

from . import diagnose as dx
from .agent import DevOpsAgent, Outcome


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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="devops_agent", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("path")
    r.add_argument("--out", help="directory to write Dockerfile / workflow / compose")
    r.add_argument("--auto-fix", action="store_true", help="apply safe automatic fixes")
    r.add_argument("--no-install", action="store_true")
    r.add_argument("--report", help="write the Markdown report here")
    d = sub.add_parser("diagnose")
    d.add_argument("logfile")
    a = ap.parse_args(argv)

    if a.cmd == "diagnose":
        ds = dx.diagnose(open(a.logfile, errors="replace").read())
        for x in ds:
            print(f"[{x.category}] {x.summary}\n    fix: {x.suggestion}")
        return 1 if ds else 0
    o = DevOpsAgent(a.path, auto_fix=a.auto_fix, allow_install=not a.no_install).run(a.out)
    md = report(o)
    if a.report:
        open(a.report, "w").write(md)
    print(md)
    return 0 if o.ready else 1


if __name__ == "__main__":
    sys.exit(main())
