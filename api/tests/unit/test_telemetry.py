"""Unit tests for src.core.telemetry.

Pure stdlib + opentelemetry assertions: no DB, cache, or network. The
module under test imports nothing from src, so these also run outside the
Docker stack.

The global tracer provider can only be set once per process, so a single
module-scoped provider is installed and each test attaches its own
in-memory exporter to it. Spans fan out to every attached processor, so
tests stay independent in any order.
"""

import pytest

pytest.importorskip("opentelemetry")

from src.core import telemetry
from src.core.telemetry import (
    extract_context,
    inject_traceparent,
    is_enabled,
    run_span,
)

from src.core.telemetry_sdk import ScrubbingSpanExporter

_provider = None


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid")
    yield


@pytest.fixture(autouse=True)
def _provider_installed():
    """Every test needs a real provider: without one the global tracer is a
    proxy that reports invalid span contexts, so inject/extract no-op."""
    _ensure_provider()
    yield


def _ensure_provider():
    from opentelemetry.trace import set_tracer_provider

    global _provider
    if _provider is None:
        from opentelemetry.sdk.trace import TracerProvider

        _provider = TracerProvider()
        try:
            set_tracer_provider(_provider)
        except Exception:  # noqa: BLE001 — another test module already set one
            from opentelemetry import trace as trace_api

            _provider = trace_api.get_tracer_provider()  # type: ignore[assignment]
    return _provider


def _capture():
    """Attach a fresh in-memory exporter to the shared provider."""
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    exporter = InMemorySpanExporter()
    _ensure_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


def _tracer():
    from opentelemetry import trace

    return trace.get_tracer(__name__)


def test_disabled_by_default(monkeypatch):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert not is_enabled()
    # Helpers are safe no-ops when disabled.
    message: dict = {}
    inject_traceparent(message)
    assert message == {}
    assert extract_context(message) is None
    assert extract_context(None) is None
    assert extract_context({"other": 1}) is None


def test_inject_extract_round_trip():
    message: dict = {}
    with _tracer().start_as_current_span("parent"):
        inject_traceparent(message)
    assert "traceparent" in message
    assert extract_context(message) is not None


def test_run_span_records_handler_and_links_parent():
    exporter = _capture()
    message: dict = {}
    with _tracer().start_as_current_span("parent"):
        inject_traceparent(message)
    with run_span(handler="workflow.execute", run_id="run-1", message=message):
        pass
    spans = {s.name: s for s in exporter.get_finished_spans()}
    child = spans["run.workflow.execute"]
    assert child.attributes["bifrost.handler"] == "workflow.execute"
    assert child.attributes["bifrost.execution.id"] == "run-1"
    assert child.parent is not None
    assert child.parent.is_remote


def test_run_span_marks_error_without_user_data():
    from opentelemetry.trace import StatusCode

    exporter = _capture()
    raised: str | None = None
    try:
        with run_span(handler="agent.run", run_id="run-2", message={}):
            raise ValueError("user secret detail")
    except ValueError as exc:
        raised = str(exc)
    assert raised == "user secret detail"

    span = exporter.get_finished_spans()[-1]
    assert span.name == "run.agent.run"
    assert span.status.status_code == StatusCode.ERROR
    # Only the exception type is recorded: never message, never stack frames.
    assert span.status.description == "ValueError"
    assert "user secret detail" not in str(span.status)
    assert not span.events, "no exception event may be recorded"


def test_no_network_when_disabled(monkeypatch):
    """init_telemetry refuses to configure anything without an endpoint."""
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    assert telemetry.init_telemetry() is False


def test_export_scrubs_content_attributes_and_exceptions():
    from opentelemetry.trace import SpanKind, Status, StatusCode

    inner = _capture_inner()
    tracer = _tracer()
    with tracer.start_as_current_span(
        "auto", kind=SpanKind.CLIENT, record_exception=False
    ) as span:
        span.set_attribute("http.target", "/api/files/read?token=secret&x=1")
        span.set_attribute("url.full", "https://host/api/files/read?token=secret")
        span.set_attribute("url.query", "token=secret")
        span.set_attribute("url.path", "/api/files/read")
        span.set_attribute("http.route", "/api/files/{path:path}")
        span.set_attribute("http.request.header.authorization", "Bearer secret")
        span.set_attribute("http.response.header.set_cookie", "session=secret")
        span.set_attribute("http.method", "GET")
        span.set_attribute("db.statement", "SELECT synthetic")
        span.set_attribute("db.query.text", "SELECT synthetic")
        span.set_attribute("db.query.parameter", "synthetic")
        span.set_attribute("db.query.parameter.id", "synthetic")
        span.set_attribute("redis.search.query", "@name:synthetic")
        span.set_attribute("redis.search.xdoc_0.name", "synthetic")
        span.set_attribute("redis.create_index.fields", "synthetic")
        span.add_event(
            "exception",
            attributes={
                "exception.type": "ValueError",
                "exception.message": "user secret detail",
                "exception.stacktrace": "frame...",
            },
        )
        span.set_status(Status(StatusCode.ERROR, "ValueError: user secret detail"))
    ScrubbingSpanExporter(inner).export([span])
    (exported,) = inner.get_finished_spans()
    attrs = dict(exported.attributes)
    assert attrs == {"http.route": "/api/files/{path:path}", "http.method": "GET"}
    # No span events survive export, exception or otherwise.
    assert list(exported.events) == []
    assert exported.status.status_code == StatusCode.ERROR
    assert not exported.status.description


