"""本地句向量编码（BGE 中文小模型，ONNX int8）：给截图对齐提供语义相似度。

这个模块只服务"笔记行 → 字幕段"的定位，不参与笔记生成，因此**不产生任何模型调用
费用**：模型在本机跑，输入输出都是本地张量。

两档模型：

- ``light``：bge-small-zh-v1.5（24M，int8 约 24MB），随安装包内置，默认档；
- ``quality``：bge-base-zh-v1.5（102M，int8 约 98MB），按需下载到
  ``workspace/_model_cache/embedding/``，下载完成后自动生效。

模型缺失、onnxruntime 或 tokenizers 不可用、用户用环境变量关掉时，``get_scorer()``
返回 None，调用方回退到原来的字面相似度，功能不降级只是命中率低一点。
"""

from __future__ import annotations

import os
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import numpy as np

# 关掉语义打分的开关：排查问题或极端弱机器上可以回到纯字面算法
DISABLE_ENV = "VIDEOTONOTES_DISABLE_EMBED"
# 显式指定 light 模型目录（打包版可指向 _internal/models/...）
MODEL_DIR_ENV = "VIDEOTONOTES_EMBED_DIR"
# 允许句向量走 CUDA（打包内置的是 CPU 版 onnxruntime，默认不会命中）
GPU_ENV = "VIDEOTONOTES_EMBED_GPU"
MODEL_FILENAME = "model_int8.onnx"
MAX_LENGTH = 256
BATCH_SIZE = 32
CACHE_LIMIT = 4096

# 下载源：国内镜像优先，官方源兜底
DOWNLOAD_MIRRORS = ("https://hf-mirror.com", "https://huggingface.co")


@dataclass(frozen=True)
class ModelSpec:
    model_id: str
    label: str
    repo: str
    dirname: str
    approx_mb: int
    builtin: bool
    dimension: int
    # 需要下载的文件（相对仓库根）
    files: tuple[str, ...] = (
        "config.json",
        "tokenizer.json",
        "tokenizer_config.json",
        "special_tokens_map.json",
        "vocab.txt",
        "onnx/model_int8.onnx",
    )


MODELS: dict[str, ModelSpec] = {
    "light": ModelSpec(
        model_id="light",
        label="轻量 · bge-small（内置）",
        repo="Xenova/bge-small-zh-v1.5",
        dirname="bge-small-zh-v1.5",
        approx_mb=24,
        builtin=True,
        dimension=512,
    ),
    "quality": ModelSpec(
        model_id="quality",
        label="高级 · bge-base（需下载）",
        repo="Xenova/bge-base-zh-v1.5",
        dirname="bge-base-zh-v1.5",
        approx_mb=98,
        builtin=False,
        dimension=768,
    ),
}

DEFAULT_MODEL = "light"

_cache_root: Path | None = None


def configure_cache(root: Path | None) -> None:
    """工作区里的模型缓存目录（高级档下载到这里）。"""
    global _cache_root
    _cache_root = Path(root) if root is not None else None


def spec(model_id: str | None) -> ModelSpec:
    return MODELS.get(str(model_id or DEFAULT_MODEL).strip(), MODELS[DEFAULT_MODEL])


def _builtin_dirs(dirname: str) -> list[Path]:
    dirs: list[Path] = []
    env = os.environ.get(MODEL_DIR_ENV, "").strip()
    if env:
        candidate = Path(env)
        # 允许把环境变量指到 models/ 根目录或具体模型目录
        dirs.append(candidate if candidate.name == dirname else candidate / dirname)
    here = Path(__file__).resolve()
    # src/backend/semantic.py -> src/models/<name>；打包后 _internal/backend/... 同理
    for parent in here.parents:
        dirs.append(parent / "models" / dirname)
        dirs.append(parent / "_internal" / "models" / dirname)
    return dirs


def model_dirs(model_id: str | None = None) -> list[Path]:
    model = spec(model_id)
    dirs = _builtin_dirs(model.dirname)
    if _cache_root is not None:
        dirs.insert(0, _cache_root / model.dirname)
    return dirs


def _model_file(directory: Path) -> Path | None:
    """模型权重可能放在目录根上，也可能像 HuggingFace 仓那样在 onnx/ 子目录。"""
    for relative in (MODEL_FILENAME, f"onnx/{MODEL_FILENAME}", "onnx/model.onnx"):
        candidate = directory / relative
        if candidate.is_file():
            return candidate
    return None


