package io.aegis.core.telemetry;

import io.grpc.ForwardingServerCall;
import io.grpc.Metadata;
import io.grpc.ServerCall;
import io.grpc.ServerCallHandler;
import io.grpc.ServerInterceptor;
import io.grpc.Status;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Tags;
import io.micrometer.core.instrument.Timer;

import java.time.Duration;
import java.util.concurrent.TimeUnit;

/**
 * Records {@code aegis.client.request} as a Micrometer {@link Timer} with the
 * gRPC method name + outcome status as tags. Configures p50/p90/p99
 * percentiles so Prometheus exports them as quantile labels — the
 * {@code client_request_p99_ms} latency contract is satisfied by
 * {@code aegis_client_request_seconds{quantile="0.99",method="...",status="OK"}}.
 *
 * <p>Install on any {@code BindableService} server: see
 * {@code LockGrpcServer} / {@code KvGrpcServer}.</p>
 */
public class GrpcServerTimingInterceptor implements ServerInterceptor {

    private final MeterRegistry registry;
    private final String serviceTag;

    public GrpcServerTimingInterceptor(MeterRegistry registry, String serviceTag) {
        this.registry = registry;
        this.serviceTag = serviceTag;
    }

    @Override
    public <ReqT, RespT> ServerCall.Listener<ReqT> interceptCall(
            ServerCall<ReqT, RespT> call,
            Metadata headers,
            ServerCallHandler<ReqT, RespT> next) {

        final long startNanos = System.nanoTime();
        final String fullMethod = call.getMethodDescriptor().getFullMethodName();

        final ServerCall<ReqT, RespT> timed = new ForwardingServerCall.SimpleForwardingServerCall<>(call) {
            @Override
            public void close(Status status, Metadata trailers) {
                try {
                    final long durationNanos = System.nanoTime() - startNanos;
                    Timer.builder("aegis.client.request")
                            .description("gRPC request latency observed at the server")
                            .tags(Tags.of(
                                    "service", serviceTag,
                                    "method", fullMethod,
                                    "status", status.getCode().name()))
                            .publishPercentiles(0.5, 0.9, 0.99)
                            .publishPercentileHistogram(false)
                            .minimumExpectedValue(Duration.ofMillis(1))
                            .maximumExpectedValue(Duration.ofSeconds(10))
                            .register(registry)
                            .record(durationNanos, TimeUnit.NANOSECONDS);
                } finally {
                    super.close(status, trailers);
                }
            }
        };
        return next.startCall(timed, headers);
    }
}
