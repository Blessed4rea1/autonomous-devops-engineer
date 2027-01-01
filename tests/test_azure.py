"""The Azure target: what is generated, and how deploy.sh behaves when a release is good or bad.

`az` and `curl` are stand-ins, so this shows the script's decisions, not Azure's behaviour.
"""
import os
import re
import subprocess

import pytest

from devops_agent import azure
from devops_agent.__main__ import main
from devops_agent.detect import detect

APP = os.path.join(os.path.dirname(__file__), "..", "examples", "healthy_app")

AZ = """#!/usr/bin/env bash
echo "$*" >> "$LOG"
case "$*" in
  "containerapp list"*) [ -z "$LIVE" ] || echo inventory ;;
  "containerapp show"*) echo inventory.example ;;
  "containerapp ingress traffic show"*) [ "$LIVE" = split ] || echo "$LIVE" ;;
  *outputs.candidateUrl*) echo https://candidate.example ;;
  *outputs.revision*) echo inventory--r1 ;;
  *outputs.url*) echo https://inventory.example ;;
esac
"""
CURL = """#!/usr/bin/env bash
echo "curl ${@: -1}" >> "$LOG"
[ "$HEALTHY" = yes ]
"""


@pytest.fixture
def files():
    return azure.container_apps(detect(APP), "Inventory")


def test_the_service_is_small_and_scales_to_zero(files):
    bicep = files["azure/main.bicep"]
    assert "param name string = 'inventory'" in bicep and "param containerPort int = 8000" in bicep
    for must in ("minReplicas: 0", "param maxReplicas int = 1", "allowInsecure: false", "json('0.25')",
                 "dailyQuotaGb: json('0.1')"):
        assert must in bicep, must
    assert "__" not in "".join(files.values())


def test_github_gets_one_resource_group_and_no_password(files):
    bicep = files["azure/bootstrap.bicep"]
    assert "targetScope = 'resourceGroup'" in bicep
    assert "federatedIdentityCredentials" in bicep and "b24988ac-6180-42a0-ab88-20f7382dd24c" in bicep
    assert not re.search(r"password|clientSecret", bicep, re.I)


def test_a_long_name_still_fits(files):
    bicep = azure.container_apps(detect(APP), "a" * 19 + "-service")["azure/main.bicep"]
    assert f"param name string = '{'a' * 19}'" in bicep


@pytest.fixture
def deploy(tmp_path, monkeypatch):
    assert main(["generate", APP, "--name", "inventory", "--targets", "azure", "--out", str(tmp_path)]) == 0
    script = tmp_path / "deploy" / "azure" / "deploy.sh"
    assert os.access(script, os.X_OK)
    for name, text in (("az", AZ), ("curl", CURL)):
        (tmp_path / name).write_text(text)
        (tmp_path / name).chmod(0o755)

    def run(*args, live="", healthy="yes"):
        env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "LOG": str(tmp_path / "log"),
               "LIVE": live, "HEALTHY": healthy, "RESOURCE_GROUP": "rg", "ATTEMPTS": "2", "PAUSE": "0",
               "REVISION_SUFFIX": "r1"}
        done = subprocess.run([str(script), "ghcr.io/me/app:1", *args], env=env, capture_output=True, text=True)
        return done, (tmp_path / "log").read_text()
    return run


def test_first_release(deploy):
    done, log = deploy()
    assert done.returncode == 0 and "Live: https://inventory.example" in done.stdout
    assert "liveRevision= " in log and "traffic set" not in log


def test_a_good_release_gets_the_users_after_the_health_check(deploy):
    done, log = deploy(live="inventory--r0")
    assert done.returncode == 0
    assert "liveRevision=inventory--r0" in log
    assert log.index("curl https://candidate.example/healthz") < log.index("traffic set")
    assert "inventory--r1=100 inventory--r0=0" in log


def test_a_bad_release_never_gets_users(deploy):
    done, log = deploy(live="inventory--r0", healthy="no")
    assert done.returncode == 1 and "inventory--r0 still has all the traffic" in done.stderr
    assert "traffic set" not in log and "revision deactivate" in log and "--revision inventory--r1" in log


def test_the_region_can_differ_from_the_resource_group(deploy, monkeypatch):
    monkeypatch.delenv("LOCATION", raising=False)
    assert "location=" not in deploy("--preview")[1]
    monkeypatch.setenv("LOCATION", "belgiumcentral")
    assert "location=belgiumcentral" in deploy("--preview")[1]


def test_split_traffic_stops_the_release(deploy):
    done, log = deploy(live="split")
    assert done.returncode == 1 and "deployment group create" not in log


def test_preview_changes_nothing(deploy):
    done, log = deploy("--preview", live="inventory--r0")
    assert done.returncode == 0 and "what-if" in log and "group create" not in log


DRILL = os.path.join(os.path.dirname(__file__), "..", "scripts", "broken_release_drill.sh")
# The users' address and the new version's address can fail separately.
DRILL_CURL = """#!/usr/bin/env bash
case "$*" in
  *candidate.example*) [ "$CANDIDATE" = healthy ] ;;
  *--write-out*) echo "$USERS" ;;
esac
"""


@pytest.mark.parametrize("candidate, users, passes", [
    ("broken", "200", True),
    ("healthy", "200", False),  # the release was accepted
    ("broken", "503", False),   # the release was refused, but users noticed
])
def test_the_broken_release_drill(deploy, tmp_path, candidate, users, passes):
    (tmp_path / "curl").write_text(DRILL_CURL)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}", "LOG": str(tmp_path / "log"),
           "LIVE": "inventory--r0", "CANDIDATE": candidate, "USERS": users, "RESOURCE_GROUP": "rg",
           "ATTEMPTS": "2", "PAUSE": "0.3", "REVISION_SUFFIX": "r1"}
    done = subprocess.run([DRILL, "ghcr.io/me/app:broken", str(tmp_path / "deploy" / "azure" / "deploy.sh")],
                          env=env, capture_output=True, text=True, timeout=30)
    assert (done.returncode == 0) is passes, done.stdout + done.stderr