def resolve_model_dir(model_id: str | None = None) -> Path | None:
    for path in model_dirs(model_id):
        if (path / "tokenizer.json").is_file() and _model_file(path) is not None:
            return path
    return None


def _disabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip() not in {"", "0", "false", "False"}


def _runtime_ready() -> bool:
    try:
        import onnxruntime  # noqa: F401
        import tokenizers  # noqa: F401
    except Exception:  # pragma: no cover - 依赖缺失时走回落路径
        return False
    return True


def available(model_id: str | None = None) -> bool:
    if _disabled() or not _runtime_ready():
        return False
    return resolve_model_dir(model_id) is not None


def gpu_available() -> bool:
    """只有显式打开开关且运行时装了 CUDA provider 时才走 GPU。"""
    if os.environ.get(GPU_ENV, "").strip() not in {"1", "true", "True", "yes"}:
        return False
    try:
        import onnxruntime as ort

        return "CUDAExecutionProvider" in ort.get_available_providers()
    except Exception:  # pragma: no cover - 环境问题按不可用处理
        return False


class _Encoder:
    """ONNX 编码器：CLS 池化 + L2 归一化，与 bge 的 sentence-transformers 用法一致。"""

    def __init__(self, model_dir: Path, dimension: int) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.dimension = dimension
        self._tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        self._tokenizer.enable_truncation(max_length=MAX_LENGTH)
        self._tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        model_path = _model_file(model_dir)
        if model_path is None:  # pragma: no cover - resolve_model_dir 已保证存在
            raise FileNotFoundError(f"缺少 {MODEL_FILENAME}")
        providers = ["CPUExecutionProvider"]
        if gpu_available():
            providers.insert(0, "CUDAExecutionProvider")
        self._session = ort.InferenceSession(
            str(model_path), sess_options=options, providers=providers
        )
        self._input_names = {item.name for item in self._session.get_inputs()}
        self._cache: dict[str, np.ndarray] = {}
        self._lock = threading.Lock()
        self._cache_lock = threading.Lock()

    @property
    def cache_size(self) -> int:
        return len(self._cache)

    def _normalize(self, text: str) -> str:
        return " ".join((text or "").split())

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        cleaned = [self._normalize(text) for text in texts]
        missing = [text for text in dict.fromkeys(cleaned) if text not in self._cache]
        for start in range(0, len(missing), BATCH_SIZE):
            batch = missing[start:start + BATCH_SIZE]
            with self._lock:
                encodings = self._tokenizer.encode_batch(batch)
                feed: dict[str, np.ndarray] = {}
                ids = np.asarray([e.ids for e in encodings], dtype=np.int64)
                mask = np.asarray([e.attention_mask for e in encodings], dtype=np.int64)
                feed["input_ids"] = ids
                feed["attention_mask"] = mask
                if "token_type_ids" in self._input_names:
                    feed["token_type_ids"] = np.asarray(
                        [e.type_ids for e in encodings], dtype=np.int64
                    )
                vectors = self._session.run(None, feed)[0]
            for row, text in zip(vectors, batch, strict=False):
                vector = np.asarray(row[0], dtype=np.float32)  # CLS 池化
                norm = float(np.linalg.norm(vector)) or 1.0
                with self._cache_lock:
                    if len(self._cache) >= CACHE_LIMIT:
                        self._cache.clear()
                    self._cache[text] = vector / norm
        out = np.empty((len(cleaned), self.dimension), dtype=np.float32)
        for index, text in enumerate(cleaned):
            out[index] = self._cache[text]
        return out


class SemanticScorer:
    """对齐用的相似度打分器：一次编码，多段比较。"""

    def __init__(self, encoder: _Encoder, model_id: str = DEFAULT_MODEL) -> None:
        self._encoder = encoder
        self.model_id = model_id

    def similarities(self, text: str, candidates: Sequence[str]) -> list[float]:
        if not candidates:
            return []
        matrix = self._encoder.encode([text, *candidates])
        query, pool = matrix[0], matrix[1:]
        scores = pool @ query  # 已归一化，点积即余弦
        return [float(value) for value in scores]


_scorers: dict[str, SemanticScorer] = {}
_failed: set[str] = set()
_init_lock = threading.Lock()


