"""为Harness进程提供可选且有隐私边界的OpenTelemetry追踪。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased


@dataclass(frozen=True)
class TraceSettings:
    enabled: bool = False
    service_name: str = "agent-harness"
    endpoint: str = "http://127.0.0.1:4318/v1/traces"
    sample_ratio: float = 1.0
    exporter_timeout: float = 2.0

    @classmethod
    def from_env(cls) -> TraceSettings:
        raw = os.getenv("HARNESS_OTEL_ENABLED", "false").strip().lower()
        if raw not in {"true", "false", "1", "0"}:
            raise ValueError("HARNESS_OTEL_ENABLED必须为true或false")
        settings = cls(
            enabled=raw in {"true", "1"},
            service_name=os.getenv("HARNESS_OTEL_SERVICE_NAME", "agent-harness"),
            endpoint=os.getenv("HARNESS_OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:4318/v1/traces"),
            sample_ratio=float(os.getenv("HARNESS_OTEL_SAMPLE_RATIO", "1")),
            exporter_timeout=float(os.getenv("HARNESS_OTEL_EXPORTER_TIMEOUT", "2")),
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if not self.service_name.strip() or len(self.service_name) > 100:
            raise ValueError("OTel服务名无效")
        if not 0 <= self.sample_ratio <= 1:
            raise ValueError("OTel采样比例必须在0到1之间")
        if not 0 < self.exporter_timeout <= 30:
            raise ValueError("OTel导出超时必须在0到30秒之间")
        parsed = urlsplit(self.endpoint)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname or
                parsed.username or parsed.password or parsed.query or parsed.fragment or
                parsed.path != "/v1/traces" or
                (parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"})):
            raise ValueError("OTel端点必须是HTTPS或本地HTTP的/v1/traces地址")


class TraceHandle:
    def __init__(self, provider=None):
        self.provider = provider
        self.tracer = (provider or trace.NoOpTracerProvider()).get_tracer("agent_harness")

    def force_flush(self) -> bool:
        if self.provider is None:
            return True
        try:
            return bool(self.provider.force_flush(timeout_millis=3000))
        except Exception:
            return False

    def shutdown(self) -> None:
        if self.provider is not None:
            try:
                self.provider.shutdown()
            except Exception:
                pass


def open_tracing(settings: TraceSettings, *, exporter=None) -> TraceHandle:
    settings.validate()
    if not settings.enabled:
        return TraceHandle()
    provider = TracerProvider(
        resource=Resource.create({"service.name": settings.service_name}),
        sampler=ParentBased(TraceIdRatioBased(settings.sample_ratio)),
    )
    exporter = exporter or OTLPSpanExporter(endpoint=settings.endpoint, timeout=settings.exporter_timeout)
    provider.add_span_processor(BatchSpanProcessor(exporter))
    return TraceHandle(provider)
