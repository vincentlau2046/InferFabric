# 测试套件与真实 secrets.env 硬隔离（#125）— 状态

版本：7.12.40 · 分支：`fix/test-secrets-isolation-125` · 日期：2026-12-01

## 事故背景（2026-12-01）

20:43 网关重启后四家云厂商（AtlasWork-MaaS / Qianfan-Token / tathr / tathr-glm）
全部 `$IFF_*_KEY not set` → 上游 401 → 池冷却 → `no_ready_target`，
150+ 请求 503，持续约 70 分钟，直至 workbuddy 临时恢复 AtlasWork 单家。

`~/.inferfabric/secrets.env` 备份（`secrets.env.clobbered-20261201-2058`）
显示 4 个真实厂商键全部消失，仅剩 3 个测试夹具键
（`IFF_PROV_A_KEY` / `IFF_PROV_B_KEY` / `IFF_TEST_PROVIDER_KEY`）。

## 根因（两层）

**层 1 — 键消失的外部执行者（未定罪，19:37–20:40 窗口）**：
测试套件经全量金丝雀证明对 secrets.env **只增不删**（append-only），
不可能删键；19:37–20:40 有套件之外的行为改写了该文件（workbuddy 会话嫌疑最大，
待用户确认）。层 1 不是本 PR 范围。

**层 2 — 仓库缺陷（本 PR 修复）**：三个测试文件
（`tests/unit/config/test_cloud_alias.py`、`test_cloud_curation.py`、
`tests/unit/proxy/test_cloud_alias_routing.py`）用带明文 api_key 的夹具
provider 构造**真实** `CloudDiscovery`（`_secrets_mgr` 未桩）→ `save_config` →
`_serialize_providers` 明文 key 迁移 → `self.secrets` 属性兜底
`SecretsManager()` = **真实** `~/.inferfabric/secrets.env` →
夹具键被静默写入生产密钥文件（实锤：上述 3 个夹具键存在于生产文件）。
附带风险：`_inject_secrets_env()` 同路径兜底会把真实键经 `setdefault`
读进测试进程环境。

## 修复

| 文件 | 内容 |
|---|---|
| `tests/conftest.py` | autouse 夹具 `isolate_production_secrets`：monkeypatch `SecretsManager.__init__`（默认路径 → `tmp_path/_isolated_secrets.env`）与 `CloudDiscovery._inject_secrets_env`（无参调用 → 读同一隔离文件）。显式传 path 的用法（绝大多数测试的 tmp 桩）不受影响；隔离文件名刻意避开 `secrets.env` 惯例（评审发现：同名会与测试自写的桩文件相撞，inject 读到桩键污染 environ） |
| `tests/unit/test_secrets_isolation.py` | 新增 2 例回归钉：路径层（pytest 内 `SecretsManager()` 默认路径 ≠ 生产文件，纯断言零写入）+ 行为层（明文 key 迁移落点必须隔离；monkeypatch HOME → tmp 假 HOME，RED 时写入也只发生在 tmp 内，零真实副作用） |

不改任何生产代码 —— 缺陷在测试基建的兜底路径，修复收口在测试侧；
`SecretsManager`/`CloudDiscovery` 生产语义（真实运行时必须用真实路径）保持不变。

## 测试（RED→GREEN）

- **RED**（摘除夹具跑新增 2 例）：2 failed —— 路径层断言失败 +
  行为层 `IFF_LEAK_CANARY_KEY` 泄进（假）HOME 生产路径；零真实副作用。
- **GREEN**：2 passed。
- **金丝雀终验**：4 个写 secrets 的测试文件（3 个夹具 writer + 新增隔离测试）
  在 `HOME=<tmp金丝雀>` 下全绿（78 passed），金丝雀 secrets.env
  逐字节未动（仅含预置 `REAL_CANARY_ONE` 行）—— 套件对生产文件零读写。

## 验收证据（Linux / vince-pc，2026-12-01）

- `python3 -c "import inferfabric"` → smoke OK 7.12.40。
- `tests/unit/` → **3255 passed / 0 failed**。
- `tests/integration/` → 150 passed / 1 failed =
  `test_parent_watch_orphan.py::test_gateway_exits_after_parent_sigkill`，
  vince-pc 环境基线失败（本机无 `/bin/zsh`），干净 main 同样复现；
  **基线外新增失败 0**。
- 转发核心零改动；无迁移；无生产代码改动。

## Cross-review（fresh-context subagent，2026-12-01）

- 实证复核：GREEN 25 passed；`--noconftest` RED 演练 2 failed（与断言预期
  完全一致），跑前跑后对真实 secrets.env md5 守护逐字节未动 —— RED 安全性
  实证成立。覆盖面核实：生产代码对 secrets.env 的访问全部收口在两个被
  patch 的符号上；autouse 对 integration（附带收益：真实键不再进测试进程
  environ）与 operational（独立进程 HTTP，零波及）均无回归。
- **Blocking：无。终审 APPROVE。**
- Nit 处置：① inject 的 `os.environ.setdefault` 不归 monkeypatch 管、
  `IFF_*` 键跨测试存活 —— 既有行为非本回归，teardown 强收会与测试自身
  monkeypatch undo 撞序，**文档化为已知边界**（见下）；② docstring 措辞
  收窄 + 边界注明（已采纳）；③ README 版本表 7.12.36–40 缺行 —— 已补齐
  （36–39 为存量漂移，按各 PR 提交信息回填）；④ staticmethod 解包注释
  归因修正为「描述符语义，全部 py3 成立」（已采纳）。

## 已知边界 / 后续（不在本 PR 范围）

1. 层 1 归因（谁在 19:37–20:40 改写了生产 secrets.env）待用户确认；
   套件已自证清白（append-only + 本 PR 后连写都隔离）。
2. 生产侧恢复：Qianfan-Token / tathr / tathr-glm 三家 provider 配置
   （cloud_provider.yaml）与键需补回；运行时文件含 3 个夹具键待清理。
3. 可选加固（#125 已建议）：启动时全部启用 provider 均无键 → ERROR +
   AnomalyEvent（本次 70 分钟静默 401 风暴本可即时报警）。
4. 测试进程 environ 残留（评审 Nit ①）：隔离文件注入的 `IFF_*` 键存活到
   进程结束（最坏情形已从真实键降为夹具键）；根治 = secrets 显式依赖注入
   （`secrets` 属性懒加载兜底对 pytest 之外的进程内消费者仍是地雷），
   建议 follow-up issue。
