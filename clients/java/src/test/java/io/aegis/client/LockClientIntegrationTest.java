package io.aegis.client;

import io.aegis.client.locks.LockHeldByOtherException;
import io.aegis.client.locks.ScopedLock;
import io.aegis.client.support.LockServerFixture;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.time.Duration;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.awaitility.Awaitility.await;

/**
 * End-to-end test: a 3-node Ratis cluster with three gRPC frontends, driven
 * through the Java {@link AegisClient}. Verifies scoped lock semantics,
 * contention, automatic lease renewal, and multi-endpoint failover.
 */
@Tag("integration")
class LockClientIntegrationTest {

    private LockServerFixture servers;

    @AfterEach
    void tearDown() {
        if (servers != null) {
            servers.close();
        }
    }

    @Test
    void scopedLockAcquireAndAutoRelease(@TempDir Path tmp) throws Exception {
        servers = LockServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .lockEndpoints(servers.endpoints().toArray(String[]::new))
                .sessionTtl(Duration.ofSeconds(15))
                .renewInterval(Duration.ofSeconds(1))
                .build()) {

            try (ScopedLock lock = client.locks().acquire("/db/leader")) {
                assertThat(lock.name()).isEqualTo("/db/leader");
                assertThat(lock.fencingToken()).isGreaterThan(0);
                assertThat(lock.isClosed()).isFalse();
            }

            // After scope exit, lock is releasable by another acquire.
            try (ScopedLock again = client.locks().acquire("/db/leader")) {
                assertThat(again.fencingToken()).isGreaterThan(0);
            }
        }
    }

    @Test
    void contendingClientGetsLockHeldByOther(@TempDir Path tmp) throws Exception {
        servers = LockServerFixture.start(3, tmp);
        final String[] eps = servers.endpoints().toArray(String[]::new);

        try (AegisClient holder = AegisClient.builder().lockEndpoints(eps).build();
             AegisClient contender = AegisClient.builder().lockEndpoints(eps).build()) {

            try (ScopedLock held = holder.locks().acquire("/contended")) {
                assertThat(held.fencingToken()).isGreaterThan(0);
                assertThatThrownBy(() -> contender.locks().acquire("/contended"))
                        .isInstanceOf(LockHeldByOtherException.class);
            }

            // After the holder releases, the contender can acquire.
            try (ScopedLock after = contender.locks().acquire("/contended")) {
                assertThat(after.fencingToken()).isGreaterThan(0);
            }
        }
    }

    @Test
    void leaseRenewalKeepsLockAliveBeyondTtl(@TempDir Path tmp) throws Exception {
        servers = LockServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .lockEndpoints(servers.endpoints().toArray(String[]::new))
                // Short TTL with even shorter renew cadence — without renewal this
                // lock would expire in 2s.
                .sessionTtl(Duration.ofSeconds(2))
                .renewInterval(Duration.ofMillis(500))
                .build()) {

            try (ScopedLock lock = client.locks().acquire("/long-running")) {
                final long token = lock.fencingToken();
                // Hold past TTL. If renewal didn't fire, the lease ticker on the
                // server would reap it and another client could acquire.
                Thread.sleep(4_000);

                try (AegisClient probe = AegisClient.builder()
                        .lockEndpoints(servers.endpoints().toArray(String[]::new))
                        .build()) {
                    assertThatThrownBy(() -> probe.locks().acquire("/long-running"))
                            .isInstanceOf(LockHeldByOtherException.class)
                            .matches(e -> ((LockHeldByOtherException) e).fencingToken() == token);
                }
            }
        }
    }

    @Test
    void clientFailsOverWhenItsEndpointDies(@TempDir Path tmp) throws Exception {
        servers = LockServerFixture.start(3, tmp);
        final String[] eps = servers.endpoints().toArray(String[]::new);

        try (AegisClient client = AegisClient.builder()
                .lockEndpoints(eps)
                .sessionTtl(Duration.ofSeconds(15))
                .renewInterval(Duration.ofMillis(500))
                .build()) {

            try (ScopedLock first = client.locks().acquire("/before-failover")) {
                assertThat(first.fencingToken()).isGreaterThan(0);
            }

            // Kill the gRPC server the client is currently bound to (cursor=0).
            servers.stopGrpcServer(0);

            // Next acquire should succeed against a surviving endpoint.
            try (ScopedLock second = client.locks().acquire("/after-failover")) {
                assertThat(second.fencingToken()).isGreaterThan(0);
            }
        }
    }

    @Test
    void closingClientReleasesAllHeldLocks(@TempDir Path tmp) throws Exception {
        servers = LockServerFixture.start(3, tmp);
        final String[] eps = servers.endpoints().toArray(String[]::new);

        final String sessionId;
        try (AegisClient outer = AegisClient.builder()
                .lockEndpoints(eps)
                .build()) {
            // Acquire but don't close the scoped lock; closing the client must
            // close the session, which releases the lock server-side.
            outer.locks().acquire("/auto-released");
            sessionId = outer.locks().currentSessionId();
            assertThat(sessionId).isNotNull();
        }

        // After client close, another client can acquire the same name.
        try (AegisClient probe = AegisClient.builder()
                .lockEndpoints(eps)
                .build()) {
            // Server may take one tick to process the close; wait briefly.
            await().atMost(Duration.ofSeconds(5))
                    .pollInterval(Duration.ofMillis(200))
                    .untilAsserted(() -> {
                        try (ScopedLock l = probe.locks().acquire("/auto-released")) {
                            assertThat(l.fencingToken()).isGreaterThan(0);
                        }
                    });
        }
    }
}
