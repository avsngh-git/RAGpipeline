"""A local search model that breaks on the GPU is loaded again instead of staying broken."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace
from typing import Any

import pytest

from research_platform.ingestion import embeddings, model_device
from research_platform.ingestion.embeddings import (
    EmbeddingModelError,
    GTEModernBertBaseEmbedder,
)
from research_platform.search import reranker_models
from research_platform.search.profiles import RerankerIdentity
from research_platform.search.reranker_models import (
    MINILM_RERANKER_MODEL,
    MINILM_RERANKER_REVISION,
    PinnedSentenceTransformersReranker,
)


class _Tokenizer:
    is_fast = True

    def __call__(self, *_: object, **__: object) -> dict[str, list[int]]:
        return {"input_ids": [1, 2]}


class _Gpu:
    """Fake libraries whose models fail on the GPU while it is broken."""

    def __init__(self) -> None:
        self.loads: list[tuple[str, str]] = []
        self.models: list[_Model] = []
        self.dead = False
        self.refuses_loads = False
        self.torch = SimpleNamespace(
            float16="fp16",
            float32="fp32",
            empty=lambda size, dtype: (size, dtype),
            cuda=SimpleNamespace(is_available=lambda: True, empty_cache=lambda: None),
        )

    def load(self, *_: object, device: str, **options: Any) -> _Model:
        self.loads.append((device, options["model_kwargs"]["dtype"]))
        if device == "cuda" and self.refuses_loads:
            raise RuntimeError("CUDA error: device not ready")
        self.models.append(_Model(self, device))
        return self.models[-1]


class _Weights:
    def to(self, _: str) -> _Weights:
        return self


class _Model:
    def __init__(self, gpu: _Gpu, device: str) -> None:
        self.gpu = gpu
        self.device = device
        self.broken = False
        self.tokenizer = _Tokenizer()
        self.weight = SimpleNamespace(data=_Weights(), dtype="fp16")
        self.positions = SimpleNamespace(data="positions", dtype="fp32")

    def _check(self) -> None:
        if self.device == "cuda" and (self.broken or self.gpu.dead):
            raise RuntimeError("CUDA error: unknown error")

    def encode(self, texts: list[str], **_: object) -> list[list[float]]:
        self._check()
        return [[1.0] + [0.0] * 767 for _ in texts]

    def predict(self, pairs: list[tuple[str, str]], **_: object) -> list[float]:
        self._check()
        return [0.5] * len(pairs)

    def to(self, device: str) -> None:
        self._check()
        self.device = device

    def parameters(self) -> list[Any]:
        return [self.weight]

    def buffers(self) -> list[Any]:
        return [self.positions]


@pytest.fixture
def gpu(monkeypatch: pytest.MonkeyPatch) -> _Gpu:
    fake = _Gpu()
    tokenizers = SimpleNamespace(from_pretrained=lambda *_, **__: _Tokenizer())
    packages = {
        "torch": fake.torch,
        "transformers": SimpleNamespace(AutoTokenizer=tokenizers),
        "sentence_transformers": SimpleNamespace(
            SentenceTransformer=fake.load, CrossEncoder=fake.load
        ),
    }
    libraries = SimpleNamespace(import_module=packages.__getitem__)
    for module in (embeddings, model_device, reranker_models):
        monkeypatch.setattr(module, "importlib", libraries)
    return fake


class _Search:
    """The same calls for both search models."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.embedder = GTEModernBertBaseEmbedder(device="cuda", precision="fp16")
        self.reranker = PinnedSentenceTransformersReranker(
            RerankerIdentity(
                model=MINILM_RERANKER_MODEL,
                revision=MINILM_RERANKER_REVISION,
                preprocessing_revision="query-source-chunk-v1",
                maximum_input_tokens=512,
                precision="fp16",
            ),
            device="cuda",
        )

    def run(self) -> None:
        if self.kind == "embedder":
            configuration = GTEModernBertBaseEmbedder.index_configuration()
            vector = asyncio.run(
                self.embedder.embed_query("question", configuration=configuration)
            )
            assert vector[0] == 1.0
        else:
            assert self.reranker.score_pairs([("question", "text")]) == (0.5,)

    def move(self, device: Any) -> None:
        if self.kind == "embedder":
            asyncio.run(self.embedder.move(device))
        else:
            self.reranker.move(device)


@pytest.fixture(params=["embedder", "reranker"])
def search(request: pytest.FixtureRequest, gpu: _Gpu) -> _Search:
    model = _Search(request.param)
    model.run()
    assert gpu.loads == [("cuda", "fp16")]
    return model


def test_a_broken_model_is_reloaded_on_the_gpu(
    gpu: _Gpu, search: _Search, caplog: pytest.LogCaptureFixture
) -> None:
    gpu.models[0].broken = True

    with caplog.at_level(logging.WARNING):
        search.run()
    search.run()

    assert gpu.loads[1:] == [("cuda", "fp16")]
    assert gpu.models[0].weight.data == (0, "fp16")
    assert gpu.models[0].positions.data == (0, "fp32")
    assert [record.reason for record in caplog.records] == ["CUDA error: unknown error"]


def test_a_dead_gpu_leaves_search_working_on_the_cpu(
    gpu: _Gpu, search: _Search
) -> None:
    gpu.dead = True

    search.run()
    search.run()

    assert gpu.loads[1:] == [("cuda", "fp16"), ("cpu", "fp32")]


def test_the_log_says_why_a_reload_failed(
    gpu: _Gpu, search: _Search, caplog: pytest.LogCaptureFixture
) -> None:
    gpu.dead = gpu.refuses_loads = True

    with caplog.at_level(logging.WARNING):
        search.run()

    assert [record.reason for record in caplog.records] == [
        "CUDA error: unknown error",
        "CUDA error: device not ready",
    ]


def test_leaving_a_dead_gpu_loads_a_cpu_copy(gpu: _Gpu, search: _Search) -> None:
    gpu.dead = True

    search.move("cpu")
    search.run()

    assert gpu.loads[1:] == [("cpu", "fp32")]


def test_a_failure_on_the_cpu_is_not_retried(gpu: _Gpu) -> None:
    embedder = GTEModernBertBaseEmbedder(device="cpu")
    configuration = GTEModernBertBaseEmbedder.index_configuration()
    asyncio.run(embedder.embed_query("question", configuration=configuration))
    gpu.models[0].encode = lambda *_, **__: 1 / 0  # type: ignore[method-assign]

    with pytest.raises(EmbeddingModelError):
        asyncio.run(embedder.embed_query("question", configuration=configuration))

    assert gpu.loads == [("cpu", "fp32")]
