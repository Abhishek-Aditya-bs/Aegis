package io.aegis.locks.statemachine;

import io.aegis.locks.service.LockMetrics;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.RenewLeaseCmd;
import io.aegis.locks.proto.CreateSessionCmd;
import io.aegis.locks.proto.TickCmd;
import org.apache.ratis.server.protocol.TermIndex;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.junit.jupiter.api.Test;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * Smoke test confirming that the lease counter wiring lifts state-machine
 * apply events into Micrometer counters. Doesn't need a real Raft cluster —
 * the state machine speaks proto-bytes directly.
 */
class PrometheusMetricsSmokeTest {

    @Test
    void leaseRenewalsAndExpirationsBumpCounters() throws Exception {
        final var registry = new SimpleMeterRegistry();
        final var metrics = new LockMetrics(registry, "node-test");
        final var sm = new LockStateMachine();
        sm.setMetrics(metrics);

        // Create a session with a short TTL.
        apply(sm, 1, LockCommand.newBuilder()
                .setLeaderTimestampMs(1000)
                .setCreateSession(CreateSessionCmd.newBuilder()
                        .setSessionId("s1").setTtlMs(500).build())
                .build());

        // Renew it twice — bumps renewals_total to 2.
        apply(sm, 2, LockCommand.newBuilder()
                .setLeaderTimestampMs(1100)
                .setRenewLease(RenewLeaseCmd.newBuilder().setSessionId("s1").build())
                .build());
        apply(sm, 3, LockCommand.newBuilder()
                .setLeaderTimestampMs(1200)
                .setRenewLease(RenewLeaseCmd.newBuilder().setSessionId("s1").build())
                .build());

        // Tick past the expiry — bumps expirations_total by 1.
        apply(sm, 4, LockCommand.newBuilder()
                .setLeaderTimestampMs(5000)
                .setTick(TickCmd.getDefaultInstance())
                .build());

        final var renewals = registry.find("aegis.lease.renewals")
                .tag("node", "node-test").counter();
        final var expirations = registry.find("aegis.lease.expirations")
                .tag("node", "node-test").counter();

        assertThat(renewals).isNotNull();
        assertThat(renewals.count()).isEqualTo(2.0);
        assertThat(expirations).isNotNull();
        assertThat(expirations.count()).isEqualTo(1.0);
    }

    private void apply(LockStateMachine sm, long index, LockCommand cmd) {
        sm.apply(TermIndex.valueOf(1, index),
                ByteString.copyFrom(cmd.toByteArray()));
    }
}
