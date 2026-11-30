"""DeviceTelemetry T5 — Dashboard source-level contract (null semantics).

The dashboard is served as native JS (no SPA build), so these are static
source contract tests in the project's existing style: the device paths in
store/overview/monitor must preserve JSON null, key off memory_kind, and
carry no hard-coded device limits (5090D TDP 575/600W, 3110MHz, 32GB, 32607).
"""

from pathlib import Path

JS_DIR = Path(__file__).resolve().parents[2] / "inferfabric" / "dashboard" / "js"


def _src(name: str) -> str:
    return (JS_DIR / name).read_text(encoding="utf-8")


# ── store.js: null passthrough + device state ────────────────────

def test_store_has_no_sentinel_fallbacks():
    src = _src("store.js")
    assert "32607" not in src                       # fake 32GB VRAM sentinel
    assert "gpu_used_mb || 0" not in src            # null must survive
    assert "gpu_total_mb ||" not in src
    assert "gpu_util_pct || 0" not in src
    assert "gpu_power_w ||" not in src


def test_store_exposes_device_state_and_memory_kind():
    src = _src("store.js")
    assert "memory_kind" in src
    assert "snap.device" in src or "device" in src  # device envelope retained
    assert "capabilities" in src                    # capability state exposed
    # pct derivation must not fabricate a percentage from null readings
    assert "gpuUsed != null && gpuTotal" in src


# ── overview.js: unified labels, no 5090D limits ─────────────────

def test_overview_handles_unified_and_null():
    src = _src("overview.js")
    assert "unified" in src                         # memory_kind-aware label
    assert "memory_kind" in src
    # utilization/power render '—' when null, never 0（变量名随重构演进，
    # 行为由 tests/unit/dashboard/test_status_panel.py 的 null/真 0 用例钉住）
    assert "utilPct == null" in src
    assert "utilPower == null" in src


def test_overview_has_no_hardcoded_device_limits():
    src = _src("overview.js")
    assert "575" not in src                         # 5090D TDP
    assert "3110" not in src                        # 5090D max clock
    assert "5090" not in src


# ── monitor.js: power card retired (F3/M6) ───────────────────────

def test_monitor_power_card_retired():
    """F3（M6）更新：功耗卡渲染随宿主 DOM 退役（D2），monitor.js 不再持有
    任何功耗图/固定轴/采样引用；设备功耗的消费方整体移交 usage.js（null
    语义契约由 usage.js 的取数渲染路径继续履行，见其自身测试）。"""
    src = _src("monitor.js")
    assert "max: 600" not in src                    # fixed TDP-capped axis
    assert "5090" not in src
    assert "_niceCeil" not in src                   # data-driven axis helper gone with the card
    assert "avg_w" not in src                       # power summary path gone with the card
    assert "device_power" not in src                # no direct device-power consumption left
