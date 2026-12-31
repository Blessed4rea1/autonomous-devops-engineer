# Autonomous DevOps Engineer

[![CI](https://github.com/Blessed4rea1/autonomous-devops-engineer/actions/workflows/ci.yml/badge.svg)](https://github.com/Blessed4rea1/autonomous-devops-engineer/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue) ![Kubernetes](https://img.shields.io/badge/kubernetes-kind%20e2e-326CE5) ![Helm](https://img.shields.io/badge/helm-v3-0F1689) ![Terraform](https://img.shields.io/badge/terraform-AWS%20ECS-7B42BC) ![Coverage](https://img.shields.io/badge/coverage-%E2%89%A585%25-brightgreen) ![License](https://img.shields.io/badge/license-MIT-green)

An agent that does the routine work of a platform engineer. Point it at a repository and it
**detects the stack, builds and tests it, diagnoses failures from the logs, repairs what it safely
can, and identifies flaky tests**. It then generates a full, hardened delivery path:

**Dockerfile → GitHub Actions CI/CD → Kubernetes manifests → Helm chart → Terraform for AWS ECS Fargate**

Each generated asset is **proven in CI, not just generated**. Every push builds the example service
from the generated Dockerfile, deploys it to a real Kubernetes cluster (kind) with the generated Helm
chart, smoke-tests it, verifies its security context, and then ships a deliberately broken release to
prove the release rolls back with zero downtime.

## The loop
```
 detect ─▶ install ─▶ test ──pass──▶ generate: Docker · CI/CD · K8s · Helm · Terraform ─▶ READY
                        │                                                │
                      fail                                    --apply ──▶ PR via auto-fix workflow
                        ▼
            deterministic log diagnosis ──no match──▶ optional LLM fallback (secrets redacted)
                        │
              auto-fixable? ──yes──▶ patch scratch copy ─▶ reinstall ─▶ re-test (bounded)
                        │ no
              failing tests ─▶ rerun ×3 ─▶ flaky vs real ─▶ BLOCKED + root-cause report
                                                                   │
                                              Prometheus metrics (textfile / Pushgateway)
```

## What CI proves on every push
| Job | Proof |
|---|---|
| `test` | ruff lint, 35 unit tests, **coverage gate ≥ 85%** (currently ~91%), agent dogfooding |
| `dockerfile-lint` | hadolint passes on the generated Dockerfile at warning level |
| `kubernetes-validate` | `kubeconform -strict` on raw manifests and the rendered chart; `helm lint --strict` |
| `terraform-validate` | `terraform fmt -check`, `init`, `validate` on the generated AWS module |
| `security-scan` | **Checkov policy gate (blocking)** across Dockerfile, Kubernetes, Helm and Terraform: 272 checks pass, 0 fail; the 10 skips are inline, each with its reason |
| `e2e-kind` | Build image → Grype CVE scan → kind cluster → `helm install --wait` → UID 10001 and read-only root FS checked inside the pod → `helm test` → `/healthz` + `/metrics` through the Service → **broken upgrade with `--atomic` rolls back, 2/2 replicas stay available** |
| `agent-image` | The agent runs containerised; on `main` it is published to GHCR |

## Generated assets: hardening by default
| Asset | Notable choices |
|---|---|
| **Dockerfile** | Multi-stage, slim base, non-root UID 10001, HTTP HEALTHCHECK, `.dockerignore` that keeps `.env`, keys and `.git` out |
| **GitHub Actions** | test → build → push to GHCR with Buildx layer caching, least-privilege `permissions` |
| **Kubernetes** | Dedicated namespace that enforces Pod Security *restricted*: `runAsNonRoot`, read-only root FS, drop ALL caps, seccomp RuntimeDefault, no SA token. Requests/limits, readiness/liveness probes, `maxUnavailable: 0`, HPA, PDB, default-deny NetworkPolicy, Prometheus scrape annotations |
| **Helm chart** | All of the above, parameterised; toggles for HPA, PDB and NetworkPolicy; a `helm test` smoke-test hook |
| **Terraform (AWS)** | Customer-managed **KMS key with rotation** for ECR and logs, ECR (immutable tags, scan on push, lifecycle policy), ECS Fargate in private subnets, ALB with **TLS 1.3 policy + HTTP→HTTPS redirect** when a certificate is set, deletion protection, optional WAF and access logs, **SG-to-SG rules** (ALB → tasks only; tasks → 443 out only), 1-year log retention, **deployment circuit breaker with rollback**, Container Insights, log retention, CPU target-tracking autoscaling |

## Quick start
```bash
pip install -e .[dev]
python -m devops_agent run examples/healthy_app --out generated/            # READY + all assets
python -m devops_agent run examples/broken_app --auto-fix                    # fixes itself → READY
python -m devops_agent run examples/broken_app --auto-fix --apply            # writes the fix into the repo
python -m devops_agent run examples/flaky_app                                # flags the flaky test
python -m devops_agent generate examples/healthy_app --image ghcr.io/me/inventory --targets helm,terraform
python -m devops_agent diagnose path/to/ci.log
python -m devops_agent run . --metrics-file agent.prom --pushgateway http://pushgateway:9091
```
The exit code is `0` when the project is ready and `1` when it's blocked, so the agent can act as a pipeline gate.

### Deploy what it generates
```bash
# Kubernetes
helm install inventory generated/deploy/helm/inventory --set image.tag=$GIT_SHA
# AWS
cd generated/deploy/terraform && cp terraform.tfvars.example terraform.tfvars   # fill in VPC/subnets
terraform init && terraform plan
```

## Auto-fix pull requests
`.github/workflows/autofix.yml` runs the agent with `--auto-fix --apply`. If it repairs the build or
adds missing deployment assets, it opens a PR with the changes and the readiness report as the PR body.
Hand-written files are never overwritten. To enable it, turn on *Settings → Actions → General →
Allow GitHub Actions to create and approve pull requests*, then run it from the Actions tab.

## Observability
- `--metrics-file` / `--pushgateway` export `devops_agent_ready`, per-step durations, diagnosed
  failure categories, flaky-test and auto-fix counts. Across many repos this shows which failures recur.
- The example service exposes `/healthz` and a Prometheus `/metrics` counter, which the generated
  pod annotations scrape.

## Optional LLM fallback
When no deterministic rule matches a log, the agent can ask any OpenAI-compatible endpoint
(OpenAI, Ollama, vLLM) for a root cause. Set `DEVOPS_AGENT_LLM_URL`, `DEVOPS_AGENT_LLM_MODEL`
and `DEVOPS_AGENT_LLM_KEY`. Only the log tail is sent, with tokens, keys and passwords redacted.
LLM answers are capped below rule confidence, and network errors never break the pipeline.

## Project layout
```
devops_agent/
  agent.py      orchestration loop, scratch-copy isolation, apply mode
  detect.py     stack / entrypoint / port detection
  diagnose.py   deterministic log classifier
  llm.py        optional OpenAI-compatible fallback + secret redaction
  pipeline.py   Dockerfile, .dockerignore, GitHub Actions, compose
  k8s.py        hardened manifests + Helm chart
  terraform.py  AWS ECS Fargate root module
  metrics.py    Prometheus exposition + Pushgateway
examples/       healthy, broken (missing dependency) and flaky demo apps
```

## Roadmap
- [ ] Argo CD Application + GitOps promotion between environments
- [ ] OpenTelemetry tracing for the example service
- [ ] GCP Cloud Run Terraform target
- [ ] SBOM (Syft) + image signing (cosign) in the generated pipeline

## License
MIT © Abdiqafar Mohamoud
