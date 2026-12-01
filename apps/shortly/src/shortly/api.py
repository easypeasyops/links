"""HTTP layer. Thin by design: parse, call the service, map results to status codes.

No business logic lives here, so the service stays testable without HTTP.
"""

import logging
import random
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from importlib.resources import files
from typing import Annotated

import anyio
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from opentelemetry.sdk.trace import TracerProvider
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest, start_http_server
from pydantic import AwareDatetime, BaseModel, Field, HttpUrl

from shortly.observability import Metrics, RequestContextMiddleware
from shortly.overload import ConcurrencyLimitMiddleware
from shortly.ratelimit import RateLimiter, client_key
from shortly.service import (
    CodeSpaceExhaustedError,
    LinkExpiredError,
    LinkNotFoundError,
    Shortener,
)
from shortly.store import StoreBusyError

MAX_TTL_SECONDS = 365 * 24 * 3600
UI_HTML = files("shortly").joinpath("ui.html").read_text(encoding="utf-8")
# The page builds every dynamic node with textContent, so inline script and style are the
# only things it needs; it may talk to its own origin only, and may not be framed.
UI_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
}
log = logging.getLogger("shortly.ratelimit")


class CreateLink(BaseModel):
    url: HttpUrl
    ttl_seconds: Annotated[int, Field(gt=0, le=MAX_TTL_SECONDS)] | None = None


class LinkOut(BaseModel):
    code: str
    short_url: str
    target: HttpUrl
    expires_at: AwareDatetime | None


