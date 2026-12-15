"""Tests for the v0.2 platform features: Kubernetes, Helm, Terraform, metrics, LLM fallback, apply."""
import json
import os
import shutil
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import yaml

from devops_agent import k8s, llm, metrics, terraform
from devops_agent.__main__ import main
from devops_agent.agent import DevOpsAgent
from devops_agent.detect import detect

EX = os.path.join(os.path.dirname(__file__), "..", "examples")


@pytest.fixture
def prof():
    return detect(os.path.join(EX, "healthy_app"))


def _kinds(docs):
    return {d["kind"]: d for d in docs}


# ------------------------------------------------------------------ k8s
def test_dns_name():
    assert k8s.dns_name("My_App v2!") == "my-app-v2"
    assert len(k8s.dns_name("x" * 100)) == 63
    assert k8s.dns_name("___") == "app"


def test_manifests_complete_and_parseable(prof):
    docs = list(yaml.safe_load_all(k8s.manifests_yaml(prof, "Inventory", "ghcr.io/me/inv:1")))
    kinds = _kinds(docs)
    assert set(kinds) == {"Namespace", "Deployment", "Service", "HorizontalPodAutoscaler",
                          "PodDisruptionBudget", "NetworkPolicy"}
    assert all(d["metadata"]["name"] == "inventory" for d in docs)
    # the namespace enforces Pod Security "restricted", and nothing lands in "default"
    assert kinds["Namespace"]["metadata"]["labels"]["pod-security.kubernetes.io/enforce"] == "restricted"
    assert all(d["metadata"]["namespace"] == "inventory" for d in docs if d["kind"] != "Namespace")


def test_deployment_meets_restricted_pod_security(prof):
    dep = _kinds(k8s.manifests(prof, "inv", "img:1"))["Deployment"]
    pod = dep["spec"]["template"]["spec"]
    c = pod["containers"][0]
    sc = c["securityContext"]
    psc = pod["securityContext"]
    assert psc["runAsNonRoot"] and psc["seccompProfile"]["type"] == "RuntimeDefault"
    assert sc["readOnlyRootFilesystem"] and not sc["allowPrivilegeEscalation"] and sc["capabilities"]["drop"] == ["ALL"]
    assert pod["automountServiceAccountToken"] is False
    assert c["resources"]["requests"] and c["resources"]["limits"]
    assert c["readinessProbe"]["httpGet"]["path"] == "/healthz" and c["livenessProbe"]
    assert c["ports"][0]["containerPort"] == 8000
    assert dep["spec"]["strategy"]["rollingUpdate"]["maxUnavailable"] == 0  # zero-downtime rollouts


def test_selectors_match_and_netpol_limits_port(prof):
    docs = _kinds(k8s.manifests(prof, "inv", "img:1"))
    labels = docs["Deployment"]["spec"]["template"]["metadata"]["labels"]
    for kind in ("Service", "PodDisruptionBudget"):
        sel = docs[kind]["spec"]["selector"]
        sel = sel.get("matchLabels", sel)
        assert all(labels[k] == v for k, v in sel.items())
    assert docs["NetworkPolicy"]["spec"]["ingress"][0]["ports"][0]["port"] == 8000
    assert docs["HorizontalPodAutoscaler"]["spec"]["scaleTargetRef"]["name"] == "inv"


def test_helm_chart_structure(prof):
    files = k8s.helm_chart(prof, "inv", "ghcr.io/me/inv")
    chart = yaml.safe_load(files["inv/Chart.yaml"])
    values = yaml.safe_load(files["inv/values.yaml"])
    assert chart["apiVersion"] == "v2" and chart["name"] == "inv"
    assert values["image"]["repository"] == "ghcr.io/me/inv" and values["containerPort"] == 8000
    for t in ("deployment", "service", "hpa", "pdb", "networkpolicy"):
        assert f"inv/templates/{t}.yaml" in files
    assert '"helm.sh/hook": test' in files["inv/templates/tests/smoke-test.yaml"]
    # every value referenced from templates must exist in values.yaml
    import re
    refs = set(re.findall(r"\.Values\.([A-Za-z]+)", "".join(files.values())))
    assert refs - {"nameOverride"} <= set(values)


