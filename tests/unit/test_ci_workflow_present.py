"""#74：unit 套件必须有 GitHub Actions 双平台 CI 兜底。

约 70 个单测文件此前只在开发机手动跑；#44「某平台稳定失败」也只能靠人工
发现。CI 同时兜住 #65 类 requirements 漏依赖（干净环境 pip install 后跑
真实 import）。

契约（.github/workflows/tests.yml）：
- 触发：push + pull_request + workflow_dispatch（#44/#23 联动依赖手动触发，
  便于对端按需复跑单文件）；
- 矩阵：ubuntu-latest + macos-14 × Python 3.12；
- 步骤：pip install -r requirements.txt（干净环境兜底）→ pytest tests/unit
  （unit 不依赖 GPU/网络；integration/operational 不进 CI）。
"""

import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_WF = _ROOT / ".github" / "workflows" / "tests.yml"

sys.path.insert(0, str(_ROOT))
_deps = _ROOT / "_deps"
if _deps.is_dir():
    sys.path.insert(0, str(_deps))

import yaml  # noqa: E402 (PyYAML 为运行时依赖)


def _load_workflow():
    if not _WF.exists():
        pytest.fail(
            "RED（#74）：.github/workflows/tests.yml 不存在 —— PR 合入前无自动回归")
    return yaml.safe_load(_WF.read_text(encoding="utf-8"))


def _steps(job):
    return [s for s in (job.get("steps") or [])
            if isinstance(s, dict) and isinstance(s.get("run"), str)]


def test_unit_workflow_runs_on_pr_and_push():
    cfg = _load_workflow()
    # YAML 1.1 把裸 `on` 键解析为布尔 True —— 两种形态都认
    triggers = cfg.get("on") if "on" in cfg else cfg.get(True)
    assert isinstance(triggers, list) and {
        "push", "pull_request", "workflow_dispatch"} <= set(triggers), triggers

    jobs = cfg.get("jobs") or {}
    runners = []
    pytest_run = False
    reqs_install = False
    py_version = set()
    for job in jobs.values():
        matrix = ((job.get("strategy") or {}).get("matrix") or {})
        os_vals = matrix.get("os") or []
        if isinstance(os_vals, str):
            os_vals = [os_vals]
        runners.extend(os_vals)
        for s in _steps(job):
            if "pytest tests/unit" in s["run"]:
                pytest_run = True
            if "pip install -r requirements.txt" in s["run"]:
                reqs_install = True
        for s in job.get("steps") or []:
            if isinstance(s, dict) and isinstance(s.get("with"), dict):
                v = s["with"].get("python-version")
                if v:
                    py_version.add(str(v))
    assert {"ubuntu-latest", "macos-14"} <= set(runners), runners
    assert py_version == {"3.12"}, py_version
    assert pytest_run, "必须有执行 pytest tests/unit 的步骤"
    assert reqs_install, "必须先干净安装 requirements.txt（#65 兜底）"
