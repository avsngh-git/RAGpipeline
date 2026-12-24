"""Tests for the tracked frozen profile manifest."""

from dataclasses import replace
from pathlib import Path

import pytest

from research_platform.search.profile_manifest import load_frozen_profile

ROOT = Path(__file__).resolve().parents[1]


def test_frozen_profile_reconstructs_and_verifies_canonical_identity() -> None:
    profile = load_frozen_profile(ROOT / "benchmarks/phase2/frozen-profile-v1.toml")

    assert (
        profile.profile_id
        == "sha256:243e3d5923ee930940a29cf4ba79db2392cf4a5bfe777a54cedd2a316fd22870"
    )
    assert (
        profile.snapshot.chunk_selection_id
        == "sha256:cc5b7c30962ce66ad279a5ff95b0e1e6dd8aede68980292717d1a7a23ecd6f18"
    )
    assert profile.candidate_limits.rerank_top_k == 50
    assert profile.selection_rules.evidence_per_paper_limit == 5
    assert profile.selection_rules.paper_support_limit == 5

    assert (
        profile.dense_index is not None
        and profile.dense_index.index_configuration_id
        == "sha256:21cb8e4df7f24affb524a84a788f275fa54b08076d519afb1ecf5961ac88ee02"
    )


def test_frozen_profile_rejects_changed_acceptance_digest(tmp_path: Path) -> None:
    source = ROOT / "benchmarks/phase2/frozen-profile-v1.toml"
    manifest = tmp_path / source.name
    text = source.read_text(encoding="utf-8")
    manifest.write_text(text, encoding="utf-8")
    (tmp_path / "acceptance-v1.toml").write_text("changed = true\n", encoding="utf-8")

    import re

    text = re.sub(
        r'acceptance_config = "[^"]+"',
        'acceptance_config = "benchmarks/phase2/acceptance-v1.toml"',
        text,
    )
    manifest.write_text(text, encoding="utf-8")

    try:
        load_frozen_profile(manifest)
    except ValueError as error:
        assert "acceptance configuration digest" in str(error)
    else:
        raise AssertionError("changed acceptance configuration should be rejected")


def test_active_profile_pointer_is_shared_by_runtime_cli_and_image() -> None:
    from research_platform.ingestion.cli import _load_retrieval_profile
    from research_platform.search.active_profile import (
        ACTIVE_PROFILE_POINTER_FILENAME,
        resolve_frozen_profile_path,
    )

    pointer_path = ROOT / "benchmarks/phase2" / ACTIVE_PROFILE_POINTER_FILENAME
    manifest_path = resolve_frozen_profile_path(pointer_path)
    runtime_profile = load_frozen_profile(manifest_path)
    cli_profile = _load_retrieval_profile(pointer_path)
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")

    assert manifest_path.name == "frozen-profile-v10-qdrant.toml"
    assert cli_profile.profile_id == runtime_profile.profile_id
    assert runtime_profile.profile_id == (
        "sha256:d4d26d267d22c639fde5f486a3e6c22aa9ec113ac4cc3e1aa31f58e857c55ba2"
    )
    assert runtime_profile.candidate_limits.rerank_top_k == 16
    assert "acceptance-v14.toml" in manifest_path.read_text(encoding="utf-8")
    assert ACTIVE_PROFILE_POINTER_FILENAME in dockerfile
    assert "frozen-profile-v10-qdrant.toml" in dockerfile
    assert "acceptance-v14.toml" in dockerfile
    assert f"!benchmarks/phase2/{ACTIVE_PROFILE_POINTER_FILENAME}" in dockerignore


def test_default_active_profile_resolves_from_runtime_bundle_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from research_platform.search.active_profile import resolve_frozen_profile_path

    benchmark_dir = tmp_path / "benchmarks" / "phase2"
    benchmark_dir.mkdir(parents=True)
    for name in ("active-profile.toml", "frozen-profile-v10-qdrant.toml"):
        shutil.copyfile(ROOT / "benchmarks/phase2" / name, benchmark_dir / name)
    monkeypatch.chdir(tmp_path)

    assert (
        resolve_frozen_profile_path()
        == benchmark_dir / "frozen-profile-v10-qdrant.toml"
    )


def test_active_profile_pointer_rejects_a_changed_manifest_digest(
    tmp_path: Path,
) -> None:
    import shutil

    from research_platform.search.active_profile import resolve_frozen_profile_path

    benchmark_dir = tmp_path / "benchmarks" / "phase2"
    benchmark_dir.mkdir(parents=True)
    shutil.copyfile(
        ROOT / "benchmarks/phase2/frozen-profile-v10-qdrant.toml",
        benchmark_dir / "frozen-profile-v10-qdrant.toml",
    )
    pointer = (ROOT / "benchmarks/phase2/active-profile.toml").read_text(
        encoding="utf-8"
    )
    (benchmark_dir / "active-profile.toml").write_text(
        pointer.replace("sha256:", "sha256:0", 1), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="manifest digest differs"):
        resolve_frozen_profile_path(
            benchmark_dir / "active-profile.toml", repository_root=tmp_path
        )


