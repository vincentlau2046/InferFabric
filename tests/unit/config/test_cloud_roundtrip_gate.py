"""unit/config/test_cloud_roundtrip_gate.py — release/7.12.48 修复轮：配置完整性 release-gate。

终审（fresh-context cross-review）两道 release 门之一：真实
load → toggle → save → new instance → 链路断言（非 _serialize_providers
孤立单测）。钉死终审 Critical-1/2 + Important-1/6：

- C1: 短名 YAML（model_id 指向上游全名 + 显示属性）经 save 往返不丢映射/属性
- I6b: 未解析 ${VAR} key 引用 save 往返保留（env 后补重启即生效）
- I6c: discovery 关闭 save 往返保持关闭（旧平键兼容读 + 新嵌套键写）
- I1: disable→enable 竞争不污染共享发现候选（available 回得来）
- C2: reload 重放 spec（config anthropic:false → live access false）
- C2: add/enable 接受 anthropic 开关，先应用后发布
"""
import json
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from threading import Thread

import pytest
import yaml

from inferfabric.cloud_discovery import CloudDiscovery


class _MockModelsHandler(BaseHTTPRequestHandler):
    MODELS_RESPONSE = {"data": [{"id": "glm-5", "object": "model"},
                                {"id": "vendor/m1", "object": "model"}]}

    def do_GET(self):
        if self.path == "/models":
            body = json.dumps(self.MODELS_RESPONSE).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


@pytest.fixture(scope="module")
def mock_port():
    server = HTTPServer(("127.0.0.1", 0), _MockModelsHandler)
    port = server.server_address[1]
    Thread(target=server.serve_forever, daemon=True).start()
    yield port
    server.shutdown()


def _write_yaml(path: Path, data: dict):
    with open(path, "w") as f:
        yaml.dump(data, f)


# ── C1: 短名 spec（model_id + 显示属性）save 往返无损 ─────────────────

class TestSpecRoundtrip:
    def test_mapping_and_display_survive_save(self, tmp_path):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": "https://up.example/v1",
            "discovery": {"enabled": False},
            "models": {"m1": {"model_id": "vendor/m1", "name": "显示名",
                              "contextWindow": 128000, "reasoning": True}},
        }}})
        cd = CloudDiscovery(p)
        m = cd.cloud_models.get("m1")
        assert m is not None and m.model_id == "vendor/m1"   # 加载即映射
        cd.save_config()
        cd2 = CloudDiscovery(p)
        m2 = cd2.cloud_models.get("m1")
        assert m2 is not None, "save 往返后短名注册丢失"
        assert m2.model_id == "vendor/m1", \
            "save 把 model_id 改写成注册表短名 → 上游映射被毁（终审 C1）"
        assert m2.name == "显示名"
        assert m2.contextWindow == 128000
        assert m2.reasoning is True

    def test_dispatch_reaches_upstream_id_after_roundtrip(self, tmp_path):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": "https://up.example/v1",
            "discovery": {"enabled": False},
            "models": {"m1": {"model_id": "vendor/m1"}},
        }}})
        cd = CloudDiscovery(p)
        cd.save_config()
        cd2 = CloudDiscovery(p)
        for name in ("m1", "test-provider/m1"):
            routed = cd2.resolve_route(name, set())
            assert routed == "cloud:test-provider", name
            cm = cd2.resolve_cloud_model("test-provider", name)
            assert cm is not None, name
            assert cm.model_id == "vendor/m1"   # 转换桥 body["model"] 用的就是它


# ── I6b: 未解析 ${VAR} 引用往返保留 ───────────────────────────────────

class TestKeyRefRoundtrip:
    def test_unresolved_ref_survives_save(self, tmp_path, monkeypatch):
        monkeypatch.delenv("IFF_RT_GATE_MISSING", raising=False)
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "${IFF_RT_GATE_MISSING}",
            "openai_base": "https://up.example/v1",
            "discovery": {"enabled": False},
            "models": {"m1": {"model_id": "vendor/m1"}},
        }}})
        cd = CloudDiscovery(p)
        assert cd.providers["test-provider"].api_key == ""   # 运行期空 key（401 语义）
        cd.save_config()
        raw = p.read_text()
        assert "${IFF_RT_GATE_MISSING}" in raw, \
            "save 丢失未解析 ${VAR} 引用（终审 I6b）"
        cd2 = CloudDiscovery(p)
        assert cd2.providers["test-provider"].api_key == ""


