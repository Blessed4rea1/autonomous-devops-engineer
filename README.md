# Autonomous DevOps Engineer

[![CI](https://github.com/Blessed4rea1/autonomous-devops-engineer/actions/workflows/ci.yml/badge.svg)](https://github.com/Blessed4rea1/autonomous-devops-engineer/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue) ![Docker](https://img.shields.io/badge/docker-multi--stage-2496ED) ![License](https://img.shields.io/badge/license-MIT-green)

An agent that does the routine work of a DevOps engineer. Point it at a repository and it
**detects the stack, installs, builds and tests the project, diagnoses failures from the logs,
applies safe fixes, finds flaky tests**, and then generates a hardened **Dockerfile, CI/CD
workflow and docker-compose file**. It ends with a deployment-readiness verdict.

## The loop
```
 detect ─▶ install ─▶ test ──pass──▶ generate Dockerfile + GitHub Actions + compose ─▶ READY
                        │
                      fail
                        ▼
                    diagnose logs ──▶ auto-fixable? ──yes──▶ patch (scratch copy) ─▶ re-test
                        │                   no
                        ▼                   ▼
                  test failure? ──▶ rerun ×3 → flaky / real ──▶ BLOCKED + root-cause report
```
The agent works on a **scratch copy** of the repository. Your source tree is never modified (this is covered by a test).

## Capabilities
| Area | Details |
|---|---|
| Stack detection | Python (requirements / pyproject), Node (package.json), Go (go.mod); entrypoint and port discovery |
| Log diagnosis | Missing dependency (with import→pip name mapping, e.g. `yaml`→`pyyaml`), syntax error, import/API drift, port in use, OOM / exit 137, permission denied, network, timeout, failing tests |
| Self-healing | `--auto-fix` adds a missing dependency, reinstalls and re-tests (bounded iterations) |
| Flakiness | Re-runs each failing test 3×; tests that pass intermittently are listed for quarantine |
| Pipeline generation | Multi-stage, non-root Dockerfile with HEALTHCHECK; GitHub Actions test → build → push to GHCR with layer caching; compose file with memory limits |

## Quick start
```bash
pip install -e .[dev]
python -m devops_agent run examples/healthy_app --out generated/   # READY + deployment assets
python -m devops_agent run examples/broken_app                     # BLOCKED: missing 'tabulate'
python -m devops_agent run examples/broken_app --auto-fix          # fixes itself → READY
python -m devops_agent run examples/flaky_app                      # flags the flaky test
python -m devops_agent diagnose path/to/ci.log                     # analyse any CI log
docker build -t devops-agent . && docker run -v $PWD:/repo devops-agent run /repo
```
The exit code is `0` when the project is ready and `1` when it's blocked, so the agent can act as a pipeline gate.

## Example: self-healing run
| Step | Result |
|---|---|
| install-0 | pass |
| test-1 | FAIL: `ModuleNotFoundError: No module named 'tabulate'` |
| install-fix-1 | pass (agent added `tabulate`) |
| test-2 | pass → **READY TO DEPLOY** |

## Roadmap
- [ ] LLM fallback for logs that no pattern matches (pluggable provider)
- [ ] Kubernetes manifests + Helm chart generation
- [ ] Terraform for a cloud target (AWS ECS / GCP Cloud Run)
- [ ] Open a pull request with the generated fix via the GitHub API

## License
MIT © Anfal Mohamoud
