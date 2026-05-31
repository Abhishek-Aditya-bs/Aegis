package io.aegis.core.telemetry;

import io.aegis.core.raft.RaftClient;
import io.aegis.core.statemachine.CounterStateMachine;
import io.aegis.core.testing.MiniRatisCluster;
import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.stream.Collectors;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * End-to-end test: drives a real 3-node Ratis cluster, attaches RaftMetrics
 * to the leader, verifies that gauges populate and at least one event of each
 * core type fires.
 */
@Tag("integration")
class RaftMetricsTest {

    private MiniRatisCluster cluster;

    @AfterEach
    void tearDown() throws Exception {
        if (cluster != null) {
            cluster.close();
            Thread.sleep(500);
        }
    }

    @Test
    void gaugesPopulateAndEventsFire(@TempDir Path tmp) throws Exception {
        cluster = MiniRatisCluster.start(3, tmp, CounterStateMachine::new);
        final var leaderHolder = cluster.awaitLeader(Duration.ofSeconds(10));

        final SimpleMeterRegistry registry = new SimpleMeterRegistry();
        final List<RaftEvent> events = new ArrayList<>();
        try (RaftMetrics metrics = new RaftMetrics(
                leaderHolder, registry,
                List.<RaftEventListener>of(events::add),
                Duration.ofMillis(100))) {
            metrics.start();

            // Drive some replication so commit_index advances.
            try (RaftClient client = cluster.newClient()) {
                for (int i = 0; i < 5; i++) {
                    client.submit(CounterStateMachine.encodeLong(1L));
                }
            }

            // Gauges populate.
            await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> {
                final var gauges = registry.find("aegis.raft.term").gauges();
                assertThat(gauges).isNotEmpty();
                assertThat(gauges.iterator().next().value()).isGreaterThan(0);
            });

            await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> {
                final var leader = registry.find("aegis.raft.is_leader").gauge();
                assertThat(leader).isNotNull();
                assertThat(leader.value()).isEqualTo(1.0);
            });

            await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> {
                final var commit = registry.find("aegis.raft.commit_index").gauge();
                assertThat(commit).isNotNull();
                assertThat(commit.value()).isGreaterThan(0);
            });

            // Per-follower lag gauges register once the leader sees its peers.
            await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> {
                final var lagGauges = registry.find("aegis.raft.log_lag").gauges();
                assertThat(lagGauges).hasSizeGreaterThanOrEqualTo(2);
            });

            // We should see at least a term-change event and a leader-change event.
            await().atMost(Duration.ofSeconds(5)).untilAsserted(() -> {
                final Map<String, Long> seen = events.stream()
                        .collect(Collectors.groupingBy(RaftEvent::typeTag,
                                ConcurrentHashMap::new,
                                Collectors.counting()));
                assertThat(seen).containsKeys("leader_changed", "term_changed");
                assertThat(seen.get("log_lag_sampled")).isGreaterThan(0);
            });
        }
    }

    @Test
    void emitSnapshotInstalledRoutesThroughListeners(@TempDir Path tmp) throws Exception {
        cluster = MiniRatisCluster.start(3, tmp, CounterStateMachine::new);
        cluster.awaitLeader(Duration.ofSeconds(10));

        final SimpleMeterRegistry registry = new SimpleMeterRegistry();
        final List<RaftEvent> events = new ArrayList<>();
        try (RaftMetrics metrics = new RaftMetrics(
                cluster.peers().getFirst(), registry,
                List.<RaftEventListener>of(events::add),
                Duration.ofSeconds(5))) {
            metrics.start();
            metrics.emitSnapshotInstalled(7, 999, "CounterStateMachine");

            assertThat(events).anySatisfy(e -> {
                assertThat(e).isInstanceOf(RaftEvent.SnapshotInstalled.class);
                final var s = (RaftEvent.SnapshotInstalled) e;
                assertThat(s.index()).isEqualTo(999);
                assertThat(s.stateMachineClass()).isEqualTo("CounterStateMachine");
            });
        }
    }
}