def get_scorer(model_id: str | None = None) -> SemanticScorer | None:
    """按模型 id 懒加载单例；模型不可用时返回 None（只告警一次）。"""
    model = spec(model_id)
    cached = _scorers.get(model.model_id)
    if cached is not None:
        return cached
    if _disabled() or model.model_id in _failed or not available(model.model_id):
        return None
    with _init_lock:
        cached = _scorers.get(model.model_id)
        if cached is not None:
            return cached
        if model.model_id in _failed:
            return None
        try:
            model_dir = resolve_model_dir(model.model_id)
            if model_dir is None:
                _failed.add(model.model_id)
                return None
            encoder = _Encoder(model_dir, model.dimension)
            scorer = SemanticScorer(encoder, model.model_id)
            _scorers[model.model_id] = scorer
            return scorer
        except Exception as exc:  # pragma: no cover - 环境问题按不可用处理
            import logging

            logging.getLogger(__name__).warning(
                "句向量模型加载失败（%s），回退字面相似度：%s", model.model_id, exc
            )
            _failed.add(model.model_id)
            return None


def status(model_id: str | None = None) -> dict[str, object]:
    """给调试接口用：模型是否可用、目录、缓存规模。"""
    model = spec(model_id)
    model_dir = resolve_model_dir(model.model_id)
    scorer = _scorers.get(model.model_id)
    return {
        "model": model.model_id,
        "label": model.label,
        "enabled": available(model.model_id),
        "model_dir": str(model_dir) if model_dir else None,
        "loaded": scorer is not None,
        "cache_size": scorer._encoder.cache_size if scorer is not None else 0,
    }


def catalog() -> list[dict[str, object]]:
    """设置界面用：两档模型的安装状态。"""
    entries: list[dict[str, object]] = []
    for model in MODELS.values():
        entries.append(
            {
                "id": model.model_id,
                "label": model.label,
                "repo": model.repo,
                "approx_mb": model.approx_mb,
                "builtin": model.builtin,
                "installed": resolve_model_dir(model.model_id) is not None,
                "default": model.model_id == DEFAULT_MODEL,
            }
        )
    return entries


def _download_file(url: str, target: Path, progress: Callable[[int, int], None]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "VideoToNo/1.5.1"})
    with urllib.request.urlopen(request, timeout=60) as response:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        tmp = target.with_suffix(target.suffix + ".part")
        with tmp.open("wb") as handle:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                progress(done, total)
        tmp.replace(target)


def download_model(
    model_id: str, progress: Callable[[int, int], None] | None = None
) -> Path:
    """下载高级档模型到缓存目录，返回模型目录。失败抛异常，调用方负责记录。"""
    model = spec(model_id)
    if model.builtin:
        raise ValueError(f"{model.model_id} 是内置模型，无需下载")
    if _cache_root is None:
        raise RuntimeError("尚未配置模型缓存目录")
    directory = _cache_root / model.dirname
    files = model.files
    total_bytes = sum(
        _remote_size(url)
        for url in (_first_url(model.repo, name) for name in files)
        if url
    )
    downloaded = 0
    report = progress or (lambda done, total: None)
    for name in files:
        url = _first_url(model.repo, name)
        if url is None:
            raise RuntimeError(f"下载失败：{model.repo}/{name} 没有可用镜像")
        expected = _remote_size(url) or 0
        state = {"done": 0}

        def step(chunk_done: int, chunk_total: int, state=state, expected=expected) -> None:
            state["done"] = chunk_done
            report(downloaded + chunk_done, max(total_bytes, downloaded + (chunk_total or expected)))

        _download_file(url, directory / name, step)
        downloaded += expected or state["done"]
    return directory


def _first_url(repo: str, name: str) -> str | None:
    for base in DOWNLOAD_MIRRORS:
        url = f"{base}/{repo}/resolve/main/{name}"
        try:
            request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "VideoToNo"})
            with urllib.request.urlopen(request, timeout=20) as response:
                if response.status == 200:
                    return url
        except Exception:  # 镜像不通就换下一个
            continue
    return None


def _remote_size(url: str | None) -> int:
    if not url:
        return 0
    try:
        request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "VideoToNo"})
        with urllib.request.urlopen(request, timeout=20) as response:
            return int(response.headers.get("Content-Length") or 0)
    except Exception:  # pragma: no cover - 拿不到大小不影响下载
        return 0
