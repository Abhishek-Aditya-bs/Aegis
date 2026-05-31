package io.aegis.core.telemetry;

import io.grpc.ManagedChannel;
import io.grpc.Server;
import io.grpc.health.v1.HealthCheckRequest;
import io.grpc.health.v1.HealthCheckResponse;
import io.grpc.health.v1.HealthGrpc;
import io.grpc.inprocess.InProcessChannelBuilder;
import io.grpc.inprocess.InProcessServerBuilder;
import io.grpc.protobuf.services.HealthStatusManager;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.util.UUID;

import static org.assertj.core.api.Assertions.assertThat;

class GrpcServerTimingInterceptorTest {

    private Server server;
    private ManagedChannel channel;
    private MeterRegistry registry;

    @BeforeEach
    void setUp() throws Exception {
        registry = new SimpleMeterRegistry();
        final String name = "test-" + UUID.randomUUID();
        final HealthStatusManager health = new HealthStatusManager();
        server = InProcessServerBuilder.forName(name)
                .directExecutor()
                .addService(health.getHealthService())
                .intercept(new GrpcServerTimingInterceptor(registry, "test"))
                .build()
                .start();
        channel = InProcessChannelBuilder.forName(name).directExecutor().build();
    }

    @AfterEach
    void tearDown() {
        if (channel != null) channel.shutdownNow();
        if (server != null) server.shutdownNow();
    }

    @Test
    void recordsLatencyTaggedWithMethodAndOk() {
        final HealthCheckResponse resp = HealthGrpc.newBlockingStub(channel)
                .check(HealthCheckRequest.newBuilder().setService("").build());
        assertThat(resp).isNotNull();

        final var timer = registry.find("aegis.client.request")
                .tag("service", "test")
                .tag("method", "grpc.health.v1.Health/Check")
                .tag("status", "OK")
                .timer();
        assertThat(timer).isNotNull();
        assertThat(timer.count()).isEqualTo(1);
        assertThat(timer.totalTime(java.util.concurrent.TimeUnit.NANOSECONDS)).isPositive();
    }
}