# ------------------------------------------------------------ terraform
def test_terraform_module(prof):
    files = terraform.ecs_fargate(prof, "Inventory")
    assert set(files) == {"terraform/versions.tf", "terraform/variables.tf", "terraform/main.tf",
                          "terraform/outputs.tf", "terraform/terraform.tfvars.example"}
    main_tf, variables = files["terraform/main.tf"], files["terraform/variables.tf"]
    for must in ('scan_on_push = true', 'image_tag_mutability = "IMMUTABLE"', "deployment_circuit_breaker",
                 'encryption_type = "KMS"', "enable_key_rotation = true", "referenced_security_group_id",
                 "rollback = true", 'assign_public_ip = false', "ELBSecurityPolicy-TLS13",
                 "readonlyRootFilesystem = true", "TargetTrackingScaling", "containerInsights"):
        assert must in " ".join(main_tf.split()), must
    assert 'default     = "inventory"' in variables and "default     = 8000" in variables
    assert "0.0.0.0/0" not in main_tf.split('"task_https"')[0].split('"task_from_alb"')[1]  # tasks: ALB only
    # braces balance in every file (cheap syntax sanity; CI runs `terraform validate`)
    for text in files.values():
        assert text.count("{") == text.count("}")
    # every var.* used is declared
    import re
    used = set(re.findall(r"var\.([a-z_]+)", main_tf + files["terraform/outputs.tf"]))
    declared = set(re.findall(r'variable "([a-z_]+)"', variables))
    assert used <= declared, used - declared


# --------------------------------------------------------------- metrics
def test_metrics_exposition_format():
    o = DevOpsAgent(os.path.join(EX, "broken_app"), allow_install=False).run()
    text = metrics.from_outcome(o, "broken").render()
    assert "# TYPE devops_agent_ready gauge" in text
    assert 'devops_agent_ready{language="python",repo="broken"} 0' in text
    assert 'category="missing_dependency"' in text
    for line in text.splitlines():  # every sample line is `name{labels} value`
        if not line.startswith("#"):
            name_labels, value = line.rsplit(" ", 1)
            float(value)


def test_metrics_label_escaping():
    r = metrics.Registry()
    r.add("m", "gauge", "h", 1, path='a"b\\c\nd')
    assert 'path="a\\"b\\\\c\\nd"' in r.render()


