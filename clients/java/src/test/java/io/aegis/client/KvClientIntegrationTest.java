package io.aegis.client;

import io.aegis.client.kv.WatchHandle;
import io.aegis.client.support.KvServerFixture;
import io.aegis.kv.proto.KvEvent;
import io.aegis.kv.proto.KvEventType;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * End-to-end test of the Java client against a real 3-node K-V service.
 */
@Tag("integration")
class KvClientIntegrationTest {

    private KvServerFixture servers;

    @AfterEach
    void tearDown() {
        if (servers != null) {
            servers.close();
        }
    }

    @Test
    void putGetRoundTrip(@TempDir Path tmp) throws Exception {
        servers = KvServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(servers.endpoints().toArray(String[]::new))
                .build()) {

            client.kv().put("/cfg/foo", "bar".getBytes(StandardCharsets.UTF_8));

            final var entry = client.kv().get("/cfg/foo").orElseThrow();
            assertThat(entry.getValue().toStringUtf8()).isEqualTo("bar");
            assertThat(entry.getVersion()).isEqualTo(1);
            assertThat(entry.getModRevision()).isGreaterThan(0);
        }
    }

    @Test
    void historyReturnsAllVersionsNewestFirst(@TempDir Path tmp) throws Exception {
        servers = KvServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(servers.endpoints().toArray(String[]::new))
                .build()) {

            client.kv().put("/k", "v1".getBytes());
            client.kv().put("/k", "v2".getBytes());
            client.kv().put("/k", "v3".getBytes());

            final var hist = client.kv().history("/k", 0);
            assertThat(hist.getEntriesList())
                    .extracting(e -> e.getValue().toStringUtf8())
                    .containsExactly("v3", "v2", "v1");
        }
    }

    @Test
    void rangeReturnsPrefixMatches(@TempDir Path tmp) throws Exception {
        servers = KvServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(servers.endpoints().toArray(String[]::new))
                .build()) {

            client.kv().put("/svc/a", "1".getBytes());
            client.kv().put("/svc/b", "2".getBytes());
            client.kv().put("/other/c", "3".getBytes());

            final var range = client.kv().range("/svc/", 0, false);
            assertThat(range.getEntriesList())
                    .extracting(e -> e.getKey())
                    .containsExactlyInAnyOrder("/svc/a", "/svc/b");
        }
    }

    @Test
    void deleteReturnsTrueAndSubsequentGetIsAbsent(@TempDir Path tmp) throws Exception {
        servers = KvServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(servers.endpoints().toArray(String[]::new))
                .build()) {

            client.kv().put("/k", "v".getBytes());
            assertThat(client.kv().delete("/k")).isTrue();

            final var got = client.kv().get("/k").orElseThrow();
            assertThat(got.getDeleted()).isTrue();
        }
    }

    @Test
    void watchReceivesEventsFromAllReplicas(@TempDir Path tmp) throws Exception {
        servers = KvServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(servers.endpoints().toArray(String[]::new))
                .build()) {

            final List<KvEvent> events = new ArrayList<>();
            try (WatchHandle ignored = client.kv().watch("/w/",
                    e -> {
                        synchronized (events) {
                            events.add(e);
                        }
                    },
                    err -> { /* ignored for test */ })) {

                client.kv().put("/w/a", "1".getBytes());
                client.kv().put("/w/b", "2".getBytes());
                client.kv().delete("/w/a");

                await().atMost(Duration.ofSeconds(5))
                        .untilAsserted(() -> {
                            synchronized (events) {
                                assertThat(events).hasSize(3);
                            }
                        });

                synchronized (events) {
                    assertThat(events).extracting(KvEvent::getType)
                            .containsExactly(KvEventType.PUT_EVENT,
                                    KvEventType.PUT_EVENT,
                                    KvEventType.DELETE_EVENT);
                }
            }
        }
    }

    @Test
    void resilientWatchSurvivesEndpointDeath(@TempDir Path tmp) throws Exception {
        servers = KvServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(servers.endpoints().toArray(String[]::new))
                .build()) {

            final List<KvEvent> events = new ArrayList<>();
            try (WatchHandle ignored = client.kv().resilientWatch("/r/", e -> {
                synchronized (events) {
                    events.add(e);
                }
            })) {

                client.kv().put("/r/before", "1".getBytes());
                await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> {
                    synchronized (events) {
                        assertThat(events).hasSize(1);
                    }
                });

                // Kill the endpoint our watch is bound to.
                servers.stopGrpcServer(0);

                // Subsequent put goes through a surviving endpoint thanks to the
                // pool's failover. The resilient watch should re-bind and pick up
                // the event from a different replica.
                client.kv().put("/r/after", "2".getBytes());

                await().atMost(Duration.ofSeconds(10)).untilAsserted(() -> {
                    synchronized (events) {
                        assertThat(events).extracting(e -> e.getEntry().getKey())
                                .contains("/r/before", "/r/after");
                    }
                });
            }
        }
    }

    @Test
    void clientFailsOverOnDeadEndpoint(@TempDir Path tmp) throws Exception {
        servers = KvServerFixture.start(3, tmp);

        try (AegisClient client = AegisClient.builder()
                .kvEndpoints(servers.endpoints().toArray(String[]::new))
                .build()) {

            client.kv().put("/k", "before".getBytes());

            servers.stopGrpcServer(0);

            client.kv().put("/k", "after".getBytes());
            assertThat(client.kv().get("/k").orElseThrow().getValue().toStringUtf8())
                    .isEqualTo("after");
        }
    }
}