# ── I6c: discovery 关闭往返（旧平键兼容 + 新嵌套键写） ─────────────────

class TestDiscoveryFlagRoundtrip:
    def test_legacy_flat_key_still_honored(self, tmp_path):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": "https://up.example/v1",
            "discovery_enabled": False,
            "models": {"m1": {"model_id": "vendor/m1"}},
        }}})
        cd = CloudDiscovery(p)
        assert cd.providers["test-provider"].discovery_enabled is False, \
            "旧平键 discovery_enabled: false 被加载端忽略（终审 I6c）"

    def test_nested_key_roundtrip(self, tmp_path):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": "https://up.example/v1",
            "discovery": {"enabled": False},
            "models": {"m1": {"model_id": "vendor/m1"}},
        }}})
        cd = CloudDiscovery(p)
        assert cd.providers["test-provider"].discovery_enabled is False
        cd.save_config()
        cd2 = CloudDiscovery(p)
        assert cd2.providers["test-provider"].discovery_enabled is False


# ── I1: 候选对象不被 spec 合并原地污染 ────────────────────────────────

class TestCandidateNotPoisoned:
    def test_reenable_restores_access_and_available(self, tmp_path, mock_port):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": f"http://127.0.0.1:{mock_port}",
            "enabled_models": [],
        }}})
        cd = CloudDiscovery(p)
        cd.discover_all()
        cd.enable_model("test-provider", "glm-5")
        m = cd.cloud_models["glm-5"]
        assert (m.anthropic_access, m.anthropic_available) == (True, True)
        cd.update_model_spec("test-provider", "glm-5", {"anthropic": False})
        m = cd.cloud_models["glm-5"]
        assert (m.anthropic_access, m.anthropic_available) == (False, False)
        cd.update_model_spec("test-provider", "glm-5", {"anthropic": True})
        m = cd.cloud_models["glm-5"]
        assert (m.anthropic_access, m.anthropic_available) == (True, True), \
            "re-enable 后 available 回不来 — 共享候选被 _merge_model_spec 原地污染（终审 I1）"


# ── C2: 显式接入拒绝的强制执行力 ─────────────────────────────────────

class TestAccessEnforcement:
    def test_reload_reapplies_spec(self, tmp_path):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": "https://up.example/v1",
            "discovery": {"enabled": False},
            "models": {"m1": {"model_id": "vendor/m1"}},
        }}})
        cd = CloudDiscovery(p)
        assert cd.cloud_models["m1"].anthropic_access is True
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": "https://up.example/v1",
            "discovery": {"enabled": False},
            "models": {"m1": {"model_id": "vendor/m1", "anthropic": False}},
        }}})
        cd.reload()
        m = cd.cloud_models.get("m1")
        assert m is not None
        assert m.anthropic_access is False, \
            "reload 保留旧对象不重放 spec — config false / live true（终审 C2）"
        assert m.anthropic_available is False

    def test_add_manual_model_honors_anthropic_false(self, tmp_path):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": "https://up.example/v1",
            "discovery": {"enabled": False},
        }}})
        cd = CloudDiscovery(p)
        cd.add_manual_model("test-provider", "new-m", caps={"anthropic": False})
        m = cd.cloud_models["new-m"]
        assert m.anthropic_access is False, \
            "add 把 anthropic 丢进能力过滤集 — 拒绝被吞（终审 C2）"
        assert m.anthropic_available is False
        assert cd.providers["test-provider"].model_specs["new-m"] == {"anthropic": False}

    def test_enable_model_applies_caps_before_publish(self, tmp_path, mock_port):
        p = tmp_path / "cloud_provider.yaml"
        _write_yaml(p, {"providers": {"test-provider": {
            "api_key": "sk-test",
            "openai_base": f"http://127.0.0.1:{mock_port}",
            "enabled_models": [],
        }}})
        cd = CloudDiscovery(p)
        cd.discover_all()
        cd.enable_model("test-provider", "glm-5", caps={"anthropic": False})
        m = cd.cloud_models["glm-5"]
        assert m.anthropic_access is False
        assert m.anthropic_available is False
