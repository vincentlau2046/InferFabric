"""配置路由收拢（E2）：网关控制卡/关于卡迁入设置页 + 模型页去重 + 行为契约。

背景（dashboard-ux-v3 E2，2026-11-29 裁决）：
- 模型页的「网关控制」卡（LRU 缓存开关 / 自动切换开关 / 速率限制只读徽章）
  是网关级配置，不是模型操作 —— 迁到设置页（#/config/sys），模型页旧位撤除。
- 新增「关于」卡：版本（snapshot.system.version）+ 快照 rev（sync_meta.rev）
  + OpenAPI 规范链接（/api/openapi.json）。
- 行为不变：数据源仍是 snapshot local_models（cache_stats / auto_switch /
  rate_limit），开关仍 POST /admin/cache/toggle 与 /admin/auto-switch/toggle。

fragment 级断言锁 DOM 位置；Node harness（复用 test_settings_panel 的
run_panel fixture）锁 settings.js 行为。
"""

from pathlib import Path

import pytest

from unit.dashboard.test_settings_panel import _routes, run_panel  # noqa: F401

ROOT = Path(__file__).resolve().parents[3]
FRAGMENTS = ROOT / "inferfabric" / "dashboard" / "fragments"

_LM_FULL = {
    "cache_enabled": True,
    "cache_stats": {"hits": 7, "size": 3, "max": 500},
    "auto_switch": {"enabled": True, "source": "file"},
    "rate_limit": {"mode": "reject", "server_rpm": 60,
                   "model_rpm_default": 10, "max_concurrent": 8,
                   "global_max_concurrent": 16},
}


class TestGwCardFragment:
    """fragment 位置契约：设置页持有网关控制卡 + 关于卡；模型页无重复操作位。"""

    def test_settings_fragment_hosts_gateway_card(self):
        html = (FRAGMENTS / "settings.html").read_text(encoding="utf-8")
        for el_id in ("gwCard", "cacheToggle", "cacheHits",
                      "autoSwitchToggle", "autoSwitchMeta",
                      "rlMeta", "rlBadge", "rlBadgeText"):
            assert 'id="%s"' % el_id in html, \
                "settings.html missing gateway card id: %s" % el_id
        # 两个真开关的 data-action 契约随卡片迁移
        assert 'data-action="cache-toggle"' in html
        assert 'data-action="auto-switch-toggle"' in html
        # 速率限制保持只读指示器：无开关按钮
        assert 'data-action="rate-limit' not in html

    def test_models_fragment_no_gateway_duplicates(self):
        html = (FRAGMENTS / "models.html").read_text(encoding="utf-8")
        for el_id in ("gwCard", "cacheToggle", "autoSwitchToggle",
                      "rlMeta", "rlBadge", "cacheHits", "autoSwitchMeta"):
            assert 'id="%s"' % el_id not in html, (
                "models.html still duplicates gateway control id %s "
                "(moved to settings in E2 — one operation site only)" % el_id
            )
        assert 'data-action="cache-toggle"' not in html
        assert 'data-action="auto-switch-toggle"' not in html
        # 模型页保留部署入口卡
        assert 'id="infDeployCard"' in html

    def test_settings_fragment_about_card(self):
        html = (FRAGMENTS / "settings.html").read_text(encoding="utf-8")
        assert 'id="gwAbout"' in html, "settings.html missing about card"
        for el_id in ("aboutVersion", "aboutRev", "aboutOpenapi"):
            assert 'id="%s"' % el_id in html, \
                "settings.html about card missing id: %s" % el_id
        # OpenAPI 链接指向既有规范端点
        assert 'href="/api/openapi.json"' in html


