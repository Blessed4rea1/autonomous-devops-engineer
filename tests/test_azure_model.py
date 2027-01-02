"""The model's templates and script. `az` is a stand-in, so nothing here reaches Azure."""
import os
import re
import subprocess
from pathlib import Path

import pytest

from devops_agent import azure_model
from devops_agent.__main__ import TARGETS, main
from devops_agent.agent import DevOpsAgent
from devops_agent.detect import detect

ROOT = Path(__file__).parents[1]
APP = str(ROOT / "examples" / "healthy_app")


@pytest.fixture
def files():
    return azure_model.model("Model")


def test_it_is_made_only_when_named(tmp_path):
    assert "azure-model" not in TARGETS
    assert not [f for f in DevOpsAgent(APP)._artifacts(detect(APP)) if "azure-model" in f]
    assert main(["generate", APP, "--name", "model", "--out", str(tmp_path)]) == 0
    assert not (tmp_path / "deploy" / "azure-model").exists()


def test_no_keys_and_a_small_limit(files):
    bicep = files["azure-model/main.bicep"]
    for must in ("disableLocalAuth: true", "@maxValue(10)\nparam capacity int = 10", "customSubDomainName:",
                 "name: 'GlobalStandard'", "versionUpgradeOption: 'NoAutoUpgrade'", "format: 'OpenAI-OSS'"):
        assert must in bicep, must
    assert "__" not in "".join(files.values())
    templates = "".join(text for name, text in files.items() if name.endswith(".bicep"))
    assert not re.search(r"listKeys|apiKey|password", templates, re.I)


def test_github_can_not_give_itself_the_right_to_call(files):
    assert "roleAssignments" not in files["azure-model/main.bicep"]
    access = files["azure-model/access.bicep"]
    assert access.count("scope: account") == access.count("roleAssignments@") == 2
    assert re.findall(r"roleDefinitions', '([0-9a-f-]+)'", access) == ["5e0bd9bd-7b93-4f28-af87-19fc36ad61bd"]
    assert "b24988ac" not in access  # Contributor


@pytest.fixture
def script(tmp_path):
    assert main(["generate", APP, "--name", "model", "--targets", "azure-model", "--out", str(tmp_path)]) == 0
    (tmp_path / "az").write_text('#!/usr/bin/env bash\necho "$*" >> "$LOG"\n[[ "$*" != *"$REFUSED"* ]]\n')
    (tmp_path / "az").chmod(0o755)

    def run(*args, refused="nothing", **env):
        log = tmp_path / "log"
        log.write_text("")
        kept = {k: v for k, v in os.environ.items() if k not in ("LOCATION", "CAPACITY", "NAME", "RESOURCE_GROUP")}
        done = subprocess.run([str(tmp_path / "deploy" / "azure-model" / "deploy.sh"), *args], capture_output=True,
                              text=True, env={**kept, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
                                              "LOG": str(log), "REFUSED": refused, **env})
        return done.returncode, log.read_text()
    return run


def test_preview_checks_and_changes_nothing(script):
    code, log = script("--preview", RESOURCE_GROUP="model-rg")
    assert code == 0 and "group validate" in log and "group what-if" in log and "group create" not in log


def test_a_template_azure_refuses_is_not_previewed(script):
    code, log = script("--preview", RESOURCE_GROUP="model-rg", refused="group validate")
    assert code != 0 and "what-if" not in log


def test_it_is_made_only_when_told(script):
    for args in ((), ("--yes",), ("deploy",)):
        code, log = script(*args, RESOURCE_GROUP="model-rg")
        assert (code, log) == (2, "")
    assert script("--deploy")[0] != 0  # no resource group
    code, log = script("--deploy", RESOURCE_GROUP="model-rg", LOCATION="germanywestcentral", CAPACITY="5")
    assert code == 0 and "group create" in log and "location=germanywestcentral capacity=5" in log


def test_the_workflow_previews_by_default_and_needs_approval():
    text = (ROOT / ".github" / "workflows" / "azure-model.yml").read_text()
    triggers = text[text.index("\non:"):text.index("\npermissions:")]
    assert "workflow_dispatch:" in triggers and "default: true" in triggers
    assert not re.search(r"push|pull_request|schedule|workflow_run", triggers)
    job = text[text.index("\n  model:"):]
    assert "needs: approval" in job and "environment: azure-model" in job and "secrets." not in text
    assert text.count("id-token: write") == 1 and "id-token: write" in job
    assert "if: ${{ !inputs.preview_only }}\n        run: model/deploy/azure-model/deploy.sh --deploy" in job
    workflows = (ROOT / ".github" / "workflows").glob("*.yml")
    assert [p.name for p in workflows if "azure-model/deploy.sh --deploy" in p.read_text()] == ["azure-model.yml"]