def test_export_keeps_type_only_error_status():
    from opentelemetry.trace import Status, StatusCode

    inner = _capture_inner()
    with _tracer().start_as_current_span("manual", record_exception=False) as span:
        span.set_status(Status(StatusCode.ERROR, "RuntimeError"))
    ScrubbingSpanExporter(inner).export([span])
    (exported,) = inner.get_finished_spans()
    assert exported.status.description == "RuntimeError"


def _capture_inner():
    """A standalone exporter used only as the scrubber's downstream sink."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
        InMemorySpanExporter,
    )

    return InMemorySpanExporter()


def test_sampler_env_is_honoured(monkeypatch):
    """OTEL_TRACES_SAMPLER/ARG actually reach the provider (design decision 6)."""
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace.sampling import (
        ALWAYS_OFF,
        ParentBased,
        TraceIdRatioBased,
    )

    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "always_off")
    assert telemetry._sampler() is ALWAYS_OFF

    monkeypatch.delenv("OTEL_TRACES_SAMPLER")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "parentbased_traceidratio")
    monkeypatch.setenv("OTEL_TRACES_SAMPLER_ARG", "0.25")
    sampler = telemetry._sampler()
    assert isinstance(sampler, ParentBased)
    assert isinstance(sampler._root, TraceIdRatioBased)
    # The argument must actually reach the sampler, not just its type.
    assert getattr(sampler._root, "_rate", None) == 0.25

    # Unknown values fall back instead of failing.
    monkeypatch.setenv("OTEL_TRACES_SAMPLER", "not-a-sampler")
    assert isinstance(telemetry._sampler(), ParentBased)


def test_baggage_never_crosses_the_queue():
    """Only W3C trace context is propagated; baggage is not (design decision 5)."""
    from opentelemetry import baggage

    from opentelemetry.context import attach, detach

    message: dict = {}
    with _tracer().start_as_current_span("parent"):
        token = attach(baggage.set_baggage("tenant_secret", "must-not-travel"))
        try:
            inject_traceparent(message)
        finally:
            detach(token)
    assert "traceparent" in message
    assert "baggage" not in message

    # An incoming baggage header is ignored on extract.
    ctx = extract_context(
        {
            "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
            "baggage": "tenant_secret=must-not-travel",
        }
    )
    assert ctx is not None
    assert baggage.get_baggage("tenant_secret", ctx) is None


def test_run_span_carries_contract_attributes():
    """Names match the infra observability contract (see bifrost-infra)."""
    exporter = _capture()
    with run_span(
        handler="workflow.execute",
        run_id="exec-1",
        message={},
        workflow_id="wf-1",
        queue_wait_s=1.23456,
    ):
        pass
    span = exporter.get_finished_spans()[-1]
    assert span.attributes["bifrost.execution.id"] == "exec-1"
    assert span.attributes["bifrost.workflow.id"] == "wf-1"
    assert span.attributes["bifrost.queue.wait_s"] == 1.235
    assert "bifrost.run.id" not in span.attributes


def test_dispatch_duration_uses_second_scale_buckets(monkeypatch):
    """A 0.2 s dispatch lands in (0.1, 0.25], not the SDK default's (0, 5]."""
    from types import SimpleNamespace

    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader], shutdown_on_exit=False)
    monkeypatch.setattr(telemetry.metrics, "get_meter", provider.get_meter)
    for name in ("_meter", "_run_started", "_run_duration", "_run_failed"):
        monkeypatch.setattr(telemetry, name, None)
    clock = iter((10.0, 10.2))
    monkeypatch.setattr(
        telemetry, "time", SimpleNamespace(monotonic=lambda: next(clock))
    )

    try:
        with run_span(handler="workflow.execute", run_id="exec-1", message={}):
            pass
        metrics_data = reader.get_metrics_data()
    finally:
        provider.shutdown()

    (histogram,) = [
        metric
        for resource in metrics_data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "bifrost.dispatch.duration"
    ]
    (point,) = histogram.data.data_points
    assert tuple(point.explicit_bounds) == telemetry.DISPATCH_DURATION_BUCKETS_S
    upper = telemetry.DISPATCH_DURATION_BUCKETS_S.index(0.25)
    assert point.bucket_counts[upper] == 1 and sum(point.bucket_counts) == 1


