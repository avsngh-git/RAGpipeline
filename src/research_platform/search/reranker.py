"""Profile-bound asynchronous adapter for batched cross-encoder scoring."""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
from collections.abc import Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock
from typing import Literal, Protocol, TypeVar

from research_platform.search.contracts import DEFAULT_SEARCH_LIMITS, EvidenceHit
from research_platform.search.profiles import RerankerIdentity, RetrievalProfile
from research_platform.search.reranker_pairs import (
    RERANKER_PAIR_FORMAT_ID,
    PairTokenCounter,
    RerankerPairBudgetExceeded,
    build_reranker_pairs,
)

_SHA256_ID = re.compile(r"^sha256:[0-9a-f]{64}$")
_FutureValue = TypeVar("_FutureValue")


def _consume_future_exception(future: asyncio.Future[_FutureValue]) -> None:
    """Retrieve errors from work that outlives a timed-out request."""
    if not future.cancelled():
        future.exception()


class CrossEncoderScorer(Protocol):
    """Synchronous model boundary; implementations return one raw score per pair."""

    def score_pairs(self, pairs: Sequence[tuple[str, str]]) -> Sequence[float]:
        """Score one batch without interpreting scores as probabilities."""

    def move(self, device: Literal["cpu", "cuda"]) -> None:
        """Move the model to another device."""


class RerankerAdapterError(RuntimeError):
    """Safe failure raised by the cross-encoder adapter."""


class RerankerProfileMismatch(ValueError):
    """The adapter identity does not match the requested retrieval profile."""


class RerankerCandidateLimitExceeded(ValueError):
    """The candidate pool exceeds its profile or adapter bound."""


class RerankerInferenceTimeout(RerankerAdapterError):
    """Scoring did not complete within the configured request budget."""


class RerankerInferenceBusy(RerankerAdapterError):
    """A timed-out inference still occupies the single model worker."""


class RerankerInferenceFailure(RerankerAdapterError):
    """The model boundary failed before returning a complete candidate pool."""


class RerankerRuntimeUnavailable(RerankerAdapterError):
    """The optional local inference runtime is not installed or usable."""


class RerankerModelLoadFailure(RerankerAdapterError):
    """Pinned tokenizer or model weights are missing or cannot be loaded."""


class RerankerDeviceUnavailable(RerankerAdapterError):
    """The requested inference device is not available in this runtime."""


class RerankerDeviceExhausted(RerankerAdapterError):
    """The device could not allocate resources for model load or inference."""


class RerankerOutputAlignmentError(RerankerAdapterError):
    """The scorer did not return exactly one score for each input pair."""


class RerankerInvalidScoreError(RerankerAdapterError):
    """The scorer returned a value that cannot be used as a finite raw score."""


