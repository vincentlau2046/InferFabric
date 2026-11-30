# Dashboard P1c-2 / P2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: `superpowers:executing-plans`; keep the P1c-2 and P2 commits independently testable. No production work is part of this plan.

**Goal:** Complete the adjudicated remaining dashboard scope: view the real target before acting, read usage without inventing cost or location, and distinguish a sample from unavailable platform metrics.

**Architecture:** Preserve six hash routes, existing state and endpoint contracts, browser event delegation and the warm-console design tokens. P1c-2 is display-only. P2 changes the existing system info projection for a nullable one-minute load reading and uses device capabilities plus the same snapshot already consumed by the status page. No new polling, subprocesses in the sampling code, forwarding changes, or production operations.

**Tech Stack:** Python 3.10+, Python pytest/Node vm, HTML/CSS/native JS, vendored IFCharts, locally installed fixture Chromium.

**Spec:** [需求与验收矩阵](2026-11-29-ux-polish-requirements.md) §P1c/P2 and [STATUS](../../../specs/dashboard-polish/STATUS.md). P1c-1 has its own [plan](2026-11-30-dashboard-p1c1-four-pages.md).

## Global Constraints

- Single implementation owner. Sequential stage commits in the existing sandbox; no integration into the running production checkout between versions. One combined PR after review and same-SHA acceptance; no deployment, restarts, release tag or live model requests. Patch numbering against the actual integration base, one increment per round.
- PR-14 files (`chat_handlers.py`, `forwarder.py`, `response_cache.py`) stay identical to the merge base. P1c-2 does not change backend handlers. P2 can change only the system-info projection, not request handling.
- No changes to password, key, confirmation, alias, curation, pack install, quota or routing semantics. Do not render credentials or use real config, logs or data in fixtures. Existing escaped HTML convention applies to all server values.
- Capture before/after with the same fixture. Run 390/768/1024/1440 × light/dark × 100%/200% reflow equivalent for changed surfaces, plus existing workbench, tabs, and readability gates. Mark real hardware observations separately from mocked ones; no GPU operational run without a window.

## Review Focus

- Provider names and model IDs with common prefixes, `/` or HTML-significant characters retain their original event arguments and full displayed names; opening or closing a curation surface issues no configuration write (Task 1).
- A `null` cost is not ¥0. Partial cost remains a lower bound, real ¥0 remains zero, and unknown target/location stays covered in totals without fake rows (Task 2).
- Changes within this UI never destroy existing file-change confirmations or unmask credentials; install stage/failure stays local to the right pack and one action performs one write (Tasks 1/3).
- Data arriving while combined DOM regions are hidden does not resurrect old content/steal focus. Summary controls and full-length identifiers must remain keyboard/touch accessible after reflow (Tasks 1–3).
- Load `0` is real, `null` is not; demand may exceed 100%. Unsupported power/temp/clock/utilization never look like 0; physical memory denominator is not the budget (Task 4).

## Task 1: Cloud connection and model curation identity

**Files:** `inferfabric/dashboard/fragments/cloud.html`, `inferfabric/dashboard/js/cloud.js`, `inferfabric/dashboard/fragments/style.css`, tests in `tests/unit/dashboard/test_cloud_*` and new `tests/interactive/dashboard_p1c2.cjs`.

**Interfaces:** Consume `/admin/cloud/providers` existing `providers`, `candidates`, `enabled_models`, `model_specs`, `routable_caps`. Maintain `provider-models`, `cpm-toggle`, `cpm-add`, `cpm-attrs`, `cpm-alias`, `cpm-remove` and their existing `data-provider`/`data-model` values. Render connected/configured list first; adding a provider is visibly secondary.

- [ ] RED: pick a provider with 11+ slash-names, two protocol badges and mixed declared/discovery rows. Test `nameClientWidth > 0`, entire identity wraps rather than disappearing, installed row control boxes do not overlap, and status/protocol controls remain usable at 390/195 CSS px. Verify there is one protocol group per discovery section, not once per model, and one `cpm-toggle` for the specific checkbox.
- [ ] Implement `renderModelPanel(p)` with a full-width identity row. Put the discovery checkbox beside its associated `cpm-id` label, with buttons as siblings (not descendants of the checkbox label). `overflow-wrap:anywhere` protects a single long token. Keep selected provider in a full-width panel outside the scrollable provider table if that table otherwise forces curation to its min-content width. Reorder the provider list ahead of add controls; keep form field IDs and readiness errors.
- [ ] GREEN: browser opens model management and performs keyboard/open-and-cancel or trial pointer interactions, with all writes intercepted. Existing `test_cloud_models_page`, `test_cloud_alias_attrs`, `test_cloud_alias_copy`, `test_cloud_edit_attrs`, `test_cloud_panel_css` pass. Commit `feat(dashboard): 云端配置模型身份行及添加厂商入口`.

## Task 2: Usage hierarchy, readable model identity, text trend view

**Files:** `fragments/usage.html`, `js/usage.js`, page-scoped `fragments/style.css`, `tests/unit/dashboard/test_usage_panel.py`, shared P1c-2 browser fixture (paths relative to dashboard root for product files).

**Interfaces:** Consume `/api/monitor-report` shape and the existing `WINDOWS`, cost_coverage and location fields from `usage.js`; use existing IFCharts colors/legend/tooltip (stable identities, one axis). Keep current element IDs, request window/history, local-device electricity and cloud expense separate.