def test_health_exclusions_match_the_url_the_instrumentor_builds():
    """ASGI matches excluded_urls against scheme://host/path, not the path."""
    import re

    patterns = telemetry._DEFAULT_EXCLUDED_URLS.split(",")
    compiled = [re.compile(p) for p in patterns]

    def excluded(url: str) -> bool:
        return any(p.search(url) for p in compiled)

    base = "http://api:8000"
    assert excluded(f"{base}/health")
    assert excluded(f"{base}/health/ready")
    assert excluded(f"{base}/ready")
    # Must not over-match a real route that merely starts with the prefix.
    assert not excluded(f"{base}/healthz-report")
    assert not excluded(f"{base}/api/health")


async def test_request_span_follows_traceparent_not_a_leaked_context(monkeypatch):
    """One server span per request, parented by the caller's traceparent.

    A span left current by an earlier request on the same connection must
    not adopt the next request (cpython#140947), and the per-message
    send/receive spans are not emitted.
    """
    import httpx
    from fastapi import FastAPI
    from opentelemetry.trace import SpanKind

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    exporter = _capture()
    app = FastAPI()

    @app.get("/api/thing")
    async def thing():
        return {"ok": True}

    assert telemetry.instrument_fastapi_app(app)
    with _tracer().start_as_current_span("caller") as caller:
        message: dict = {}
        inject_traceparent(message)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        with _tracer().start_as_current_span("leaked"):
            response = await client.get(
                "/api/thing", headers={"traceparent": message["traceparent"]}
            )
    assert response.status_code == 200

    request_spans = [
        s for s in exporter.get_finished_spans() if s.name.startswith("GET /api/thing")
    ]
    (server,) = request_spans
    assert server.kind is SpanKind.SERVER
    assert server.parent is not None
    assert server.parent.span_id == caller.get_span_context().span_id


async def test_request_span_reset_preserves_http_suppression(monkeypatch):
    import httpx
    from fastapi import FastAPI
    from opentelemetry import trace
    from opentelemetry.instrumentation.utils import suppress_http_instrumentation

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    exporter = _capture()
    app = FastAPI()

    @app.get("/api/thing")
    async def thing():
        return {"span_is_valid": trace.get_current_span().get_span_context().is_valid}

    assert telemetry.instrument_fastapi_app(app)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        with _tracer().start_as_current_span("leaked") as leaked:
            with suppress_http_instrumentation():
                response = await client.get("/api/thing")
            assert trace.get_current_span() is leaked

    assert response.status_code == 200
    assert response.json() == {"span_is_valid": False}
    assert [span.name for span in exporter.get_finished_spans()] == ["leaked"]


async def test_unrouted_request_span_names_its_path_by_route_literals(monkeypatch):
    """A request no route matched is attributable without exporting its path.

    Segments that are literals of a registered route are kept; any other
    segment, and the query string, never reach the exported span. A routed
    request keeps only its template.
    """
    import httpx
    from fastapi import FastAPI

    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector:4318")
    exporter = _capture()
    app = FastAPI()

    @app.post("/api/jobs/{job_id}/cancel")
    async def cancel(job_id: str):
        return {"ok": True}

    @app.post("/api/auth/device/code")
    async def device_code():
        return {"ok": True}

    assert telemetry.instrument_fastapi_app(app)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api") as client:
        unrouted = await client.post("/api/device/jobs/s3cr3t-claim?token=s3cr3t")
        routed = await client.post("/api/jobs/s3cr3t-job/cancel")
    assert (unrouted.status_code, routed.status_code) == (404, 200)

    inner = _capture_inner()
    ScrubbingSpanExporter(inner).export(exporter.get_finished_spans())
    spans = {span.name: dict(span.attributes) for span in inner.get_finished_spans()}
    assert spans["POST"][telemetry.UNROUTED_PATH_ATTRIBUTE] == "/api/device/jobs/*"
    routed_span = spans["POST /api/jobs/{job_id}/cancel"]
    assert telemetry.UNROUTED_PATH_ATTRIBUTE not in routed_span
    assert "s3cr3t" not in repr(spans)


def test_http_server_duration_buckets_reach_past_ten_seconds():
    """The instrumented route's histogram uses the extended boundaries."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader

    reader = InMemoryMetricReader()
    provider = MeterProvider(
        metric_readers=[reader],
        views=telemetry.metric_views(),
        shutdown_on_exit=False,
    )
    app = FastAPI()

    @app.get("/ping")
    def ping() -> dict[str, bool]:
        return {"ok": True}

    FastAPIInstrumentor.instrument_app(app, meter_provider=provider)
    try:
        assert TestClient(app).get("/ping").status_code == 200
        metrics_data = reader.get_metrics_data()
    finally:
        FastAPIInstrumentor.uninstrument_app(app)
        provider.shutdown()

    (histogram,) = [
        metric
        for resource in metrics_data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "http.server.duration"
    ]
    (point,) = histogram.data.data_points
    assert tuple(point.explicit_bounds) == telemetry.HTTP_SERVER_DURATION_BUCKETS_MS
    assert point.explicit_bounds[-1] > 10_000