class TestSettingsGatewayBehavior:
    """settings.js 行为契约：渲染数据源 + 开关动作 + 关于卡。"""

    def test_gateway_card_renders_cache_and_autoswitch(self, run_panel):
        out = run_panel(_routes({"active": False, "policy": None,
                                 "enforced": False, "key_count": 0,
                                 "keys": [], "password_set": False}),
                        snapshot={"local_models": _LM_FULL})
        assert "命中 7" in out["dyn"]["cacheHits"]["textContent"]
        assert "在用 3/500" in out["dyn"]["cacheHits"]["textContent"]
        assert out["dyn"]["cacheToggle"]["textContent"] == "关闭"
        assert out["dyn"]["cacheToggle"]["attrs"].get("aria-pressed") == "true"
        assert "开 · 来源 iff.yaml" in out["dyn"]["autoSwitchMeta"]["textContent"]
        assert out["dyn"]["autoSwitchToggle"]["textContent"] == "关闭"

    def test_gateway_cache_off_fallback_label(self, run_panel):
        lm = {"cache_enabled": False}
        out = run_panel(_routes({"active": False, "policy": None,
                                 "enforced": False, "key_count": 0,
                                 "keys": [], "password_set": False}),
                        snapshot={"local_models": lm})
        assert "关 · 上限 500 条" in out["dyn"]["cacheHits"]["textContent"]
        assert out["dyn"]["cacheToggle"]["textContent"] == "开启"
        assert out["dyn"]["cacheToggle"]["attrs"].get("aria-pressed") == "false"

    def test_gateway_rate_limit_badge_reject_mode(self, run_panel):
        out = run_panel(_routes({"active": False, "policy": None,
                                 "enforced": False, "key_count": 0,
                                 "keys": [], "password_set": False}),
                        snapshot={"local_models": _LM_FULL})
        assert out["dyn"]["rlBadgeText"]["textContent"] == "生效中"
        assert out["dyn"]["rlBadge"]["className"] == "badge ok"
        assert "并发排队 8 路" in out["dyn"]["rlMeta"]["textContent"]
        assert "每分钟限流 ≤ 60 次" in out["dyn"]["rlMeta"]["textContent"]

    def test_gateway_rate_limit_badge_observe_mode(self, run_panel):
        lm = dict(_LM_FULL)
        lm["rate_limit"] = dict(_LM_FULL["rate_limit"], mode="observe")
        out = run_panel(_routes({"active": False, "policy": None,
                                 "enforced": False, "key_count": 0,
                                 "keys": [], "password_set": False}),
                        snapshot={"local_models": lm})
        assert out["dyn"]["rlBadgeText"]["textContent"] == "观察中"
        assert out["dyn"]["rlBadge"]["className"] == "badge warn"

    def test_gateway_rate_limit_missing_fallback(self, run_panel):
        lm = {k: v for k, v in _LM_FULL.items() if k != "rate_limit"}
        out = run_panel(_routes({"active": False, "policy": None,
                                 "enforced": False, "key_count": 0,
                                 "keys": [], "password_set": False}),
                        snapshot={"local_models": lm})
        assert out["dyn"]["rlMeta"]["textContent"] == "配置见 iff.yaml"
        assert out["dyn"]["rlBadgeText"]["textContent"] == "—"

    def test_toggle_cache_posts_endpoint(self, run_panel):
        out = run_panel(
            _routes({"active": False, "policy": None, "enforced": False,
                     "key_count": 0, "keys": [], "password_set": False},
                    **{"POST /admin/cache/toggle":
                       {"status": 200, "body": {"cache_enabled": True}}}),
            actions=[{"fn": "toggleCache"}],
            snapshot={"local_models": _LM_FULL},
        )
        posts = [c for c in out["calls"] if c["url"] == "/admin/cache/toggle"]
        assert len(posts) == 1 and posts[0]["method"] == "POST"
        assert posts[0]["headers"].get("Content-Type") == "application/json"
        assert any(t["k"] == "ok" and "缓存已开启" in t["m"] for t in out["toasts"])
        # 成功后强制刷新 snapshot（开关状态回读）
        assert any(c["url"] == "__forceRefresh" for c in out["calls"])

    def test_toggle_auto_switch_posts_with_hint(self, run_panel):
        out = run_panel(
            _routes({"active": False, "policy": None, "enforced": False,
                     "key_count": 0, "keys": [], "password_set": False},
                    **{"POST /admin/auto-switch/toggle":
                       {"status": 200,
                        "body": {"auto_switch": False,
                                 "hint": "重启后回到 env 值"}}}),
            actions=[{"fn": "toggleAutoSwitch"}],
            snapshot={"local_models": _LM_FULL},
        )
        posts = [c for c in out["calls"]
                 if c["url"] == "/admin/auto-switch/toggle"]
        assert len(posts) == 1 and posts[0]["method"] == "POST"
        hints = [t for t in out["toasts"] if "自动切换已关闭" in t["m"]]
        assert hints and "重启后回到 env 值" in hints[0]["m"]

    def test_about_card_renders_version_rev(self, run_panel):
        # 种子必须是真实 store 形状：fetchSnapshot 把 /api/snapshot 归一化为
        # 顶层 version 键（#navVer 同源），snap.system 拆解进 gpu/mem/cpu 后
        # 不入库 —— E 期浏览器门禁抓过 'system' 键假绿（mock 与真实 store 脱节）。
        out = run_panel(_routes({"active": False, "policy": None,
                                 "enforced": False, "key_count": 0,
                                 "keys": [], "password_set": False}),
                        snapshot={"version": "7.12.21",
                                  "sync_meta": {"rev": "abc12345",
                                                "ts": 1764000000}})
        assert out["dyn"]["aboutVersion"]["textContent"] == "v7.12.21"
        assert out["dyn"]["aboutRev"]["textContent"] == "abc12345"
        # aboutOpenapi 的 href 是 fragment 静态属性（settings.html 钉住，见
        # test_settings_fragment_about_card）— harness dyn 只登记 $() 触碰过的 id。

    def test_about_card_missing_fields_show_placeholder(self, run_panel):
        out = run_panel(_routes({"active": False, "policy": None,
                                 "enforced": False, "key_count": 0,
                                 "keys": [], "password_set": False}),
                        snapshot={})
        assert out["dyn"]["aboutVersion"]["textContent"] == "—"
        assert out["dyn"]["aboutRev"]["textContent"] == "—"


@pytest.mark.parametrize("fragment,needle", [
    ("settings.html", "网关控制"),
    ("settings.html", "关于"),
])
def test_settings_fragment_titles(fragment, needle):
    """卡片标题随迁移落到设置页（防半迁移：HTML 有了、标题文案没跟上）。"""
    html = (FRAGMENTS / fragment).read_text(encoding="utf-8")
    assert needle in html
