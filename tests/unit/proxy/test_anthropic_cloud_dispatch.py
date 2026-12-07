"""handler /v1/messages 云路由三分叉（release/7.12.48 F2c）。

契约（SPEC §4-F2）：
- access ∧ anthropic_base → forward_to_cloud(protocol="anthropic") 直连（现状）；
- access ∧ 仅 openai_base → anthropic_cloud_bridge 转换；
- 其余（access 关 / 双端点皆无）→ 显式 501 + hint，绝不静默转换或回退。
"""
import inferfabric.proxy.handler as handler_mod
from inferfabric.cloud_discovery import CloudModel, ProviderConfig
from inferfabric.forwarder import CloudResult


class FakeHandler:
    def __init__(self):
        self.json_writes = []

    def _send_json(self, payload, status, extra_headers=None):
        self.json_writes.append((payload, status))


def _provider(**kw):
    kw.setdefault("name", "prov")
    return ProviderConfig(**kw)


def _cm(access=True):
    return CloudModel(model_id="vendor/m1", provider="prov", anthropic_access=access)


def _patch(monkeypatch):
    calls = {"direct": 0, "bridge": 0}

    def fake_direct(handler, data, pcfg, cm, protocol="openai", original_model=None, **kw):
        calls["direct"] += 1
        calls["direct_protocol"] = protocol
        return CloudResult(status=200)

    def fake_bridge(handler, data, pcfg, cm, original_model=None):
        calls["bridge"] += 1
        calls["bridge_original_model"] = original_model
        return CloudResult(status=200)

    monkeypatch.setattr(handler_mod.forwarder, "forward_to_cloud", fake_direct)
    monkeypatch.setattr(
        "inferfabric.proxy.anthropic_cloud_bridge.forward_anthropic_via_cloud_openai",
        fake_bridge)
    return calls


def _run(handler, data, pcfg, cm, monkeypatch, original_model="m1"):
    return handler_mod.dispatch_cloud_anthropic(
        handler, data, pcfg, cm, original_model=original_model)


def test_direct_when_anthropic_base_present(monkeypatch):
    calls = _patch(monkeypatch)
    h = FakeHandler()
    result = _run(h, {}, _provider(anthropic_base="https://a/v1",
                                   openai_base="https://o/v1"), _cm(), monkeypatch)
    assert calls["direct"] == 1 and calls["bridge"] == 0
    assert calls["direct_protocol"] == "anthropic"
    assert result.status == 200 and not h.json_writes


def test_bridge_when_openai_only(monkeypatch):
    calls = _patch(monkeypatch)
    h = FakeHandler()
    result = _run(h, {}, _provider(openai_base="https://o/v1"), _cm(), monkeypatch)
    assert calls["bridge"] == 1 and calls["direct"] == 0
    assert calls["bridge_original_model"] == "m1"
    assert result.status == 200 and not h.json_writes


def test_access_off_501_even_with_both_bases(monkeypatch):
    calls = _patch(monkeypatch)
    h = FakeHandler()
    result = _run(h, {}, _provider(anthropic_base="https://a/v1",
                                   openai_base="https://o/v1"),
                  _cm(access=False), monkeypatch)
    assert calls["direct"] == 0 and calls["bridge"] == 0     # 绝不静默转换/回退
    payload, status = h.json_writes[0]
    assert status == 501
    assert "接入" in payload["hint"]
    assert result.status == 501


def test_no_endpoint_501(monkeypatch):
    calls = _patch(monkeypatch)
    h = FakeHandler()
    result = _run(h, {}, _provider(), _cm(), monkeypatch)
    assert calls["direct"] == 0 and calls["bridge"] == 0
    payload, status = h.json_writes[0]
    assert status == 501
    assert result.status == 501
