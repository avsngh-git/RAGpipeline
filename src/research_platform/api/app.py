"""FastAPI application construction and core health/search routes."""

import asyncio
import functools
import gc
import json
import logging
import multiprocessing
import os
import re
import sys
from collections.abc import Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from importlib import resources
from typing import TYPE_CHECKING, Any, AsyncIterator, Final, Literal, NoReturn

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from research_platform.auth.keys import ApiKeyStore, PostgresApiKeyStore
from research_platform.config import Settings
from research_platform.ingestion.generation_index import (
    GenerationIndexConfiguration,
    SparseVector,
)
from research_platform.ingestion.indexing import IndexConfiguration, VectorEmbedder
from research_platform.ingestion.paper_index import SparsePaperEncoder
from research_platform.mcp.mount import mount_mcp
from research_platform.observability.logging_config import configure_logging
from research_platform.observability.metrics import render_metrics
from research_platform.observability.request_context import RequestIDMiddleware
from research_platform.observability.request_logging import RequestLoggingMiddleware
from research_platform.observability.request_metrics import HttpMetricsMiddleware
from research_platform.observability.tracing import (
    TracingSettings,
    configure_tracing,
    shutdown_tracing,
)
from research_platform.services.readiness import (
    LiveDependencyChecker,
    ReadinessChecker,
    ReadinessReport,
)
from research_platform.tools.research_tools import DiscoveryService

from .auth import AuthSettings
from .body_limit import BodySizeLimitMiddleware
from .errors import (
    AppError,
    handle_app_error,
    handle_http_error,
    handle_unexpected_error,
)
from .ingestion_routes import IngestionAPIService, create_ingestion_router
from .rate_limits import RateLimitSettings, TokenBucketLimiter
from .research_routes import ResearchAPIServices, create_research_router
from .routes import Phase2APIServices, create_phase2_router

logger = logging.getLogger("research_platform.api")

_SEARCH_START_ATTEMPTS: Final = 3
_SEARCH_START_WAIT_SECONDS: Final = 20.0
_SEARCH_START_VARIABLE: Final = "RESEARCH_PLATFORM_SEARCH_START_ATTEMPT"

if TYPE_CHECKING:
    from research_platform.config import DiscoverySettings
    from research_platform.ingestion.config import DiscoveryConfig
    from research_platform.search.paper_similarity import PaperSimilarityReader


class _DiscoveryEmbedder:
    """Combine the runtime dense embedder with the frozen paper sparse encoder."""

    def __init__(self, dense: VectorEmbedder, sparse: SparsePaperEncoder) -> None:
        self._dense = dense
        self._sparse = sparse

    async def embed(
        self,
        texts: Sequence[str],
        *,
        configuration: IndexConfiguration,
    ) -> Sequence[Sequence[float]]:
        return await self._dense.embed(texts, configuration=configuration)

    async def encode_papers(
        self, texts: Sequence[str]
    ) -> tuple[tuple[SparseVector, tuple[str, ...]], ...]:
        return await self._sparse.encode_papers(texts)


# One OpenAlex client serves every run for the life of the API process. Its total
# request limit must therefore not be the per-run limit: the spend ledger enforces
# the per-run and daily limits. This ceiling only stops a runaway process.
_API_OPENALEX_REQUEST_CEILING: Final = 1_000_000
_UI_CONTENT_SECURITY_POLICY: Final = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'"
)
_UI_ASSET_NAME: Final = re.compile(r"^[a-z][a-z0-9-]*\.(js|css)$")
_UI_MEDIA_TYPES: Final = {"js": "text/javascript", "css": "text/css"}


@functools.cache
def _ui_asset(name: str) -> str:
    return (
        resources.files("research_platform.api")
        .joinpath("static", name)
        .read_text(encoding="utf-8")
    )


@functools.cache
def _ui_asset_names() -> frozenset[str]:
    static = resources.files("research_platform.api").joinpath("static")
    return frozenset(
        item.name for item in static.iterdir() if _UI_ASSET_NAME.match(item.name)
    )


def api_discovery_config(settings: "DiscoverySettings") -> "DiscoveryConfig":
    """OpenAlex client configuration for the API's online discovery."""
    from research_platform.ingestion.config import (
        DiscoveryConfig,
        DiscoveryLimits,
        YearRange,
    )

    return DiscoveryConfig(
        queries=("deep research",),
        year_range=YearRange(start_year=2020, end_year=2100),
        limits=DiscoveryLimits(
            per_page=settings.results_per_request,
            max_pages_per_query=settings.max_search_requests_per_run,
            max_total_requests=_API_OPENALEX_REQUEST_CEILING,
            max_retries=2,
            timeout_seconds=15.0,
            minimum_request_interval_seconds=1.0,
        ),
    )


