"""ModelManager.list_models 顶层 served_name 暴露（7.12.34 生产反馈修复）。

能力包托管模型的内部名是 pack-<short>-<version>（卸载定位用），有效
路由名在 llama_cpp.served_name（= manifest.model_id）。dashboard 需要
顶层 served_name 才能把「有效模型名称」作为主名展示——此前只能拿到
内部名，模型页/状态页主名显示 pack- 前缀。
"""
from pathlib import Path

from inferfabric.manager import ModelManager


def _mgr_with_llama_cpp(tmp_path: Path, name: str, served: str) -> ModelManager:
    models_d = tmp_path / "ws" / "models.d"
    models_d.mkdir(parents=True, exist_ok=True)
    (models_d / f"{name}.yaml").write_text(
        f"name: {name}\ntype: llama_cpp\n"
        f"llama_cpp:\n  model_path: /tmp/m.gguf\n  served_name: {served}\n  port: 8321\n",
        encoding="utf-8")
    return ModelManager(models_dir=str(models_d))


def test_list_models_exposes_top_level_served_name(tmp_path):
    mgr = _mgr_with_llama_cpp(tmp_path, "pack-llm-bge-m3-1-0-0", "bge-m3")
    entry = mgr.list_models()[0]
    assert entry["name"] == "pack-llm-bge-m3-1-0-0"
    assert entry["served_name"] == "bge-m3", (
        "pack 托管模型的快照条目须带顶层 served_name，前端才能显示有效名称")


def test_list_models_served_name_falls_back_to_name(tmp_path):
    mgr = _mgr_with_llama_cpp(tmp_path, "qwen-local", "")
    entry = mgr.list_models()[0]
    assert entry["served_name"] == "qwen-local", "空 served_name 回退内部名"
