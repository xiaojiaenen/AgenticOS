"""离线部署资源回归：嵌入模型缓存解析 + 打包内容完整性。

真实事故：部署编排一直只设 `HF_HOME=/app/data/hf-cache`，但 **fastembed
完全不读 HF_HOME** —— 它只认 `FASTEMBED_CACHE_PATH`，默认落在
`tempfile.gettempdir()/fastembed_cache`（容器里即 `/tmp`）。结果离线环境
把模型放进数据卷也加载不到，容器一重启 `/tmp` 清空，下次启动静默尝试联网
下载，内网直接失败。这里锁死解析顺序，防止再次退化成「看起来配了、实际没生效」。
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_model_dir(root: Path) -> Path:
    """造一个「看起来像」已下载模型的缓存目录（只要非空即可被判定为可用）。"""
    target = root / "fastembed"
    (target / "models--Qdrant--bge-small-zh-v1.5").mkdir(parents=True)
    (target / "models--Qdrant--bge-small-zh-v1.5" / "marker.txt").write_text("x")
    return target


class TestFastembedCacheResolution:
    def test_explicit_env_wins(self, tmp_path, monkeypatch):
        """FASTEMBED_CACHE_PATH 显式设置时优先级最高（不改写用户意图）。"""
        explicit = tmp_path / "explicit"
        explicit.mkdir()
        monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(explicit))
        monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))

        from app.services.knowledge.local_embedder import _fastembed_cache_dir

        assert _fastembed_cache_dir() == explicit

    def test_hf_home_fallback_uses_fastembed_subdir(self, tmp_path, monkeypatch):
        """没设 FASTEMBED_CACHE_PATH 时，HF_HOME 下的 fastembed/ 子目录生效。

        这让既有的 `HF_HOME=/app/data/hf-cache` 编排不至于完全白配。
        """
        monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
        hf_home = tmp_path / "hf"
        expected = _make_model_dir(hf_home)
        monkeypatch.setenv("HF_HOME", str(hf_home))

        from app.services.knowledge.local_embedder import _fastembed_cache_dir

        assert _fastembed_cache_dir() == expected

    def test_repo_data_dir_is_final_fallback(self, tmp_path, monkeypatch):
        """两个环境变量都没设时，回落到 <data>/hf-cache/fastembed。"""
        monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
        monkeypatch.delenv("HF_HOME", raising=False)

        import app.core.data_path as dp
        from app.services.knowledge.local_embedder import _fastembed_cache_dir

        data_dir = tmp_path / "data"
        expected = _make_model_dir(data_dir / "hf-cache")
        monkeypatch.setattr(dp, "DATA_DIR", data_dir)

        assert _fastembed_cache_dir() == expected

    def test_empty_candidate_is_skipped(self, tmp_path, monkeypatch):
        """空目录不算命中 —— 否则会传一个空 cache_dir 给 fastembed，
        让它以为「模型已在本地」而跳过下载，最终报文件缺失。"""
        monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
        empty_hf = tmp_path / "hf"
        (empty_hf / "fastembed").mkdir(parents=True)
        monkeypatch.setenv("HF_HOME", str(empty_hf))

        import app.core.data_path as dp
        from app.services.knowledge.local_embedder import _fastembed_cache_dir

        monkeypatch.setattr(dp, "DATA_DIR", tmp_path / "nodata")

        assert _fastembed_cache_dir() is None

    def test_returns_none_when_nothing_exists(self, tmp_path, monkeypatch):
        """全都没有 → None，交回 fastembed 默认行为（开发机首次联网下载）。"""
        monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
        monkeypatch.delenv("HF_HOME", raising=False)

        import app.core.data_path as dp
        from app.services.knowledge.local_embedder import _fastembed_cache_dir

        monkeypatch.setattr(dp, "DATA_DIR", tmp_path / "nodata")

        assert _fastembed_cache_dir() is None


class TestDeployConfigWiring:
    """编排文件必须显式设置 FASTEMBED_CACHE_PATH —— 只设 HF_HOME 是无效配置。"""

    @pytest.mark.parametrize(
        "compose",
        ["docker-compose.yml", "docker-compose.runtime.yml", "docker-compose.offline.yml"],
    )
    def test_compose_sets_fastembed_cache_path(self, compose: str):
        path = REPO_ROOT / "deploy" / compose
        text = path.read_text(encoding="utf-8")
        assert "FASTEMBED_CACHE_PATH" in text, (
            f"{compose} 未设置 FASTEMBED_CACHE_PATH；"
            "fastembed 不读 HF_HOME，离线环境会加载不到模型"
        )

    def test_compose_cache_path_is_under_data_volume(self):
        """缓存目录必须落在持久卷（/app/data）下，否则容器重启即丢。"""
        for compose in (
            "docker-compose.yml",
            "docker-compose.runtime.yml",
            "docker-compose.offline.yml",
        ):
            text = (REPO_ROOT / "deploy" / compose).read_text(encoding="utf-8")
            for line in text.splitlines():
                if "FASTEMBED_CACHE_PATH:" in line:
                    value = line.split(":", 1)[1].strip()
                    assert value.startswith("/app/data/"), (
                        f"{compose}: FASTEMBED_CACHE_PATH={value} 不在持久卷 /app/data 下"
                    )


class TestOfflineBundleRecipe:
    """离线包必须自带模型 / 浏览器 / office 运行时，否则内网跑不起来。"""

    def test_installer_script_exists_and_guards_python_version(self):
        script = REPO_ROOT / "deploy" / "install-offline-runtime.sh"
        assert script.is_file(), "缺少离线运行时安装脚本"
        text = script.read_text(encoding="utf-8")
        assert "--no-index" in text, "安装脚本必须用 --no-index 保证全程不联网"
        assert 'PY_VER" != "3.13"' in text, "必须硬性校验 Python 3.13（轮子是 cp313 标签）"

    def test_offline_doc_mentions_fastembed_cache(self):
        doc = (REPO_ROOT / "deploy" / "OFFLINE-DEPLOY.md").read_text(encoding="utf-8")
        assert "FASTEMBED_CACHE_PATH" in doc
        assert "runtime/wheels" in doc
        assert "runtime/playwright" in doc