async def _build_discovery_embedder(
    dense: VectorEmbedder,
    pool: Any,
    configuration: GenerationIndexConfiguration,
) -> VectorEmbedder:
    """Attach sparse encoding using the lexical settings frozen with this generation."""
    if configuration.lexical is None:
        return dense

    from research_platform.ingestion.sparse_build import SparseEncoder
    from research_platform.search.sparse_lexical import VocabularyRepository

    sparse = SparseEncoder(VocabularyRepository(pool), configuration.lexical)
    await sparse.prepare()
    return _DiscoveryEmbedder(dense, sparse)


async def _start_search_runtime(settings: Settings) -> Any:
    """Start search; when its models cannot load, try again in a fresh process.

    Another process can still hold the GPU for a while, for example after a restart.
    And when the graphics driver was reset, a process that was using the GPU cannot use
    it again, so trying again in the same process would fail too.
    """
    from research_platform.ingestion.embeddings import EmbeddingModelError
    from research_platform.ingestion.model_device import log_model_failure
    from research_platform.search.application import create_phase2_runtime
    from research_platform.search.reranker import RerankerAdapterError

    attempt = int(os.environ.pop(_SEARCH_START_VARIABLE, "1"))
    try:
        return await create_phase2_runtime(settings)
    except (EmbeddingModelError, RerankerAdapterError) as error:
        log_model_failure(f"search_start_attempt_{attempt}", error)
        # A server that runs the app in worker processes starts those itself.
        if (
            attempt >= _SEARCH_START_ATTEMPTS
            or multiprocessing.parent_process() is not None
        ):
            raise
    await asyncio.sleep(_SEARCH_START_WAIT_SECONDS)
    _restart_process(attempt + 1)


def _restart_process(attempt: int) -> NoReturn:
    """Replace this process with a new one: same process ID and command, no GPU state."""
    logger.warning("process_restarting", extra={"attempts": attempt})
    os.environ[_SEARCH_START_VARIABLE] = str(attempt)
    # An open handle to the GPU would carry its state into the new program.
    for name in os.listdir("/proc/self/fd"):
        if int(name) > 2:
            try:
                os.set_inheritable(int(name), False)
            except OSError:
                pass  # The handle that listed the directory is closed already.
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])


class HealthResponse(BaseModel):
    """Response returned by the process liveness endpoint."""

    status: Literal["ok"]


class ReadyResponse(BaseModel):
    """Response returned by dependency readiness checks."""

    status: Literal["ready", "not_ready"]
    dependencies: dict[str, Literal["ok", "unavailable"]]


