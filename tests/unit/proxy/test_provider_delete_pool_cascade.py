"""#123 删除云 provider 的模型池级联清理 + reload 池快照重编译。

删除 provider（DELETE /admin/cloud/providers）只做 retire→drop→save，
不清理 model_pools.yaml 中引用该 provider 的 cloud 候选，也不重编译
运行时池快照 → 幽灵候选参与路由（401/429 → 503 All targets failed），
编辑器以 raw 为基底反复把悬空候选写回。

修复（对齐模型卸载路径 handler.py 的既有 purge 契约）：
1. DELETE 成功落盘后 purge_candidates(kind==cloud and provider==name)，
   响应带 pool_candidates_purged / pool_revision；失败带 pool_purge_error
   不静默（删除本身不回滚 —— provider 已删，池清理可后补）。
2. _handle_cloud_reload 成功后 pool_registry.reload_from_disk()，provider
   变更立即反映到路由快照（与 /reload-config 全量路径对齐）。
"""

import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import yaml

_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(_ROOT))
_deps = _ROOT / "_deps"
if _deps.is_dir():
    sys.path.insert(0, str(_deps))

import inferfabric.model_pool.registry as pool_registry_mod
from inferfabric.cloud_discovery import CloudDiscovery, SecretsManager
from inferfabric.proxy.handler import ProxyHandler


def _mk_pm(tmp_path):
    cd = CloudDiscovery(config_path=None)
    cd._config_path = tmp_path / "cloud_provider.yaml"
    cd._secrets_mgr = SecretsManager(path=tmp_path / "secrets.env")
    cd._inject_secrets_env = lambda: None

    from inferfabric.cloud_discovery import ProviderConfig
    cd._providers["prov-a"] = ProviderConfig(
        name="prov-a", api_key="sk-x", openai_base="https://api.a.com/v1",
        enabled=True, discovery_enabled=True, key_env_var="IFF_A_KEY")
    cd._candidates["prov-a"] = []
    cd._rebuild_provider_registry("prov-a", cd.providers["prov-a"])

    pool_yaml = tmp_path / "model_pools.yaml"
    pool_yaml.write_text(yaml.safe_dump({
        "schema_version": 1,
        "pools": {
            "max": {"enabled": True, "strategy": "priority_failover",
                    "candidates": [
                        {"id": "c-a", "kind": "cloud", "provider": "prov-a",
                         "model_id": "glm-5", "priority": 1},
                        {"id": "c-b", "kind": "cloud", "provider": "prov-b",
                         "model_id": "k3", "priority": 2},
                    ]},
            "flash": {"enabled": True, "strategy": "first_only",
                      "candidates": [
                          {"id": "c-c", "kind": "cloud", "provider": "prov-a",
                           "model_id": "deepseek", "priority": 1},
                      ]},
        }}), encoding="utf-8")
    reg = pool_registry_mod.PoolRegistry(
        config_path=pool_yaml, evidence_path=tmp_path / "evidence.json",
        known_local=set(),
        known_providers={"prov-a", "prov-b"},
        provider_base=lambda p: "https://base/v1")
    reg.reload_from_disk()
    return SimpleNamespace(cloud=cd, pool_registry=reg,
                           refresh_metrics_prices=lambda: True), cd, pool_yaml


def _mk_handler(command, body=None):
    h = ProxyHandler.__new__(ProxyHandler)
    h.command = command
    h._sent = []
    h._send_json = lambda data, status=200, extra_headers=None: h._sent.append((data, status))
    h._read_body = lambda: body if body is not None else {}
    return h


class TestDeleteProviderPurgesPoolCandidates:
    def test_delete_purges_cloud_candidates_of_provider(self, tmp_path):
        pm, cd, pool_yaml = _mk_pm(tmp_path)
        h = _mk_handler("DELETE", {"name": "prov-a"})
        h._handle_cloud_providers(pm)
        data, status = h._sent[-1]
        assert status == 200 and data["status"] == "deleted", data
        # 级联清理：prov-a 的 2 个 cloud 候选撤出 raw 配置；prov-b 的保留
        assert data.get("pool_candidates_purged") == 2, data
        assert data.get("pool_revision") is not None, "须返回新池 revision"
        raw = yaml.safe_load(pool_yaml.read_text())
        cands_max = raw["pools"]["max"]["candidates"]
        assert [c["id"] for c in cands_max] == ["c-b"], "max 池残留 prov-a 幽灵候选"
        assert raw["pools"]["flash"]["candidates"] == [], "flash 池残留 prov-a 幽灵候选"

    def test_delete_purge_failure_reports_error_not_silent(self, tmp_path):
        pm, cd, pool_yaml = _mk_pm(tmp_path)
        calls = []
        pm.pool_registry.purge_candidates = lambda pred: calls.append(1) or (_ for _ in ()).throw(
            RuntimeError("disk full"))
        h = _mk_handler("DELETE", {"name": "prov-a"})
        h._handle_cloud_providers(pm)
        data, status = h._sent[-1]
        assert status == 200 and data["status"] == "deleted", "provider 删除本身不回滚"
        assert calls, "删除仍须尝试级联清理"
        assert data.get("pool_purge_error"), "清理失败须如实上报（不静默）"

    def test_delete_unknown_provider_404_no_purge(self, tmp_path):
        pm, cd, pool_yaml = _mk_pm(tmp_path)
        purge_calls = []
        orig = pm.pool_registry.purge_candidates
        pm.pool_registry.purge_candidates = lambda pred: purge_calls.append(1) or orig(pred)
        h = _mk_handler("DELETE", {"name": "ghost"})
        h._handle_cloud_providers(pm)
        data, status = h._sent[-1]
        assert status == 404
        assert not purge_calls, "provider 不存在不得触发池清理"


class TestCloudReloadRecompilesPools:
    def test_cloud_reload_triggers_pool_reload_from_disk(self, tmp_path, monkeypatch):
        pm, cd, pool_yaml = _mk_pm(tmp_path)
        monkeypatch.setattr(cd, "_discover_provider", lambda cfg: [])
        monkeypatch.setattr(cd, "start_polling", lambda: None)
        monkeypatch.setattr("inferfabric.proxy_manager.IFF_DATA_DIR", tmp_path)
        (tmp_path / "cloud_provider.yaml").write_text(yaml.safe_dump({
            "providers": {}}), encoding="utf-8")

        reloads = []
        orig = pm.pool_registry.reload_from_disk
        pm.pool_registry.reload_from_disk = lambda: reloads.append(1) or orig()
        h = _mk_handler("POST")
        h._handle_cloud_reload(pm)
        data, status = h._sent[-1]
        assert status == 200, data
        assert reloads, "cloud reload 后须重编译池快照（#123：陈旧快照路由到已删 provider）"
