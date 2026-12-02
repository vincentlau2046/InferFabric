# Dashboard 逐页精修进度

[需求与验收矩阵](../../docs/superpowers/plans/2026-11-29-ux-polish-requirements.md)

| 范围 | 状态 | 下一道门禁 |
|---|---|---|
| P0：云端横排、池标题与用量归属（#101，版本记录 #102） | 已合并；发布前目视与几何补验未过。Mac 评估时运行 7.12.25，未重启 | 目标名称可读，写操作控件不被遮挡。不以分栏数、pytest 绿或 PR 合并替代验收 |
| P0 补修：模型名称和路由候选身份 | **已合并 #103 并部署 7.12.27**：候选名称独占行 + 容器定列 + 详情展开；云模型行全宽 + 详情展开；面板重建保焦点。浏览器门禁修前 RED、修后 8/8；Mac 全量 3254/0；Linux 同 SHA 验收 PASS（3250/4 基线内，几何门禁 8/8） | —（上线金丝雀 PASS：/health 7.12.27、注册表非空、discovery 32） |
| P1a：页内分类 | **已合并 #105（merge 44f48cd，7.12.29），未部署**（P1 阶段不打 tag、不重启，部署窗口另行裁决）：模型页引擎/厂商 Tab（固定引擎序 + 未知字母序 + other + cloud 恒末位；默认 = 固定序首个含运行/休眠引擎；角色信息留卡内）、路由页池名 Tab（mppanel tabpanel + 未配置 badge + 池删除回退 + _inline 锚点自动切中 + 树视图全量）、云端厂商 chips（>1 才出现）。共享 UITabs（aria tablist + roving tabindex + 持久化 + `filter` 允许名单）。整分支终审（0 Critical/3 Important/5 Minor）修复落 7.12.29：badge 点击爬 closest、路由 bind 重建 sync、目录预热排除 tab 手势、chips 复用 bind 补键盘 roving（全部 RED→GREEN）。浏览器门禁 `dashboard_tabs_p1a.cjs`：pre-Tab main RED / 修后 8/8（含终审后新增 chips 键盘 + 路由零取数两步，修前均 RED）；Mac dashboard 551 全绿（+5）；全量 unit+integration 3292/0；Linux 同 SHA（fe4a036）验收 PASS 已回执 PR | 终审后 SHA 变化（7.12.29），Linux 复核新 SHA 或接受 Mac 证据裁决；部署与否单独裁决 |
| P1b：请求工作台 + 共用窄屏壳 | **已合并 #110（merge 7b4b73d，7.12.31），未部署（P1 阶段不打 tag，部署窗口另行裁决）**：筛选带移出卡头（标题/计数一行，1024/768px 标题 16×96 竖排根修）；≤720px 窄屏列优先级（CSS 隐藏 tokens/dur/cache/agent，详情行恒含完整模型名+耗时/Tokens/缓存兜底，不写回用户选列）；模型/客户端 ellipsis + `#reqTable` 局部滚动护栏；`.if-topbar` 护栏 + ≤720/≤480 收窄（390px 六区横滚 418>390 根修）。新门禁 `dashboard_workbench_p1b.cjs`：pre-fix main RED / 修后 8/8 PASS；tabs/readability 回归 8/8；dashboard 单测 568（+17）；全量 3309/0（+17）；终审 0C/8I/2M 修复轮已落（见 README v7.12.30 行） | 合并前 Linux 同 SHA 验收（B1 规则 + 三门禁 8/8 + 195px 专项）；部署与否单独裁决 |
| P1c-1：接入、路由、模型、状态布局 | **已合并 #112（merge 36ab9b5，7.12.33），未部署**：接入/设置行改 flex 工具类、接入卡头窄屏纵排；路由池单列全宽、候选两段式 + 整行换行 + 完整目标键盘/触屏可达 + 同行操作底对齐；模型页面板头去重、部署细行、引擎指标紧凑态；状态页遥测轨按可见段收缩、活跃卡不随邻卡等高拉伸、异常表窄屏换行、页面域空态紧凑。委托参考 `5cfd2ef` 经逐项重审收编 | 部署与否单独裁决 |
| P1c-2：状态、用量、配置 | **已合并 #112（merge 36ab9b5，7.12.33），未部署**：配置策展模型身份独立全宽行（修掉模型名被压至 0px）、厂商管理移出窄表格、协议证据段头一次、关面板回焦、单次触控恰一次切换；用量 KPI 归组 + 时间窗独立 + 趋势同源文本表 + 模型身份/厂商可读；null/0/partial 成本与 unknown 覆盖语义保持；状态维护渐进披露；接入 Base URL 可复制（非凭据）；能力包已安装/安装中·阶段/失败原因/同卡重试。修复：provider 刷新失败时收起陈旧策展面板（d2d2060） | 部署与否单独裁决 |
| P2：设备与主机监控 | **已合并 #112（merge 36ab9b5，7.12.33），未部署**：`_system_info` 一分钟 loadavg 按核归一、`/proc/loadavg` 失败回退 `os.getloadavg`、缺失/非法 null、0 与 >100 保真，OpenAPI nullable；store 保 null，文案「1 分钟负载（按核归一）」/「不可用」。Apple 16/32GB + 24GB 预算 → 50% 填充/75% 预算刻线（预算≠可用容量）；压力 1/2/3 与未知语义；NVIDIA 真 0 保真、缺测轨隐藏、详情保留解释；采样新鲜度不变；首屏设备子键分批发布的空快照竞态修复。修复：旧响应遥测值被能力门控清空（7169129） | 不替代真实 GPU operational 验收；部署与否单独裁决 |
| 统一回执（#112） | Mac 全量 unit+integration **3367/0**；Linux 同 SHA（d26e01c）**3363 + 4 既有环境族**（tomlkit ×3、无 /bin/zsh）；六组浏览器门禁双端全 PASS（p1c1/p1c2/p2 各 16/16、readability 8/8、tabs 8/8、workbench 8/8 + 195px 专项）；组装/版本 smoke 通过；PR-14 三文件零字节差分。注：Linux 全量在该机 1024 软 fd 限下两次于收尾阶段触到 `EMFILE`（测试套件句柄累积 + 主机并发负载，非本分支改动），以进程级 `ulimit -n 8192` 复跑取得完整结果；该环境脆弱性属既有测试基建。独立终审上游连续 503/404（fabric-max/fabric-lite/ocx 路由均不可用），最后一名评审在终止前独立复跑全量 3367/0 并确认两项回归；终审以作者自审补充完成，如需二次独立审查可后补 | 下一部署窗口按发布纪律另行裁决 |
| 补做独立终审（合并后） | **#112 合并后上游恢复，补派独立评审：Ready，0 Critical / 0 Important / 6 Minor**；两项在周期内修复（7169129 旧响应遥测、d2d2060 陈旧策展面板）复核通过；对抗性 ID 转义实测干净。Minor 1–5 已随 7.12.34 落地（超预算刻线区分、门禁单行断言恢复、能力包终态中文标签、空态指引恢复 + 195px 紧凑保持、死 CSS 清理）；Minor 6 为提交署名规范（此后生效，历史不改写） | — |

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
- 生产 Mac 网关 **7.12.47**（2026-12-02 部署，tag `v7.12.47` → `288758a`；`iff-post-restart-check.sh` PASS：/health 7.12.47、注册表非空、云端 discovery 18 模型成功行）。内容：#137——CI fresh-VM 时钟锚定收口（#74；重启前实测运行 7.12.37）。**7.12.38–7.12.46 整批未单独部署、随本次一并上线**：#124（#123 provider 删除级联清理）、#126（#107 引擎词表归一）、#127+#132（#65/#44 tomlkit + 导入覆盖守卫）、#128（#125 secrets 测试隔离）、#129（#100 双键注册表收口）、#131（#42 post-commit relax 本地池路径）、#133（#76 Apache-2.0）、#134（#75 仓库卫生）、#136（#74 CI 双平台兜底 + pyproject pythonpath）、#135（#60 双机协同文档）。vince-pc 生产网关 2026-12-02 10:03 CST 用户授权、本端执行重启至 7.12.47：重启前实测运行 **7.12.36**；`iff-post-restart-check.sh` PASS（/health 7.12.47、注册表非空、云端 discovery 18 模型成功行；微云请求 SKIP——未设 IFF_SMOKE_KEY_FILE）。首跑验收 FAIL 为旧进程 17s 优雅退出与新进程绑定 ：8999 的空档时序，复跑 PASS，非服务缺陷。
- 生产 Mac 网关 7.12.37（2026-12-01 部署，tag `v7.12.37` → `d483d51`；`iff-post-restart-check.sh` PASS：/health 7.12.37、注册表非空、云端 discovery 18 模型成功行）。内容：#121——cost_of_row 封顶 cached = min(cached, tin)（#109 I-2，用户裁决改语义，异常行缓存折扣不超真实行量级）+ I-3 cache_write 口径披露（STATUS 已知边界第 4 条）。#109 五项全部闭环，issue 已关。
- 7.12.36（2026-12-01 部署，tag `v7.12.36` → `d50957e`；`iff-post-restart-check.sh` PASS：/health 7.12.36、注册表非空、云端 discovery 18 模型成功行）。内容：#119——改价热更新（#118：tag/discover/cloud reload/SIGHUP 四条路径即时刷新计费价格表，改价不再需重启）+ #109 N-1/N-2（NaN 三层防御、tag 文案）。运行时冒烟（隔离端口）：tag 改价 4.6→3.0→2.3 同进程即时重算。
- 7.12.35（2026-12-01 部署，tag `v7.12.35` → `cf0b0a3`；`iff-post-restart-check.sh` PASS：/health 7.12.35、注册表非空、云端 discovery 26 模型成功行；生产端 `GET /` 确认新 Dashboard 标记在场——apply 翻转 `.on` 高亮代码 ×7，/api/snapshot 顶层 served_name 在场）。内容：热修 #116——二级 Tab 可视高亮跟随选择（路由/模型/云端厂商 chips 三处），能力包托管模型显示有效路由名（内部 pack- 名收进 title）。
- 7.12.34（2026-12-01 部署，tag `v7.12.34` → `c0e7f3d`；`iff-post-restart-check.sh` PASS：/health 7.12.34、注册表非空、云端 discovery 24 模型成功行；生产端 `GET /` 确认新 Dashboard 标记在场）。重启前运行版本实测为 7.12.29（STATUS 的 7.12.27 行为旧记录）。此前 7.12.25→7.12.26 的候选代码在补验前未上线，未打 `v7.12.26` tag；7.12.28–7.12.33 各版本均未单独部署，随 7.12.34 一并上线。

不在范围：更换六区导航、改模型路由策略、生产库迁移、新增特权 GPU 探针。
## #107 引擎词表归一（7.12.39）

- `ENGINE_ORDER` 改用真实注册组键（`config._ENGINE_ATTR` 全集）：
  `tts_server`/`asr_server` 替换不存在的死键 `'tts'/'asr'`；`ollama_daemon`
  经 `engineGroupKey()` 归组到 `ollama`（用户裁决 2026-12-01：合并方案，
  双形态不分裂、badge 合并、不参与默认选中的缺陷随之消除）。
- `ENGINE_LABEL` 三处（inference/overview/deploy）补 `tts_server:'TTS'`、
  `asr_server:'ASR'`、`ollama_daemon:'Ollama'` —— 状态页 badge、部署页
  不再露出 Capitalize 原始名。
- 测试：test_models_page_tabs.py 4 例 RED→GREEN（标签归一 / 组合并不
  分裂 / 默认选中覆盖 ollama_daemon / ENGINE_ORDER ⊇ 注册组键防漂移）；
  浏览器门禁样本补三类真实 type + 原始名禁现断言，8/8 PASS；全量 3404。
