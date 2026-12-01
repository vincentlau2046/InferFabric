# 云端模型缓存命中价格（price_cache_hit）— 状态

版本：7.12.30 · 分支：`feat/cloud-price-cache-hit` · 日期：2026-11-30

## 背景与口径

云端模型此前只有输入/输出两价。实际账单是三价：输入 / 输出 / **缓存命中**
（OpenAI `prompt_tokens_details.cached_tokens`；Anthropic `cache_read_input_tokens`）。
数据链路已具备：`proxy/usage.normalize_usage` 双协议归一
（prompt_tokens = 总输入**含**缓存命中部分；prompt_tokens_cached = 命中子集），
请求日志列 `tokens_in_cached` 已存在 —— 缺的只是价格字段与计价公式。

**计价公式（唯一口径，cost_of_row）**：

```
(tin − cached) × price_input + cached × price_cache_hit + tout × price_output
```

- `price_cache_hit ≤ 0 = 未配置 → 命中部分按 price_input 保守计费`：
  公式精确退化为旧口径（tin×price_input + tout×price_output），账目不漂移。
  0 不表示「缓存免费」——真实厂商无此定价，按 0 计会在高命中路线上
  系统性少算成本（测试 `test_zero_cache_price_degenerates_to_old_formula` 钉死）。
- 防御：`cached > tin`（异常行）→ 未缓存部分钳零，不产生负输入成本。

## 改动面

| 文件 | 内容 |
|---|---|
| `metrics_aggregator.py` | `cost_of_row` 缓存感知公式；`CloudModelPrice.price_cache_hit`；实时样本补记 `tokens_in_cached`；`/api/token-curve` 云端桶费用改走 `cost_of_row`（消灭双计价口径） |
| `cloud_discovery.py` | `_SPEC_FLOAT_KEYS` + `CloudModel.price_cache_hit` + caps 暴露 + `_serialize_providers` 落盘（0 合法值）+ `_merge_model_spec` 合并 + 两处 `known` 集 |
| `proxy_manager.py` | `_load_price_config` 双路（CloudModel / spec 回退）携带缓存价；配价判定含 `price_cache_hit > 0` |
| `proxy/handler.py` | tag 动作浮点循环 + GET providers `model_specs` 回填（属性第五键） |
| `monitor_report.py` | `_prices_fingerprint` 含缓存价（改价即作废报告缓存，M2 语义延伸） |
| `dashboard/js/cloud.js` | 属性弹窗「缓存命中价格」输入（`_ATTRS_PRICE_KEYS`/`_ATTRS_LABELS` 数据驱动） |
| `__init__.py` / `README.md` | 版本 7.12.30 + 版本历史行 |

## 测试（RED→GREEN）

新增 `tests/unit/test_price_cache_hit.py` 23 例：
缓存命中计价 5（含退化/钳零/本地与未配价不变）、默认值 1、
**DB 回填样本形状 3**（`_replay_from_db`/`refresh_from_db` 携带
`tokens_in_cached` + 回放与实时计费等价端到端）、spec 全链路 8、
价格指纹 2、handler tag 接受/拒绝 2、`_load_price_config` 双路 2。
既有 `test_provider_models.py::test_get_exposes_curation_fields` 契约更新
（GET 载荷新增 `price_cache_hit: None` 三态键）；
`test_cloud_spec_attrs.py` 回填断言补 `price_cache_hit` 设值往返。

## Cross-review（fresh-context subagent，2026-11-30）

- **B1（Blocking，已修）**：`_replay_from_db`/`refresh_from_db` 两条 DB
  回填路径丢失 `tokens_in_cached` → 重启后回放样本把命中部分按输入价计，
  `/api/metrics` 与 monitor_report 成本漂移。修法：两条回填路径补字段 +
  3 例回放形状回归（修前 RED / 修后 GREEN）。
- Nits（已采纳）：GET 回填补设值往返断言；「逐位一致」措辞修正为
  「数学等价（舍入后无可辨差异）」。
- 评审结论（B1 修复后）：APPROVE。

## 验收证据（Linux / vince-pc，2026-11-30）

- `python3 -c "import inferfabric"` → smoke OK 7.12.30。
- `tests/unit/` → **3164 passed / 0 failed**。
- `tests/integration/` → 150 passed / 1 failed =
  `test_parent_watch_orphan.py::test_gateway_exits_after_parent_sigkill`，
  属 dashboard-polish STATUS 已记录的 vince-pc 环境基线失败（本机无 `/bin/zsh`）；
  干净 main 同样失败复现（非本 PR 引入）。**基线外新增失败 0。**
- 转发核心零改动；无迁移。

## 已知边界（实施方裁量）

1. Anthropic 中转若上游 usage 不含 `cache_read_input_tokens`（归一后 cached=0），
   该行按全输入价计 —— 保守不多算，缓存折扣待上游数据补齐后自动生效。
