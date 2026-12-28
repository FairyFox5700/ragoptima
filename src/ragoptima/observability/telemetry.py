"""OpenTelemetry traces and metrics.

* Without configuration everything is a no-op (the OTel API's default providers), so the
  local/sync path has zero overhead and no mandatory exporter.
* :meth:`Telemetry.configure` builds *private* tracer/meter providers (OTLP/HTTP when an
  endpoint is set, console when requested, or caller-supplied exporters/readers for tests), so
  tests never fight over the process-global provider.
* Metric names are stable and documented in ``docs/CONFIGURATION_GUIDE.md``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from opentelemetry import metrics, trace
from opentelemetry.metrics import Meter, MeterProvider
from opentelemetry.trace import Span, Status, StatusCode, Tracer, TracerProvider

from ragoptima import __version__
from ragoptima.settings import PlatformSettings

log = logging.getLogger("ragoptima.telemetry")


class Telemetry:
    def __init__(self, tracer_provider: TracerProvider | None = None,
                 meter_provider: MeterProvider | None = None) -> None:
        self.tracer_provider = tracer_provider
        self.meter_provider = meter_provider
        self.tracer: Tracer = (tracer_provider or trace.get_tracer_provider()).get_tracer(
            "ragoptima", __version__)
        self.meter: Meter = (meter_provider or metrics.get_meter_provider()).get_meter(
            "ragoptima", __version__)
        m = self.meter
        self.jobs_submitted = m.create_counter(
            "ragoptima.jobs.submitted", description="Background jobs accepted")
        self.jobs_finished = m.create_counter(
            "ragoptima.jobs.finished", description="Jobs that reached a stop state (label: status)")
        self.job_retries = m.create_counter(
            "ragoptima.jobs.retries", description="Job attempts re-queued after a transient error")
        self.job_recoveries = m.create_counter(
            "ragoptima.jobs.recovered", description="Jobs recovered after a lost lease")
        self.trials = m.create_counter(
            "ragoptima.trials.completed", description="Optimization trials finished (label: state)")
        self.job_duration = m.create_histogram(
            "ragoptima.job.duration", unit="s", description="Wall time of one job attempt")
        self.http_requests = m.create_counter(
            "ragoptima.http.requests", description="HTTP requests (labels: method, route, status)")
        self.http_duration = m.create_histogram(
            "ragoptima.http.duration", unit="s", description="HTTP request latency")
        self.rate_limited = m.create_counter(
            "ragoptima.http.rate_limited", description="Requests rejected with 429")
        self.auth_failures = m.create_counter(
            "ragoptima.auth.failures", description="Rejected credentials / forbidden actions")

    @contextmanager
    def span(self, name: str, **attributes: Any) -> Iterator[Span]:
        with self.tracer.start_as_current_span(name, attributes={
                k: v for k, v in attributes.items() if v is not None}) as sp:
            try:
                yield sp
            except Exception as e:
                sp.record_exception(e)
                sp.set_status(Status(StatusCode.ERROR, str(e)[:200]))
                raise

    @classmethod
    def configure(cls, settings: PlatformSettings, span_exporters: Sequence[Any] = (),
                  metric_readers: Sequence[Any] = ()) -> Telemetry:
        """Build SDK providers. ``span_exporters``/``metric_readers`` extend the configured
        ones (used by tests with in-memory exporters)."""
        from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider
        from opentelemetry.sdk.trace.export import (
            BatchSpanProcessor,
            ConsoleSpanExporter,
            SimpleSpanProcessor,
        )

        resource = Resource.create({"service.name": settings.otel_service_name,
                                    "service.version": __version__})
        tp = SdkTracerProvider(resource=resource)
        readers = list(metric_readers)
        endpoint = settings.otel_exporter_otlp_endpoint
        if endpoint:
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader

            base = endpoint.rstrip("/")
            tp.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{base}/v1/traces")))
            readers.append(PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=f"{base}/v1/metrics")))
        if settings.otel_console_exporter:
            tp.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
        for exp in span_exporters:
            tp.add_span_processor(SimpleSpanProcessor(exp))
        mp = SdkMeterProvider(resource=resource, metric_readers=readers)
        return cls(tp, mp)

    def instrument_fastapi(self, app: Any) -> bool:
        """Server spans per request via the official instrumentation (if installed)."""
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        except ImportError:  # pragma: no cover - optional extra
            log.warning("opentelemetry-instrumentation-fastapi not installed; HTTP spans disabled")
            return False
        FastAPIInstrumentor.instrument_app(
            app, tracer_provider=self.tracer_provider, meter_provider=self.meter_provider,
            excluded_urls="health/live,health/ready,/health,metrics")
        return True

    def shutdown(self) -> None:
        for p in (self.tracer_provider, self.meter_provider):
            fn = getattr(p, "shutdown", None)
            if fn:
                fn()


_current: Telemetry | None = None


def get_telemetry() -> Telemetry:
    global _current
    if _current is None:
        _current = Telemetry()
    return _current


def set_telemetry(t: Telemetry | None) -> None:
    global _current
    _current = t
