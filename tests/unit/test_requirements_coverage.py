"""#65：requirements.txt 必须覆盖 inferfabric/ 的全部第三方顶层 import。

背景：platform/clients.py 注释声称 tomlkit 是 requirements 声明依赖，
实际未声明 —— 干净环境（pip install -r requirements.txt）里 Codex 一键
接入抛 ConnectError("unavailable")（#65），且是 #44 三例 [codex] 用例
Mac/Linux 失败的根因（缺 tomlkit → conflict 误报为 unavailable）。

本测试静态扫描 inferfabric/**.py 的顶层 import，减去标准库
（sys.stdlib_module_names）与本地包（inferfabric），余下视为第三方；
断言每一项都在 requirements.txt 声明（yaml → PyYAML 特名映射）。
新依赖进来忘声明 → 这里红。
"""

import ast
import re
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PKG = _ROOT / "inferfabric"

# import 模块名 → requirements.txt 分发名（不同名的特例）
_MODULE_TO_DIST = {"yaml": "PyYAML"}


def _third_party_top_level_imports() -> set[str]:
    """inferfabric/**.py 全文件 import 的第三方模块名集合。

    含缩进 import（clients.py 的 try-import tomlkit 正是顶层 try 块内；
    函数内第三方懒加载同样必须声明，故不设缩进上限）。"""
    mods: set[str] = set()
    for py in _PKG.rglob("*.py"):
        # 排除 vendored 快照（CLAUDE.md：_deps 运行时 vendored、untracked、
        # 非 requirements 声明对象 —— aiohttp 内部 import pytest/brotli/
        # gunicorn 等属上游自身依赖）。注意：worktree 里 _deps 常为指向
        # 主检出 _deps 的符号链接，rglob 不穿符号链接目录 → 在 worktree
        # 验收会假绿；主检出（真实目录）才会暴露本分支初版漏排的缺陷。
        if py.relative_to(_PKG).parts[0] == "_deps":
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"),
                         filename=str(py))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0 or not node.module:
                    continue  # 相对导入 = 本地子模块
                mods.add(node.module.split(".")[0])
    local = {"inferfabric"}
    stdlib = set(sys.stdlib_module_names)
    return {m for m in mods if m not in stdlib and m not in local}


def _declared_dists() -> set[str]:
    """requirements.txt 中声明的分发名（strip 版本约束，# 注释后）。"""
    req = _ROOT / "requirements.txt"
    names = set()
    for line in req.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        names.add(re.split(r"[=<>!\[]", line, 1)[0].strip())
    return names


def test_requirements_cover_all_third_party_imports():
    third = _third_party_top_level_imports()
    assert third, "扫描到零第三方 import —— 扫描器失效，先修测试"
    declared = _declared_dists()
    missing = {m for m in third
               if _MODULE_TO_DIST.get(m, m) not in declared}
    assert not missing, (
        f"第三方 import 未在 requirements.txt 声明: {sorted(missing)} "
        f"（#65：干净环境 pip install -r 后不可用）")


def test_tomlkit_is_declared_with_version_pin():
    """#65 直接回归：tomlkit 必须声明且带版本 pin（与 vendored 快照对齐）。"""
    req = (_ROOT / "requirements.txt").read_text(encoding="utf-8")
    m = re.search(r"^tomlkit==([\d.]+)\s*$", req, re.M)
    assert m, "requirements.txt 缺 tomlkit==<pin>（#65）"
    assert m.group(1).count(".") >= 2, "版本 pin 须完整三段"