def create_app(
    shortener: Shortener,
    *,
    base_url: str,
    metrics: Metrics | None = None,
    tracer_provider: TracerProvider | None = None,
    rate_limiter: RateLimiter | None = None,
    max_concurrent_requests: int = 0,
    fault_error_ratio: float = 0.0,
    serve_metrics: bool = True,
    on_shutdown: Callable[[], None] = lambda: None,
    rand: Callable[[], float] = random.random,
) -> FastAPI:
    """Build the app around an already-wired ``Shortener``.

    Taking dependencies as arguments (instead of reading globals or env vars here) is
    what lets tests build the app with an in-memory store, a fake clock, a private
    metrics registry, and an in-memory span exporter. ``rate_limiter=None``: no limit.
    ``serve_metrics=False``: no /metrics here (production serves it on its own port).
    ``max_concurrent_requests``: shed requests beyond this many in flight (0: no limit).
    ``fault_error_ratio``: drills only, see ``inject_fault`` below (0: off).
    """
    metrics = metrics or Metrics()
    if fault_error_ratio > 0:
        log.warning(
            "FAULT INJECTION IS ON: %.0f%% of creates and redirects will fail with 500",
            fault_error_ratio * 100,
            extra={"fault_error_ratio": fault_error_ratio},
        )

    def inject_fault() -> None:
        """Fail this request with a 500, for a ``fault_error_ratio`` share of requests.

        For drills only: it makes a release that is *ready but broken*, the failure a canary
        exists to catch (probes pass, so Kubernetes and Helm see a healthy rollout; users
        see errors). Called inside the handlers, so a failed request keeps its route
        template and counts against the SLO like any real 500.
        """
        if fault_error_ratio > 0 and rand() < fault_error_ratio:
            metrics.faults_injected.inc()
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "injected fault (drill)")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        on_shutdown()  # runs after uvicorn has drained in-flight requests
        if tracer_provider is not None:
            tracer_provider.shutdown()  # flush buffered spans before the process exits

    app = FastAPI(title="shortly", lifespan=lifespan)
    probe_limiter = anyio.CapacityLimiter(1)  # see readyz
    base = base_url.rstrip("/")

    # Saturated backend: fail fast and tell well-behaved clients when to come back,
    # rather than holding the request until it times out somewhere upstream.
    @app.exception_handler(StoreBusyError)
    def shed(_: Request, exc: StoreBusyError) -> JSONResponse:
        metrics.load_shed.labels(exc.reason).inc()
        return JSONResponse(
            {"detail": "overloaded, retry shortly"},
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            headers={"Retry-After": "1"},
        )

    # Probes are separate on purpose. Liveness: "is the process wedged?" — restarting
    # fixes that. Readiness: "can I take traffic?" — a DB blip should pull the pod out of
    # rotation, NOT restart it (restarting every pod during a DB outage makes it worse).
    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        # `async def`: answered on the event loop, never queued behind request work in the
        # threadpool. A sync handler here timed out under overload, kubelet restarted every
        # pod, and the outage fed itself (found by the CI autoscaling drill).
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> dict[str, str]:
        # The DB ping blocks, so it runs in a thread, but on its own one-thread limiter,
        # not the request threadpool: an overloaded pod still answers "can I reach the DB?"
        ready = await anyio.to_thread.run_sync(shortener.is_ready, limiter=probe_limiter)
        if not ready:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "not ready")
        return {"status": "ready"}

    if serve_metrics:  # local runs and tests; production: serve_metrics_on_port()

        @app.get("/metrics", include_in_schema=False)
        async def prometheus_metrics() -> Response:
            # On the event loop for the same reason as the probes: a scrape that queues
            # behind overloaded requests times out, leaving a gap exactly when needed.
            return Response(generate_latest(metrics.registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/", include_in_schema=False)
    async def ui() -> HTMLResponse:
        # A static page: async, so it never queues behind request work in the threadpool.
        return HTMLResponse(UI_HTML, headers=UI_HEADERS)

    @app.post(
        "/links",
        status_code=status.HTTP_201_CREATED,
        responses={429: {"description": "Too many links created; see Retry-After"}},
    )
    def create_link(body: CreateLink, request: Request) -> LinkOut:
        inject_fault()
        # Only creates are limited: they write a row that lives forever and can carry abuse
        # (masking phishing links). Redirects are cheap reads; flooding them is a DoS
        # problem for the edge, not something one pod can fix by counting.
        if rate_limiter is not None:
            key = client_key(request.client.host if request.client else None)
            decision = rate_limiter.hit(key)
            if not decision.allowed:
                metrics.rate_limited.inc()
                # The one place a client address is logged: refused requests only, so an
                # operator can tell one abuser from many users behind one NAT. Addresses are
                # personal data: keep log retention short.
                log.info("rate limited", extra={"client": key})
                raise HTTPException(
                    status.HTTP_429_TOO_MANY_REQUESTS,
                    "rate limit exceeded, retry later",
                    headers={"Retry-After": decision.retry_after_header},
                )
        ttl = timedelta(seconds=body.ttl_seconds) if body.ttl_seconds else None
        try:
            link = shortener.shorten(str(body.url), ttl=ttl)
        except CodeSpaceExhaustedError as exc:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "try again") from exc
        metrics.links_created.inc()
        return LinkOut(
            code=link.code,
            short_url=f"{base}/{link.code}",
            target=link.target,
            expires_at=link.expires_at,
        )

    # Sync `def` endpoints run in FastAPI's threadpool, so blocking DB calls don't stall
    # the event loop. (An `async def` here with a sync driver would.)
    @app.get("/{code}")
    def follow(code: str) -> RedirectResponse:
        inject_fault()
        try:
            target = shortener.resolve(code)
        except LinkNotFoundError as exc:
            metrics.resolutions.labels("not_found").inc()
            raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown link") from exc
        except LinkExpiredError as exc:
            metrics.resolutions.labels("expired").inc()
            raise HTTPException(status.HTTP_410_GONE, "link expired") from exc
        metrics.resolutions.labels("hit").inc()
        # 307, not 301: 301 is cached by browsers forever, so expiry and analytics break.
        return RedirectResponse(target, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    if tracer_provider is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(
            app,
            tracer_provider=tracer_provider,
            excluded_urls="healthz,readyz,metrics",  # probes would drown real traffic
            exclude_spans=["send", "receive"],  # per-ASGI-message spans: ~3x volume, no insight
        )
    # The OTel instrumentation wraps the entire middleware stack, so this middleware runs
    # *inside* the request span: its access log line carries the trace ID (verified in
    # tests/test_observability.py). It sees the final status, including unhandled 500s.
    # Inside RequestContextMiddleware (added after it, so it wraps this one): a shed request
    # still gets a request ID, an access log line and a 503 in the RED metrics, so it burns
    # the availability SLO like any other failure. It just costs ~1 ms instead of seconds.
    app.add_middleware(
        ConcurrencyLimitMiddleware,
        limit=max_concurrent_requests,
        on_shed=metrics.load_shed.labels("concurrency").inc,
        on_count=metrics.in_flight.set,
        routes=app.router.routes,
    )
    app.add_middleware(RequestContextMiddleware, metrics=metrics)
    return app


def serve_metrics_on_port(metrics: Metrics, port: int) -> Callable[[], None]:
    """Serve /metrics on its own port, in its own thread; returns the shutdown function.

    Separate from the app port so the public port carries no internal data, and so a
    NetworkPolicy can admit only Prometheus to it. Its own thread (prometheus_client's
    WSGI server) also means a scrape never waits behind request work.
    """
    server, thread = start_http_server(port, registry=metrics.registry)

    def stop() -> None:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    return stop


def create_app_from_env() -> FastAPI:
    """Production wiring. Run with: uvicorn --factory shortly.api:create_app_from_env"""
    # Imported here so tests of the HTTP layer never need a database driver configured.
    from shortly.db import make_engine, pool_in_use
    from shortly.observability import configure_logging, tracer_provider_from_env
    from shortly.pg_store import PostgresRateLimiter, PostgresStore
    from shortly.ratelimit import Limit
    from shortly.settings import Settings

    settings = Settings()  # fields come from the environment; fails fast if missing
    configure_logging(settings.log_level, json_output=settings.log_json)
    engine = make_engine(
        str(settings.database_url),
        pool_size=settings.db_pool_size,
        pool_timeout=settings.db_pool_timeout_seconds,
        statement_timeout_ms=settings.db_statement_timeout_ms,
        lock_timeout_ms=settings.db_lock_timeout_ms,
    )
    metrics = Metrics()
    metrics.db_pool_size.set(settings.db_pool_size)
    metrics.db_pool_in_use.set_function(pool_in_use(engine))
    provider = tracer_provider_from_env(settings.service_name)
    if provider is not None:
        from opentelemetry.instrumentation.psycopg import PsycopgInstrumentor

        # One span per query, as a child of the request span: "which query was slow?"
        # Instrumented at the *driver* (psycopg), not SQLAlchemy: the SQLAlchemy
        # instrumentation silently no-ops on SQLAlchemy 2.1, and the driver sees every
        # query regardless of what issued it. tests/test_postgres.py proves spans appear.
        PsycopgInstrumentor().instrument(tracer_provider=provider)

    limiter = None
    if settings.rate_limit_creates_per_minute > 0:
        limit = Limit(settings.rate_limit_creates_per_minute, settings.rate_limit_burst)
        limiter = PostgresRateLimiter(engine, limit)

    stop_metrics = (
        serve_metrics_on_port(metrics, settings.metrics_port) if settings.metrics_port else None
    )

    def shutdown() -> None:
        engine.dispose()  # close pooled connections cleanly
        if stop_metrics is not None:
            stop_metrics()

    return create_app(
        Shortener(PostgresStore(engine), on_collision=metrics.code_collisions.inc),
        base_url=settings.base_url,
        metrics=metrics,
        tracer_provider=provider,
        rate_limiter=limiter,
        max_concurrent_requests=settings.max_concurrent_requests,
        fault_error_ratio=settings.fault_error_ratio,
        serve_metrics=stop_metrics is None,
        on_shutdown=shutdown,
    )