def create_app(
    settings: Settings | None = None,
    dependency_checker: ReadinessChecker | None = None,
    api_services: Phase2APIServices | None = None,
    research_services: ResearchAPIServices | None = None,
    ingestion_service: IngestionAPIService | None = None,
    auth_settings: AuthSettings | None = None,
    api_key_store: ApiKeyStore | None = None,
    rate_limit_settings: RateLimitSettings | None = None,
) -> FastAPI:
    """Create the HTTP application with health and Phase 2 routes."""
    settings = settings or Settings()
    auth_settings = auth_settings or AuthSettings.from_env(settings.environment)
    rate_limit_settings = rate_limit_settings or RateLimitSettings.from_env()
    auth_settings.validate(settings.environment)
    configure_logging(settings.log_level)
    configure_tracing(
        TracingSettings.from_env(settings.environment), service_name="research-api"
    )
    dependency_checker = dependency_checker or LiveDependencyChecker(settings)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            stack.callback(shutdown_tracing)
            await stack.enter_async_context(
                application.state.mcp_server.session_manager.run()
            )
            runtime: Any | None = None
            application.state.phase2_runtime_ready = (
                True if api_services is not None else None
            )
            application.state.research_runtime_ready = (
                True if research_services is not None else None
            )
            application.state.phase2_services = api_services
            application.state.research_services = research_services
            application.state.ingestion_service = ingestion_service
            application.state.api_key_store = api_key_store

            if api_services is None and settings.environment != "test":
                try:
                    runtime = await _start_search_runtime(settings)
                    stack.push_async_callback(runtime.close)
                    application.state.phase2_services = runtime.api_services
                    application.state.phase2_runtime_ready = True
                except Exception as error:
                    runtime = None
                    application.state.phase2_services = None
                    application.state.phase2_runtime_ready = False
                    logger.error(
                        "phase2_runtime_unavailable",
                        extra={"error_type": type(error).__name__},
                    )

            runtime_pool = getattr(runtime, "pool", None)
            if api_key_store is None and runtime_pool is not None:
                application.state.api_key_store = PostgresApiKeyStore(runtime_pool)

            if (
                ingestion_service is None
                and runtime is not None
                and settings.environment != "test"
            ):
                try:
                    application.state.ingestion_service = _build_ingestion_service(
                        settings, runtime
                    )
                except Exception as error:
                    application.state.ingestion_service = None
                    logger.error(
                        "ingestion_service_unavailable",
                        extra={"error_type": type(error).__name__},
                    )

            if research_services is None:
                if runtime is not None and settings.environment != "test":
                    research_stack = AsyncExitStack()
                    try:
                        await research_stack.__aenter__()
                        application.state.research_services = (
                            await _build_research_services(
                                settings, runtime, research_stack
                            )
                        )
                    except Exception as error:
                        await research_stack.aclose()
                        application.state.research_services = None
                        application.state.research_runtime_ready = False
                        logger.error(
                            "research_runtime_unavailable",
                            extra={"error_type": type(error).__name__},
                        )
                    except BaseException:
                        await research_stack.aclose()
                        raise
                    else:
                        stack.push_async_callback(research_stack.aclose)
                        application.state.research_runtime_ready = True
                else:
                    application.state.research_services = None
                    if runtime is not None:
                        application.state.research_runtime_ready = False
            if runtime is not None:
                # The models and libraries stay for the life of the process. Without
                # this, a full collection reads them all back from swap, which stopped
                # a search for 7 seconds.
                gc.collect()
                gc.freeze()
            yield

    app = FastAPI(
        title="Scientific Research Platform",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.phase2_services = api_services
    app.state.research_services = research_services
    app.state.settings = settings
    app.state.dependency_checker = dependency_checker
    app.state.auth_settings = auth_settings
    app.state.api_key_store = api_key_store
    app.state.rate_limit_settings = rate_limit_settings
    app.state.rate_limiter = TokenBucketLimiter(rate_limit_settings)
    app.add_middleware(
        BodySizeLimitMiddleware, max_bytes=rate_limit_settings.max_body_bytes
    )
    app.add_middleware(HttpMetricsMiddleware)
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(RequestIDMiddleware)
    app.add_exception_handler(AppError, handle_app_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_error)
    app.add_exception_handler(Exception, handle_unexpected_error)

    async def handle_validation_error(request: Request, _exc: Exception) -> Response:
        return await handle_app_error(
            request,
            AppError("invalid_request", "Request validation failed.", 422),
        )

    app.add_exception_handler(RequestValidationError, handle_validation_error)

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(status="ok")

    @app.get("/", include_in_schema=False)
    async def ui() -> HTMLResponse:
        return HTMLResponse(
            _ui_asset("index.html"),
            headers={
                "Content-Security-Policy": _UI_CONTENT_SECURITY_POLICY,
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            },
        )

    @app.get("/ui/{name}", include_in_schema=False)
    async def ui_asset(name: str) -> Response:
        if name not in _ui_asset_names():
            raise AppError("not_found", "The requested file does not exist.", 404)
        return Response(
            _ui_asset(name),
            media_type=_UI_MEDIA_TYPES[name.rsplit(".", 1)[1]],
            headers={"X-Content-Type-Options": "nosniff"},
        )

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        body, content_type = render_metrics()
        return Response(content=body, media_type=content_type)

    @app.get("/ready", response_model=ReadyResponse)
    async def ready(response: Response) -> ReadyResponse:
        report: ReadinessReport = await dependency_checker.check()
        dependencies: dict[str, Literal["ok", "unavailable"]] = {
            name: "ok" if available else "unavailable"
            for name, available in report.dependencies.items()
        }
        runtime_ready = getattr(app.state, "phase2_runtime_ready", None)
        if runtime_ready is False:
            dependencies["phase2_search"] = "unavailable"
        elif runtime_ready is True and api_services is None:
            dependencies["phase2_search"] = "ok"
        research_ready = getattr(app.state, "research_runtime_ready", None)
        if research_ready is False:
            dependencies["research_runs"] = "unavailable"
        elif research_ready is True:
            dependencies["research_runs"] = "ok"
        ready_status = all(value == "ok" for value in dependencies.values())
        if not ready_status:
            response.status_code = 503
        return ReadyResponse(
            status="ready" if ready_status else "not_ready",
            dependencies=dependencies,
        )

    app.include_router(create_phase2_router(settings, api_services))
    app.include_router(create_research_router(research_services))
    app.include_router(create_ingestion_router(ingestion_service))
    app.state.mcp_server = mount_mcp(app, settings)
    return app


async def _build_research_services(
    settings: Settings, runtime: Any, stack: AsyncExitStack
) -> ResearchAPIServices:
    """Compose and start the lifespan-owned research run runtime."""
    from research_platform.agents.graph_deep import build_deep_graph
    from research_platform.agents.graph_quick import build_quick_graph
    from research_platform.config import DiscoverySettings
    from research_platform.ingestion.provenance import code_revision
    from research_platform.llm.ollama import (
        OllamaClient,
        decoding_settings,
        unload_ollama_model,
        writer_decoding_settings,
    )
    from research_platform.llm.probe import OllamaProbe, loaded_ollama_models
    from research_platform.observability.content import (
        TraceContent,
        trace_content_from_env,
    )
    from research_platform.runs.checkpointing import open_checkpointer
    from research_platform.runs.contracts import (
        RerankerRuntimeRecord,
        ResearchMode,
        RunBudgets,
    )
    from research_platform.runs.executor import RunExecutor
    from research_platform.runs.repository import RunRepository
    from research_platform.runs.runner import (
        AnswerWriter,
        ResearchRunner,
        RunnerDependencies,
        serving_identity_resolver,
    )
    from research_platform.search.gpu_handoff import GpuHandoff
    from research_platform.search.paper_related import RelatedPaperReader
    from research_platform.tools.research_tools import ResearchTools
    from research_platform.worker.queue import IngestionQueue

    phase2_services = runtime.api_services
    if not isinstance(phase2_services, Phase2APIServices):
        raise RuntimeError("Phase 2 API services are unavailable")
    if (
        phase2_services.search is None
        or phase2_services.papers is None
        or phase2_services.citations is None
    ):
        raise RuntimeError("Phase 2 API services are incomplete")

    store = RunRepository(runtime.pool)
    ingestion_queue = IngestionQueue(runtime.pool)
    related = RelatedPaperReader(runtime.pool)
    discovery = await _build_discovery_service(settings, runtime, stack)
    similarity = _build_similarity_reader(settings, runtime)
    ingestion = await _build_membership_policy(settings, runtime)
    tools = ResearchTools(
        search=phase2_services.search,
        papers=phase2_services.papers,
        citations=phase2_services.citations,
        related=related,
        discovery=discovery,
        similarity=similarity,
        ingestion=ingestion,
    )
    llm_http = await stack.enter_async_context(
        httpx.AsyncClient(
            base_url=settings.llm_base_url.rstrip("/"),
            timeout=httpx.Timeout(settings.llm_timeout_seconds),
        )
    )
    llm = OllamaClient.from_settings(llm_http, settings)
    handoff = (
        GpuHandoff(
            (runtime.embedder.move, runtime.reranker.move),
            before=lambda: unload_ollama_model(
                settings.llm_base_url, settings.llm_model
            ),
        )
        if getattr(getattr(runtime, "reranker_runtime", None), "device", None) == "cuda"
        else None
    )
    writer = AnswerWriter(
        llm=OllamaClient.writer_from_settings(llm_http, settings),
        decoding=writer_decoding_settings(settings),
        slot=handoff.lend if handoff is not None else None,
    )
    checkpointer = await stack.enter_async_context(
        open_checkpointer(settings.database_url)
    )
    current_serving = await serving_identity_resolver(settings, runtime.pool)
    serving = await current_serving()
    reranker_runtime = getattr(runtime, "reranker_runtime", None)
    runner = ResearchRunner(
        RunnerDependencies(
            repository=store,
            tools=tools,
            llm=llm,
            writer=writer,
            rank_lines=runtime.reranker.score_texts,
            checkpointer=checkpointer,
            serving=serving,
            thinking=settings.llm_thinking,
            budgets=RunBudgets.model_validate(
                {"max_papers_per_wait": DiscoverySettings().max_papers_per_wait}
            ),
            ingestion=ingestion_queue,
            serving_resolver=current_serving,
            code_revision=code_revision(),
            decoding=decoding_settings(settings),
            reranker_runtime=(
                RerankerRuntimeRecord(
                    device=reranker_runtime.device,
                    precision=reranker_runtime.precision,
                )
                if reranker_runtime is not None
                else None
            ),
            store_llm_payloads=(
                trace_content_from_env(settings.environment) is TraceContent.FULL
            ),
            graphs={
                ResearchMode.QUICK: build_quick_graph,
                ResearchMode.DEEP_RESEARCH: build_deep_graph,
            },
        )
    )
    executor = RunExecutor(runner, store)
    stack.push_async_callback(executor.stop)
    await executor.start()
    return ResearchAPIServices(
        store=store,
        executor=executor,
        serving=serving,
        serving_resolver=current_serving,
        llm_available=OllamaProbe(
            llm_http, models=(settings.llm_model, settings.llm_writer_model)
        ),
        loaded_models=functools.partial(loaded_ollama_models, llm_http),
        import_backlog=ingestion_queue.backlog,
    )


def _build_similarity_reader(
    settings: Settings, runtime: Any
) -> "PaperSimilarityReader | None":
    """Use the configured paper catalog even when online discovery is disabled."""
    if not settings.generation_configuration.is_file():
        return None
    from research_platform.ingestion.generation_index import GenerationQdrantCollection
    from research_platform.search.paper_similarity import PaperSimilarityReader

    raw = json.loads(settings.generation_configuration.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError("generation index configuration must be an object")
    configuration = GenerationIndexConfiguration.from_dict(raw)
    return PaperSimilarityReader(
        GenerationQdrantCollection(configuration, "papers", runtime.http),
        runtime.embedder,
    )


def _build_ingestion_service(settings: Settings, runtime: Any) -> Any:
    """The API ingestion service for the configured generation, if any."""
    if not settings.generation_configuration.is_file():
        return None

    from research_platform.ingestion.generation_index import (
        GenerationIndexConfiguration,
        GenerationQdrantCollection,
    )

    from .ingestion_routes import CollectionIngestionService

    raw = json.loads(settings.generation_configuration.read_text(encoding="utf-8"))
    configuration = GenerationIndexConfiguration.from_dict(raw)
    return CollectionIngestionService(
        runtime.pool, GenerationQdrantCollection(configuration, "papers", runtime.http)
    )


async def _build_membership_policy(settings: Settings, runtime: Any) -> Any:
    """Build the ingestion membership policy for the configured generation."""
    if not settings.generation_configuration.is_file():
        return None

    from research_platform.config import DiscoverySettings
    from research_platform.ingestion.generation_index import (
        GenerationIndexConfiguration,
        GenerationQdrantCollection,
    )
    from research_platform.ingestion.generation_registry import GenerationRegistry
    from research_platform.ingestion.membership_policy import MembershipPolicy

    raw = json.loads(settings.generation_configuration.read_text(encoding="utf-8"))
    configuration = GenerationIndexConfiguration.from_dict(raw)
    collection_id = await GenerationRegistry(runtime.pool).ensure_collection(
        settings.generation_collection
    )
    return MembershipPolicy(
        runtime.pool,
        GenerationQdrantCollection(configuration, "papers", runtime.http),
        DiscoverySettings(),
        collection_id=collection_id,
    )


async def _build_discovery_service(
    settings: Settings, runtime: Any, stack: AsyncExitStack
) -> DiscoveryService | None:
    """Build discovery when its key and published-generation config are available."""
    if (
        settings.openalex_api_key is None
        or not settings.generation_configuration.is_file()
    ):
        return None

    from research_platform.config import DiscoverySettings
    from research_platform.discovery.online import OnlineDiscovery, SpendLedger
    from research_platform.ingestion.catalog import CatalogRepository
    from research_platform.ingestion.generation_index import (
        GenerationIndexConfiguration,
        GenerationQdrantCollection,
    )
    from research_platform.ingestion.openalex import OPENALEX_API_BASE, OpenAlexClient

    raw_configuration = json.loads(
        settings.generation_configuration.read_text(encoding="utf-8")
    )
    if not isinstance(raw_configuration, dict):
        raise RuntimeError("generation index configuration must be an object")
    configuration = GenerationIndexConfiguration.from_dict(raw_configuration)
    discovery_embedder = await _build_discovery_embedder(
        runtime.embedder, runtime.pool, configuration
    )
    discovery_settings = DiscoverySettings()
    discovery_configuration = api_discovery_config(discovery_settings)
    openalex_http = await stack.enter_async_context(
        httpx.AsyncClient(
            base_url=OPENALEX_API_BASE,
            timeout=httpx.Timeout(15.0),
        )
    )
    openalex = OpenAlexClient(
        discovery_configuration,
        settings.openalex_api_key,
        openalex_http,
    )
    return OnlineDiscovery(
        openalex=openalex,
        catalog=CatalogRepository(runtime.pool),
        papers=GenerationQdrantCollection(configuration, "papers", runtime.http),
        embedder=discovery_embedder,
        configuration=configuration,
        ledger=SpendLedger(runtime.pool),
        settings=discovery_settings,
    )