def test_ettin_dev_profile_loads_but_is_not_frozen_or_active() -> None:
    from research_platform.search.profile_manifest import (
        load_retrieval_profile_manifest,
    )
    from research_platform.search.reranker_models import (
        validate_supported_reranker_identity,
    )

    path = ROOT / "benchmarks/phase2/dev-profile-ettin150m-v1.toml"
    profile = load_retrieval_profile_manifest(path)

    assert profile.reranker is not None
    assert profile.reranker.model == "cross-encoder/ettin-reranker-150m-v1"
    assert profile.reranker.maximum_input_tokens == 2048
    assert profile.reranker.precision == "fp16"
    assert profile.candidate_limits.rerank_top_k == 16
    validate_supported_reranker_identity(profile.reranker)
    with pytest.raises(ValueError, match="not frozen"):
        load_frozen_profile(path)
    active = (ROOT / "benchmarks/phase2/active-profile.toml").read_text("utf-8")
    assert "ettin" not in active


def test_fp32_precision_keeps_the_frozen_profile_identity() -> None:
    profile = load_frozen_profile(ROOT / "benchmarks/phase2/frozen-profile-v9.toml")

    assert profile.reranker is not None and profile.reranker.precision == "fp32"
    assert "precision" not in profile.to_dict()["reranker"]  # type: ignore[index]


def test_serving_profiles_are_derived_from_the_active_freeze() -> None:
    from research_platform.search.application import _resolve_serving_profiles
    from research_platform.search.lexical_branches import (
        QDRANT_SCIENTIFIC_BM25_IDENTITY,
    )

    path = ROOT / "benchmarks/phase2/frozen-profile-v10-qdrant.toml"
    serving = _resolve_serving_profiles(path)

    assert serving.frozen == load_frozen_profile(path)
    assert serving.frozen.profile_id == (
        "sha256:d4d26d267d22c639fde5f486a3e6c22aa9ec113ac4cc3e1aa31f58e857c55ba2"
    )
    assert serving.configuration.collection_name == "phase2-dev-gte-modernbert-base-v1"
    assert serving.configuration.vector_size == 768
    assert serving.bm25.lexical_index == QDRANT_SCIENTIFIC_BM25_IDENTITY
    assert serving.hybrid.lexical_index == QDRANT_SCIENTIFIC_BM25_IDENTITY
    assert serving.hybrid.reranker is None
    assert serving.hybrid.candidate_limits.rerank_top_k is None
    assert serving.dense.dense_index == serving.frozen.dense_index
    assert serving.dense.lexical_index is None


@pytest.mark.parametrize("version", ["v9", "v10"])
def test_profiles_with_the_removed_lexical_index_are_refused(version: str) -> None:
    from research_platform.search.application import (
        SearchDependencyUnavailable,
        _resolve_serving_profiles,
    )

    with pytest.raises(SearchDependencyUnavailable, match="does not serve"):
        _resolve_serving_profiles(
            ROOT / f"benchmarks/phase2/frozen-profile-{version}.toml"
        )


def test_v10_rejects_unpinned_dense_identity(tmp_path: Path) -> None:
    import shutil

    from research_platform.search.application import (
        SearchDependencyUnavailable,
        _resolve_serving_profiles,
    )

    benchmark_dir = tmp_path / "phase2"
    shutil.copytree(ROOT / "benchmarks/phase2", benchmark_dir)
    path = benchmark_dir / "frozen-profile-v10-qdrant.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            "gte-modernbert-base:no-prefix", "gte-modernbert-base:other-prefix"
        ),
        encoding="utf-8",
    )

    with pytest.raises((SearchDependencyUnavailable, ValueError)):
        _resolve_serving_profiles(path)


def test_profile_env_override_selects_candidate_without_changing_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from research_platform.search.active_profile import (
        PROFILE_OVERRIDE_ENV,
        resolve_frozen_profile_path,
    )

    candidate = ROOT / "benchmarks/phase2/frozen-profile-v9.toml"
    monkeypatch.setenv(PROFILE_OVERRIDE_ENV, str(candidate))

    assert resolve_frozen_profile_path() == candidate
    assert resolve_frozen_profile_path(
        ROOT / "benchmarks/phase2/active-profile.toml"
    ).name == ("frozen-profile-v10-qdrant.toml")


def test_wide_candidate_changes_only_limits_and_selection() -> None:
    from research_platform.search.application import _resolve_serving_profiles

    root = ROOT / "benchmarks/phase2"
    today = load_frozen_profile(root / "frozen-profile-v10-qdrant.toml")
    wide = _resolve_serving_profiles(root / "frozen-profile-v11-wide.toml").frozen

    assert wide.candidate_limits.rerank_top_k == 50
    assert wide.selection_rules.evidence_per_paper_limit == 50
    assert wide.selection_rules.evidence_result_character_budget == 24_000
    assert wide.selection_rules.evidence_result_token_budget == 8_000
    assert (
        replace(
            wide,
            candidate_limits=today.candidate_limits,
            selection_rules=today.selection_rules,
        )
        == today
    )