2. `CloudModelPrice.price_cache_hit=0` 与「显式免费缓存」不可区分（见口径节，
   刻意取舍）；若未来出现免费缓存厂商，需引入显式 null 三态。
3. `cloud_presets.yaml` 预设模板未加缓存价示例（运行时按模型配置，预设可后续补充）。
4. **Anthropic cache_write 按 1× 输入价计（#109 I-3，披露）**：`normalize_usage`
   把 `cache_creation_input_tokens` 折入 prompt 总量但不算命中 → cache 写入
   部分实际按 `price_input` 计费；Anthropic 官方口径为 1.25× 输入价，故该
   路线**少算 0.25× 写入部分**（保守方向，不多收）。既有行为、非回归；
   真修需新增 cache_write token 维度贯穿归一化/迁移/计价/指纹/报表，
   待 Anthropic 路由 prompt caching 流量到可见量级再立项。
5. **cached > tin 异常行封顶（#109 I-2，2026-12-01 用户裁决改语义）**：
   `cost_of_row` 封顶 `cached = min(cached, tin)` —— 异常行的缓存折扣不得
   超出真实行 token 量级；此前 cached 全额 × pch 会给不存在的 token 打折
   （pch ≪ price_input 时少计账）。正常行（cached ≤ tin）逐位不变。

## 后续：#118 改价热更新 + #109 N-1/N-2（7.12.36）

- **#118 热更新缺口修复**：`ProxyManager.refresh_metrics_prices()` 为统一同步点；
  tag 写操作、`/admin/cloud/discover`、`/admin/cloud/reload`（同根因补充）、
  `ConfigReloader.reload_all`（仅 cloud 重载成功后；刷新失败如实上报 `prices` 域）
  四条路径均即时刷新聚合器价格表，改价不再需重启。
- **#109 N-1**：tag 空操作文案列出全部可接受键（含三个价格键）。
- **#109 N-2**：NaN/Inf 三层防御 —— handler 400（`must be finite`）、
  `update_model_spec` ValueError 兜底、`_load_price_config` 模块级 `_finite_or_zero`
  压 0（防手编 YAML `.nan` 污染成本字段 + 永久作废报告缓存）。
- 验证：`tests/unit/proxy/test_price_hot_reload.py` 17 例 RED→GREEN；
  全量 3395 passed；隔离端口（18927）+ 临时 state dir 运行时冒烟：
  discover 后 cost 0→4.6 即刻生效，tag 改价 4.6→3.0→2.3 同进程即时重算
  （与手算口径逐位吻合），NaN/空 tag 400 文案实测。
- 遗留：#109 I-2（cached>tin 钳制语义）待用户裁决；I-3（Anthropic cache_write
  1.25× 口径）待补文档或修。

## 后续：#100 双键注册表斜杠过滤残留（7.12.41）

#97/#98 收口 catalog + 全局 models 两处后，其余同根因消费方收口：
统一口径 = 按 `(provider, model_id)` 对象属性去重（#72 `routable_entries`
同源），不再依赖 `" /" not in k` 键形猜测 —— 上游 namespaced id
（`kimi/k3.1-pro` 等，生产请求日志实测在用）短键与前缀键都含 `/`，
键形过滤整类漏计/漏列。

- **R1 `/v1/models`**：云合并改 `_dedup_cloud_registry`（handler 模块级
  助手）；跨 provider 短名碰撞（两个 glm-5）各自列出（owned_by 区分），
  仅对本地 id 让位；provider 前缀键不再作为独立条目。
- **R2 价格键空间**（proxy_manager `_load_price_config`）：spec 回退 +
  注册表双键 + `model_id` 属性拼写全部入表（`setdefault`，已配价不被
  未配价碰撞方覆盖）；请求日志 `model=kimi/k3.1-pro` 的行不再静默
  unpriced。spec 写入后 rebuild 注册表（生产 `update_model_spec` 路径），
  价格经 CloudModel 对象属性入表。
- **R3 discover/reload 计数**：`cloud_models` 计数与 models 列表按签名
  去重（原 `" /" not in k` 把 3 唯一模型报成 1）。附带修复：reload 从
  硬编码 `IFF_DATA_DIR/cloud_provider.yaml` 改为无参 `reload()`（回退
  实例构造路径，proxy_manager:110 同一文件）—— 非默认路径实例不再
  重载错文件，单测不再读到真实生产配置。
- **R4 provider-impact**：`routable_count` 改 `len(routable_entries(name))`
  （原过滤使含 namespaced id 的 provider 恒报 0）。
- **别名撞名空间**：改注册表全键（纵深防御）。主防线是 validate_alias
  的 `/` 禁令（别名本就无法等于 namespaced id）；全键入集保证即便未来
  放宽命名规则也不发生静默遮蔽。
- 验证：`tests/unit/proxy/test_namespaced_models_100.py` 7 例
  RED→GREEN（R1×2/R2×2/R3×2/R4×1）；全量 unit+integration 通过
  （test_v1_models.py 云条目 stub 补 provider/model_id 对象属性对齐
  新契约）。
