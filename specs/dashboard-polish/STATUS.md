# Dashboard 逐页精修进度

[需求与验收矩阵](../../docs/superpowers/plans/2026-11-29-ux-polish-requirements.md)

| 范围 | 状态 | 下一道门禁 |
|---|---|---|
| P0：云端横排、池标题与用量归属（#101，版本记录 #102） | 已合并；发布前目视与几何补验未过。Mac 评估时运行 7.12.25，未重启 | 目标名称可读，写操作控件不被遮挡。不以分栏数、pytest 绿或 PR 合并替代验收 |
| P0 补修：模型名称和路由候选身份 | **已合并 #103 并部署 7.12.27**：候选名称独占行 + 容器定列 + 详情展开；云模型行全宽 + 详情展开；面板重建保焦点。浏览器门禁修前 RED、修后 8/8；Mac 全量 3254/0；Linux 同 SHA 验收 PASS（3250/4 基线内，几何门禁 8/8） | —（上线金丝雀 PASS：/health 7.12.27、注册表非空、discovery 32） |
| P1a：页内分类 | **已合并 #105（merge 44f48cd，7.12.29），未部署**（P1 阶段不打 tag、不重启，部署窗口另行裁决）：模型页引擎/厂商 Tab（固定引擎序 + 未知字母序 + other + cloud 恒末位；默认 = 固定序首个含运行/休眠引擎；角色信息留卡内）、路由页池名 Tab（mppanel tabpanel + 未配置 badge + 池删除回退 + _inline 锚点自动切中 + 树视图全量）、云端厂商 chips（>1 才出现）。共享 UITabs（aria tablist + roving tabindex + 持久化 + `filter` 允许名单）。整分支终审（0 Critical/3 Important/5 Minor）修复落 7.12.29：badge 点击爬 closest、路由 bind 重建 sync、目录预热排除 tab 手势、chips 复用 bind 补键盘 roving（全部 RED→GREEN）。浏览器门禁 `dashboard_tabs_p1a.cjs`：pre-Tab main RED / 修后 8/8（含终审后新增 chips 键盘 + 路由零取数两步，修前均 RED）；Mac dashboard 551 全绿（+5）；全量 unit+integration 3292/0；Linux 同 SHA（fe4a036）验收 PASS 已回执 PR | 终审后 SHA 变化（7.12.29），Linux 复核新 SHA 或接受 Mac 证据裁决；部署与否单独裁决 |
| P1b：请求工作台 + 共用窄屏壳 | **已合并 #110（merge 7b4b73d，7.12.31），未部署（P1 阶段不打 tag，部署窗口另行裁决）**：筛选带移出卡头（标题/计数一行，1024/768px 标题 16×96 竖排根修）；≤720px 窄屏列优先级（CSS 隐藏 tokens/dur/cache/agent，详情行恒含完整模型名+耗时/Tokens/缓存兜底，不写回用户选列）；模型/客户端 ellipsis + `#reqTable` 局部滚动护栏；`.if-topbar` 护栏 + ≤720/≤480 收窄（390px 六区横滚 418>390 根修）。新门禁 `dashboard_workbench_p1b.cjs`：pre-fix main RED / 修后 8/8 PASS；tabs/readability 回归 8/8；dashboard 单测 568（+17）；全量 3309/0（+17）；终审 0C/8I/2M 修复轮已落（见 README v7.12.30 行） | 合并前 Linux 同 SHA 验收（B1 规则 + 三门禁 8/8 + 195px 专项）；部署与否单独裁决 |
| P1c-1：接入、路由、模型、状态布局 | 已实现（7.12.32 阶段提交，未部署）；接入行与卡头、池宽与名称/操作、紧凑指标与部署入口、遥测轨与活跃空态。Mac dashboard 583/0，四页浏览器矩阵 16/16 + 遥测全隐藏专项。委托参考 `5cfd2ef` 经逐项重审收编 | 与后续阶段统一走 PR、双端验收 |
| P1c-2：状态、用量、配置 | **已实现，7.12.33 候选，未部署**：配置策展模型身份独立全宽行，厂商管理移出窄表格；用量 KPI/时间窗分层与同源趋势文本表，模型身份/归属可读，null/0/partial 成本及 unknown 覆盖语义保持；状态维护渐进披露，接入地址复制与能力包阶段/失败/重试同卡呈现。P1c-2 浏览器矩阵 16/16；配置/状态/能力包聚焦测试通过 | 与 P1c-1/P2 统一全量、终审与双端验收 |
| P2：设备与主机监控 | **已实现，7.12.33 候选，未部署**：`_system_info` 一分钟 loadavg 按核归一、缺失/非法 null、0 与 >100 保真，OpenAPI 同步 nullable；前端保留 null，文案「1 分钟负载（按核归一）」。Apple 16/32GB + 24GB 预算 → 50% 填充/75% 预算刻线，预算非可用容量；压力 1/2/3 与未知语义；NVIDIA 0W/0% 保真、缺测轨隐藏；fresh/stale/unconfirmed 保持。P2 定向 101 项与浏览器 16/16 通过 | 全量回归、整分支 fresh-context 终审、Linux 同 SHA 验收；不替代真实 GPU operational 验收 |

## 验收基线（可证伪）

- Mac 全量基线（2026-11-30，本 PR）：`tests/unit/ + tests/integration/` → **3254 passed / 0 failed**。
- Ubuntu 已知环境基线（vince-pc，2026-11-29）：以下 4 例失败为环境族，不属于回归：
  - `tests/unit/test_connect_clients.py::test_apply_then_rollback_restores_bytes_and_unrelated_settings[codex]`
  - `tests/unit/test_connect_clients.py::test_missing_file_rollback_removes_only_managed_file[codex]`
  - `tests/unit/test_connect_clients.py::test_malformed_or_conflicting_config_leaves_original_untouched`
  - （以上三例同因：本机缺 tomlkit，`ConnectError: codex: tomlkit not installed`）
  - `tests/integration/test_parent_watch_orphan.py::test_gateway_exits_after_parent_sigkill`（本机无 `/bin/zsh`）
- 规则：**签收 = 基线外新增失败 0**；基线本身变化须先修改本清单再签，不允许用「既有环境」叙事吞掉新失败。
- 注：隔离门禁用例时不要给整个套件注入非默认 `IFF_STATE_DIR`（5 个路径类用例按缺省 `~/.inferfabric` 断言，会假失败）。

## 发布纪律

- P0 通过前不打 `v7.12.26` tag；tag 属发布动作，与部署同门禁（需求评估 → tag → 重启 → 重启后检查）。
- 生产 Mac 网关 **7.12.27**（2026-11-30 部署，tag `v7.12.27` → `7e0ceb3`；`iff-post-restart-check.sh` PASS）。此前 7.12.25→7.12.26 的候选代码在补验前未上线，未打 `v7.12.26` tag。

不在范围：更换六区导航、改模型路由策略、生产库迁移、新增特权 GPU 探针。