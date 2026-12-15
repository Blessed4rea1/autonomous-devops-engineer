import os

import pytest

from devops_agent import diagnose as dx
from devops_agent.agent import DevOpsAgent
from devops_agent.detect import detect
from devops_agent.pipeline import compose, dockerfile, github_actions

EX = os.path.join(os.path.dirname(__file__), "..", "examples")

PYTEST_FAIL = """
tests/test_x.py F.
=========================== short test summary info ============================
FAILED tests/test_x.py::test_total - assert 3 == 4
FAILED tests/test_x.py::test_tax[uk] - AssertionError: bad rate
"""


@pytest.mark.parametrize("log,cat", [
    ("ModuleNotFoundError: No module named 'yaml'", "missing_dependency"),
    ("Error: Cannot find module 'express'", "missing_dependency"),
    ('  File "app.py", line 3\n    def f(:\n         ^\nSyntaxError: invalid syntax', "syntax_error"),
    ("ImportError: cannot import name 'soft_unicode' from 'markupsafe'", "import_error"),
    ("OSError: [Errno 98] Address already in use", "port_in_use"),
    ("Process completed with exit code 137", "out_of_memory"),
    ("requests.exceptions.ConnectionError: Could not resolve host", "network"),
    (PYTEST_FAIL, "test_failure"),
])
def test_diagnose_categories(log, cat):
    assert dx.primary(log).category == cat


def test_pip_name_mapping_and_autofix_flag():
    d = dx.primary("ModuleNotFoundError: No module named 'yaml'")
    assert d.auto_fixable and d.data["package"] == "pyyaml"


def test_failed_test_extraction():
    assert dx.failed_tests(PYTEST_FAIL) == ["tests/test_x.py::test_total", "tests/test_x.py::test_tax[uk]"]


def test_clean_log_has_no_diagnosis():
    assert dx.diagnose("5 passed in 0.10s") == []


def test_detect_python_project():
    p = detect(os.path.join(EX, "healthy_app"))
    assert p.language == "python" and p.entrypoint == "app.py" and p.port == 8000


def test_detect_node_and_go(tmp_path):
    (tmp_path / "package.json").write_text('{"main": "server.js"}')
    assert detect(str(tmp_path)).language == "node"
    g = tmp_path / "g"
    g.mkdir()
    (g / "go.mod").write_text("module x")
    assert detect(str(g)).language == "go"


def test_generated_assets_are_hardened():
    p = detect(os.path.join(EX, "healthy_app"))
    df = dockerfile(p)
    assert "USER app" in df and "AS build" in df and "EXPOSE 8000" in df and "HEALTHCHECK" in df
    wf = github_actions(p)
    assert "needs: test" in wf and "python -m pytest" in wf and "${{ github.sha }}" in wf
    assert '"8000:8000"' in compose(p)


def test_agent_healthy_app_is_ready(tmp_path):
    o = DevOpsAgent(os.path.join(EX, "healthy_app"), allow_install=False).run(str(tmp_path))
    assert o.ready
    assert (tmp_path / "Dockerfile").exists() and (tmp_path / ".github/workflows/ci-cd.yml").exists()


def test_agent_blocks_broken_app_and_explains_why():
    o = DevOpsAgent(os.path.join(EX, "broken_app"), allow_install=False).run()
    assert not o.ready and o.diagnoses[0].category == "missing_dependency"


def test_agent_detects_flaky_test():
    o = DevOpsAgent(os.path.join(EX, "flaky_app"), allow_install=False).run()
    if o.ready:  # the flaky test happened to pass first time
        pytest.skip("flaky test passed on first run")
    assert o.diagnoses[0].category == "test_failure"


def test_agent_never_mutates_source_tree():
    src = os.path.join(EX, "broken_app", "requirements.txt")
    before = open(src).read()
    DevOpsAgent(os.path.join(EX, "broken_app"), auto_fix=True, allow_install=False).run()
    assert open(src).read() == before