- [ ] RED: expect one grouped `#useKpis` with the existing four KPI IDs; text trend view mirrors the exact window categories plus local/cloud/unknown counts. Add a model row with a long ID and separate provider, rows with `cost_estimate:null`/`0`/partial, and unknown-location requests. Assert known model IDs get full-width/wrapping space and unknown is retained in coverage only.
- [ ] Implement grouped KPIs and independent window controls; render actual model first, then its location/provider under the name. Scroll only a semantic table region when the numeric columns need it (no clipping the identity). The textual trend uses the same arrays/buckets as the chart, not new aggregations or requests. Keep unit labels clear and never show the report error as empty product data.
- [ ] GREEN: usage tests and P1c-2 fixture pass, diff has no API/report change. Commit `feat(dashboard): 用量层次与请求趋势文本视图`.

## Task 3: Status priorities, configuration and install feedback

**Files:** `fragments/status.html`, `fragments/connect.html`, `fragments/settings.html`, `js/connect.js`, `js/packs.js`, `fragments/style.css`, `test_status_panel.py`, `test_config_routes.py`, `test_packs_install_feedback.py`, P1c-2 fixture.

**Interfaces:** Retain `#ovActiveCard/#ovTelemetry/#ovSituation/#ovAnomTop/#sysOpsCard`, `data-action` and the existing status freshness methods; keep `#connStatus`, key modal and pack state bindings.

- [ ] RED: in real assembled DOM active and telemetry precede requests/trend and recent anomalies; maintenance actions are behind a labelled disclosure with all current action buttons and confirmation entry intact. For connect, Base URL examples are wrapping and copyable (never API keys). For pack rows assert `已安装`/`安装中`/`失败` are readable and errors/retry sit in the same row without requiring page scroll.
- [ ] Implement status hierarchy with active and device first, then requests and anomalies, maintenance last as a compact disclosure. Keep accessible links and registrations. Use existing connection protocol Base URL conventions, copy text-only examples with a selection fallback; keep managed client previews and confirmation unchanged. Render pack details with enough space for verbose failure paths and keep auth/key protection unchanged; use page-scoped styles, do not redefine `.if-empty` globally.
- [ ] GREEN: status/config/pack tests and P1c-2 16 combination fixture; compare before/after screenshots locally. Version marker and STATUS as verified, commit.

## Task 4: Platform telemetry and nullable host load

**Files:** `inferfabric/proxy/handler.py` (`_system_info` only), `inferfabric/dashboard/js/store.js`, `js/overview.js`, `fragments/style.css`, `tests/unit/proxy/test_snapshot_etag.py`, `tests/unit/dashboard/test_status_panel.py`, `tests/interactive/dashboard_p2_telemetry.cjs`.

**Interfaces:** `system.cpu_percent` stays the existing nullable number (1-minute load/core × 100, not usage), `cpu.pct` stays the normalized store key. Preserve `device.snapshot` and `capabilities` shape; `deviceSampleAge()` is the age source. Render status `1 分钟负载（按核归一）`, `不可用` on missing; read only. Apple scale: memory_used_mb over memory_total_mb and budget marker relative to that same total. Pressure levels 1/2/3 normal/warning/severe, unknown `暂不可用`. Neither limit nor a forecast of free memory. NVIDIA rails only actual sampled/supported fields; allow true 0.

- [ ] RED: `/proc/loadavg` 2.0 on 4 cores → 50.0; absent Linux file with valid `os.getloadavg` → same normalized value; failures and non-finite/negative → `None`; known 0 → 0; >100% preserved. Store normalizes null separately; no fields invented by capability guesses. Fixtures: Apple 16/32 GB and 24 GB budget → 50% fill/75% marker, pressure known/unknown, missing live power; NVIDIA measured 0 W visible and missing clock not plotted, unknown-age vs fresh/stale.
- [ ] Implement `_system_info` using existing Linux path and standard-library `os.getloadavg` fallback, validate finite and nonnegative. Retain ETag semantics and schema; no new sample processes. Project to a CSS-based one-scale memory indicator and adjacent visible values; hide unsupported/missing rail tracks, preserve explanatory text when a supported device read lacks a number. Add host load next to device card without conflation.
- [ ] GREEN: subject tests, adapter tests, all prior gates and P2 fixture. Compare actual received field provenance (synthetic device envelope and platform collector unit tests, not production readings). Commit `feat(dashboard): 按平台能力展示遥测和主机负载`.

## Task 5: Integration gates and branch closeout

- [ ] Preflight local/remote base alignment, checked-out branch and vendored Python/browser tools. Finish stage commit notes and patch-history rows before final head validation. Add a short STATUS handover with P1c-1/P1c-2/P2 coverage and precise acceptance evidence; don't mark deployed.
- [ ] Run full unit + integration, passive import/assembly smoke, all browser gates with durable result/exit marker. Review one read-only whole branch, regrade by effect and fix verified important defects once with focused RED→GREEN then rerun impacted gates and full suite.
- [ ] Draft and isolate Linux same-SHA acceptance (known B1 exceptions enumerated; zero other failures). Audit receipt before forwarding a sanitized summary. Final merge only when current PR head and main match tested inputs. No production side effects. Remove only branches whose head is contained in main or whose unique commit has been deliberately preserved; do not rewrite unrelated checkouts.