@dataclass(frozen=True)
class RerankerScore:
    """One source-preserving candidate with its raw score and reranked position."""

    evidence_hit: EvidenceHit
    reranker_identity: RerankerIdentity
    profile_id: str
    query_sha256: str
    score: float
    rank: int
    original_rank: int
    pair_format_id: str = RERANKER_PAIR_FORMAT_ID

    def __post_init__(self) -> None:
        if not isinstance(self.evidence_hit, EvidenceHit):
            raise ValueError("evidence_hit must be an EvidenceHit")
        if not isinstance(self.reranker_identity, RerankerIdentity):
            raise ValueError("reranker_identity must be a RerankerIdentity")
        if not isinstance(self.profile_id, str) or not _SHA256_ID.fullmatch(
            self.profile_id
        ):
            raise ValueError("profile_id must be a SHA-256 identity")
        if not isinstance(self.query_sha256, str) or not _SHA256_ID.fullmatch(
            self.query_sha256
        ):
            raise ValueError("query_sha256 must be a SHA-256 identity")
        if (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not math.isfinite(self.score)
        ):
            raise ValueError("score must be a finite raw ranking score")
        for name in ("rank", "original_rank"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if self.pair_format_id != RERANKER_PAIR_FORMAT_ID:
            raise ValueError("unsupported reranker pair format")


class CrossEncoderReranker:
    """Score one bounded pool against the exact reranker identity in a profile.

    Token counting, pair construction and model inference run on one dedicated
    worker thread. Batches are processed serially so a model instance is never
    invoked concurrently by requests sharing this adapter.
    """

    def __init__(
        self,
        identity: RerankerIdentity,
        *,
        token_counter: PairTokenCounter,
        scorer: CrossEncoderScorer,
        batch_size: int = 4,
        maximum_candidates: int = 200,
        timeout_seconds: float = 15.0,
    ) -> None:
        if not isinstance(identity, RerankerIdentity):
            raise ValueError("identity must be a RerankerIdentity")
        if not callable(getattr(token_counter, "count_pair", None)):
            raise ValueError("token_counter must implement count_pair")
        if not callable(getattr(scorer, "score_pairs", None)):
            raise ValueError("scorer must implement score_pairs")
        for name, value in (
            ("batch_size", batch_size),
            ("maximum_candidates", maximum_candidates),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value <= 0
                or value > DEFAULT_SEARCH_LIMITS.max_candidate_limit
            ):
                raise ValueError(
                    f"{name} must be between 1 and "
                    f"{DEFAULT_SEARCH_LIMITS.max_candidate_limit}"
                )
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be finite and positive")

        self.identity = identity
        self._token_counter = token_counter
        self._scorer = scorer
        self.batch_size = batch_size
        self.maximum_candidates = maximum_candidates
        self.timeout_seconds = float(timeout_seconds)
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="cross-encoder"
        )
        self._submission_lock = Lock()
        self._active_future: Future[tuple[RerankerScore, ...]] | None = None
        self._closed = False

    async def rerank(
        self,
        profile: RetrievalProfile,
        query: str,
        candidates: Sequence[EvidenceHit],
    ) -> tuple[RerankerScore, ...]:
        """Return all candidates ordered by descending raw score.

        Equal scores retain original fused rank. Any timeout, over-budget pair,
        malformed score or failed batch returns no partial result.
        """
        rerank_limit = self._validate_request(profile, query, candidates)
        candidate_tuple = tuple(candidates)
        if len(candidate_tuple) > rerank_limit:
            raise RerankerCandidateLimitExceeded(
                "candidate pool exceeds the profile rerank limit"
            )
        if len(candidate_tuple) > self.maximum_candidates:
            raise RerankerCandidateLimitExceeded(
                "candidate pool exceeds the adapter maximum"
            )
        if not candidate_tuple:
            return ()
        loop = asyncio.get_running_loop()
        with self._submission_lock:
            if self._closed:
                raise RerankerInferenceFailure("reranker adapter is closed")
            if self._active_future is not None and not self._active_future.done():
                raise RerankerInferenceBusy(
                    "reranker worker is still completing a previous inference"
                )
            try:
                worker_future = self._executor.submit(
                    self._score_candidates,
                    profile.profile_id,
                    query,
                    compute_query_sha256(query),
                    candidate_tuple,
                )
            except RuntimeError:
                raise RerankerInferenceFailure("reranker adapter is closed") from None
            self._active_future = worker_future
        future = asyncio.wrap_future(worker_future, loop=loop)
        future.add_done_callback(_consume_future_exception)
        try:
            return await asyncio.wait_for(
                asyncio.shield(future), timeout=self.timeout_seconds
            )
        except TimeoutError:
            raise RerankerInferenceTimeout(
                "cross-encoder scoring exceeded its configured timeout"
            ) from None
        except (RerankerAdapterError, RerankerPairBudgetExceeded):
            raise
        except Exception:
            raise RerankerInferenceFailure(
                "cross-encoder scoring failed without a complete result"
            ) from None

    async def score_texts(self, query: str, texts: Sequence[str]) -> tuple[float, ...]:
        """Score plain texts against a query, after any inference that is running.

        The model cuts a text that is longer than its input limit.
        """
        return await asyncio.wrap_future(
            self._executor.submit(self._score_texts, query, tuple(texts))
        )

    async def move(self, device: Literal["cpu", "cuda"]) -> None:
        """Move the scoring model, after any inference that is running."""
        await asyncio.wrap_future(self._executor.submit(self._scorer.move, device))

    def _score_texts(self, query: str, texts: tuple[str, ...]) -> tuple[float, ...]:
        scores: list[float] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            scores.extend(self._scorer.score_pairs([(query, text) for text in batch]))
        if len(scores) != len(texts) or not all(map(math.isfinite, scores)):
            raise RerankerInvalidScoreError("cross-encoder returned unusable scores")
        return tuple(scores)

    def close(self) -> None:
        """Stop accepting work and cancel queued batches; active inference may finish."""
        with self._submission_lock:
            if not self._closed:
                self._closed = True
                self._executor.shutdown(wait=False, cancel_futures=True)

    def _validate_request(
        self,
        profile: RetrievalProfile,
        query: str,
        candidates: Sequence[EvidenceHit],
    ) -> int:
        if not isinstance(profile, RetrievalProfile):
            raise ValueError("profile must be a RetrievalProfile")
        if profile.reranker != self.identity:
            raise RerankerProfileMismatch(
                "retrieval profile does not select this reranker identity"
            )
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be non-empty")
        if isinstance(candidates, (str, bytes)) or not isinstance(candidates, Sequence):
            raise ValueError("candidates must be a sequence of EvidenceHit values")
        if any(not isinstance(hit, EvidenceHit) for hit in candidates):
            raise TypeError("candidates must contain EvidenceHit values")
        rerank_limit = profile.candidate_limits.rerank_top_k
        if rerank_limit is None:
            raise RerankerProfileMismatch(
                "retrieval profile does not configure a rerank candidate limit"
            )
        if rerank_limit > self.maximum_candidates:
            raise RerankerCandidateLimitExceeded(
                "profile rerank limit exceeds the adapter maximum"
            )
        return rerank_limit

    def _score_candidates(
        self,
        profile_id: str,
        query: str,
        query_sha256: str,
        candidates: tuple[EvidenceHit, ...],
    ) -> tuple[RerankerScore, ...]:
        tokenizer_id = f"{self.identity.model}@{self.identity.revision}"
        try:
            pairs = build_reranker_pairs(
                query,
                candidates,
                token_counters={tokenizer_id: self._token_counter},
                maximum_pair_tokens=self.identity.maximum_input_tokens,
            )
        except (RerankerPairBudgetExceeded, RerankerAdapterError):
            raise
        except Exception:
            raise RerankerInferenceFailure(
                "cross-encoder pair preparation failed"
            ) from None
        scored: list[tuple[EvidenceHit, float, int]] = []
        # Batch by ascending token length to minimise padding. Results are keyed
        # by their pair, and the final sort below is order-independent, so the
        # original candidate order never influences the outcome.
        order = sorted(
            range(len(pairs)),
            key=lambda index: (
                sum(count for _, count in pairs[index].token_counts),
                index,
            ),
        )
        for start in range(0, len(order), self.batch_size):
            indexes = order[start : start + self.batch_size]
            batch = tuple(
                (pairs[index].query, pairs[index].evidence_hit.text)
                for index in indexes
            )
            try:
                batch_scores = self._scorer.score_pairs(batch)
            except RerankerAdapterError:
                raise
            except Exception:
                raise RerankerInferenceFailure(
                    "cross-encoder batch inference failed"
                ) from None
            if isinstance(batch_scores, (str, bytes)) or not isinstance(
                batch_scores, Sequence
            ):
                raise RerankerOutputAlignmentError(
                    "cross-encoder output is not a score sequence"
                )
            if len(batch_scores) != len(batch):
                raise RerankerOutputAlignmentError(
                    "cross-encoder output count does not match its input batch"
                )
            for offset, raw_score in enumerate(batch_scores):
                if (
                    isinstance(raw_score, bool)
                    or not isinstance(raw_score, (int, float))
                    or not math.isfinite(raw_score)
                ):
                    raise RerankerInvalidScoreError(
                        "cross-encoder returned a non-finite or non-numeric score"
                    )
                pair = pairs[indexes[offset]]
                scored.append(
                    (pair.evidence_hit, float(raw_score), pair.evidence_hit.rank)
                )

        scored.sort(key=lambda item: (-item[1], item[2], item[0].chunk_id))
        return tuple(
            RerankerScore(
                evidence_hit=evidence_hit,
                reranker_identity=self.identity,
                profile_id=profile_id,
                query_sha256=query_sha256,
                score=score,
                rank=rank,
                original_rank=original_rank,
            )
            for rank, (evidence_hit, score, original_rank) in enumerate(scored, start=1)
        )


def compute_query_sha256(query: str) -> str:
    """Return a content identity without retaining the user's query text."""
    return "sha256:" + hashlib.sha256(query.encode("utf-8")).hexdigest()