class _Capture(BaseHTTPRequestHandler):
    received = {}

    def _read(self):
        n = int(self.headers.get("Content-Length", 0))
        _Capture.received = {"path": self.path, "method": self.command,
                             "body": self.rfile.read(n).decode()}

    def do_PUT(self):
        self._read()
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        self._read()
        reply = json.dumps({"choices": [{"message": {"content": json.dumps({
            "category": "disk_full", "summary": "No space left on device",
            "suggestion": "Prune docker images", "confidence": 0.95})}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Capture)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def test_pushgateway(server):
    r = metrics.Registry()
    r.add("devops_agent_ready", "gauge", "h", 1)
    assert metrics.push(r, server, job="ci") == 200
    assert _Capture.received["path"] == "/metrics/job/ci" and _Capture.received["method"] == "PUT"
    assert "devops_agent_ready 1" in _Capture.received["body"]


# ----------------------------------------------------------- LLM fallback
def test_redaction():
    log = ("token=abc123 Authorization: Bearer xyz ghp_" + "a" * 36 + " sk-" + "b" * 30 + " AKIAABCDEFGHIJKLMNOP")
    out = llm.redact(log)
    for secret in ("abc123", "a" * 36, "b" * 30, "AKIAABCDEFGHIJKLMNOP"):
        assert secret not in out


def test_llm_fallback_only_when_no_rule_matches(server, monkeypatch):
    monkeypatch.setenv("DEVOPS_AGENT_LLM_URL", server)
    monkeypatch.setenv("DEVOPS_AGENT_LLM_KEY", "sk-" + "c" * 30)
    d = llm.diagnose_with_llm("write error: No space left on device password=hunter2")
    assert d.category == "disk_full" and d.confidence <= 0.69  # capped below deterministic rules
    sent = json.loads(_Capture.received["body"])["messages"][1]["content"]
    assert "hunter2" not in sent  # secrets redacted before leaving the machine


def test_llm_failure_is_silent(monkeypatch):
    monkeypatch.setenv("DEVOPS_AGENT_LLM_URL", "http://127.0.0.1:9")  # nothing listens
    assert llm.diagnose_with_llm("weird error", timeout=1) is None


def test_llm_disabled_by_default(monkeypatch):
    monkeypatch.delenv("DEVOPS_AGENT_LLM_URL", raising=False)
    assert not llm.enabled() and llm.diagnose_with_llm("x") is None


# ----------------------------------------------------------- apply / CLI
def test_apply_writes_fix_and_assets_without_clobbering(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(os.path.join(EX, "broken_app"), repo)
    (repo / "Dockerfile").write_text("# hand-written\n")
    agent = DevOpsAgent(str(repo), auto_fix=True, allow_install=False, targets=("docker", "k8s"))
    o = agent.run()
    changed = agent.apply(o)
    assert "tabulate" in (repo / "requirements.txt").read_text()
    assert (repo / "deploy/k8s/manifests.yaml").exists() and (repo / ".dockerignore").exists()
    assert (repo / "Dockerfile").read_text() == "# hand-written\n"  # never overwritten
    assert "Dockerfile" not in changed and "requirements.txt" in changed


def test_generate_cli_targets(tmp_path, capsys):
    rc = main(["generate", os.path.join(EX, "healthy_app"), "--out", str(tmp_path),
               "--name", "inv", "--targets", "helm,terraform"])
    assert rc == 0
    assert (tmp_path / "deploy/helm/inv/Chart.yaml").exists()
    assert (tmp_path / "deploy/terraform/main.tf").exists()
    assert not (tmp_path / "Dockerfile").exists()


def test_generate_cli_rejects_unknown_target(tmp_path):
    with pytest.raises(SystemExit):
        main(["generate", os.path.join(EX, "healthy_app"), "--targets", "nomad"])


def test_run_cli_writes_metrics_file(tmp_path):
    mf = tmp_path / "m.prom"
    rc = main(["run", os.path.join(EX, "healthy_app"), "--no-install", "--metrics-file", str(mf),
               "--targets", "docker"])
    assert rc == 0 and "devops_agent_ready" in mf.read_text() and " 1\n" in mf.read_text()


# ------------------------------------------------------- regressions found by CI
def test_dockerfile_works_for_dependency_free_projects(tmp_path):
    """CI caught this: with an empty requirements.txt pip creates no /install, so COPY --from failed."""
    from devops_agent.pipeline import dockerfile
    (tmp_path / "requirements.txt").write_text("")
    (tmp_path / "app.py").write_text("print('hi')\n")
    assert "mkdir -p /install" in dockerfile(detect(str(tmp_path)))
    (tmp_path / "requirements.txt").unlink()
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
    df = dockerfile(detect(str(tmp_path)))
    assert "COPY requirements.txt" not in df and "pip install --no-cache-dir --prefix=/install ." in df


def test_helm_chart_never_defaults_to_latest_and_supports_digest(prof):
    files = k8s.helm_chart(prof, "inv", "ghcr.io/me/inv")
    chart = yaml.safe_load(files["inv/Chart.yaml"])
    values = yaml.safe_load(files["inv/values.yaml"])
    assert chart["appVersion"] != "latest"
    assert values["image"]["pullPolicy"] == "Always" and "digest" in values["image"]
    assert "@{{ .Values.image.digest }}" in files["inv/templates/deployment.yaml"]
    smoke = files["inv/templates/tests/smoke-test.yaml"]
    assert "readOnlyRootFilesystem: true" in smoke and "automountServiceAccountToken: false" in smoke
