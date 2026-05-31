package io.aegis.core.raft;

import io.aegis.core.statemachine.CounterStateMachine;
import io.aegis.core.testing.MiniRatisCluster;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.time.Duration;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * Backs the headline M1 guarantee: <em>kill the leader and the surviving cluster
 * re-elects a new leader and keeps serving</em>.
 *
 * <p>Lives apart from {@link RaftClusterIntegrationTest} so the Surefire
 * {@code reuseForks=false} config gives this scenario a clean JVM — Ratis carries
 * enough background-thread state that mixing leader-kill with other Raft tests in
 * one JVM produces brittle elections.</p>
 *
 * <h2>Why this is deterministic (the old version was {@code @Disabled})</h2>
 * The previous incarnation ran <b>5</b> in-process Ratis servers with ultra-short
 * election timeouts (500ms/1000ms). In a single JVM, dozens of Ratis background
 * threads share the same pools; with five servers and a sub-second election window
 * the post-kill PRE_VOTE round routinely raced and re-election was non-deterministic.
 *
 * <p>This version removes both sources of flakiness:</p>
 * <ul>
 *   <li><b>3 nodes</b>, not 5 — far less in-process thread contention, and a single
 *       surviving follower only needs one peer's vote to reach the 2-of-3 quorum.</li>
 *   <li><b>Generous election timing</b> (1.5s–3s) so a survivor can comfortably win
 *       the election without racing heartbeat detection.</li>
 *   <li>We <b>await</b> a stable leader before killing, and then <b>poll</b> (up to a
 *       generous wall-clock bound) for a <i>distinct</i> new leader, rather than
 *       assuming a fixed re-election time.</li>
 * </ul>
 *
 * <p>The README/spec demo target is "re-election &lt; 10s" (across 5 separate JVMs in
 * docker-compose). This in-process test asserts the weaker but still meaningful bound
 * of &lt; 30s: its job is to <i>reliably prove re-election happens and is correct</i>,
 * not to benchmark the demo latency. In practice it completes in a few seconds.</p>
 */
@Tag("integration")
class LeaderFailoverTest {

    /**
     * Generous in-process election window. Wide enough that a single surviving
     * follower reliably wins the post-kill election without racing the shared
     * Ratis thread pools, but still small relative to the 30s assertion bound.
     */
    private static final Duration ELECTION_MIN = Duration.ofMillis(1500);
    private static final Duration ELECTION_MAX = Duration.ofSeconds(3);
    // Generous request timeout: the Ratis client retries LeaderNotReadyException
    // under one call id until this budget elapses, so the post-failover submit
    // rides out the new leader's brief not-ready window without us re-submitting.
    private static final Duration RPC_TIMEOUT = Duration.ofSeconds(10);

    /** Wall-clock bound for re-election; the demo target is the tighter "<10s". */
    private static final Duration REELECTION_BOUND = Duration.ofSeconds(30);

    private MiniRatisCluster cluster;

    @AfterEach
    void tearDown() throws Exception {
        if (cluster != null) {
            cluster.close();
            // Let Ratis background threads release sockets before the fork ends.
            Thread.sleep(500);
        }
    }

    @Test
    void electsNewLeaderAfterCurrentLeaderShutdown(@TempDir Path tmp) throws Exception {
        // 3-node cluster: tolerates one failure (2 of 3 remain → quorum) while
        // keeping in-process thread contention low.
        cluster = MiniRatisCluster.start(
                3, tmp, CounterStateMachine::new, ELECTION_MIN, ELECTION_MAX, RPC_TIMEOUT);

        final var firstLeaderHolder = cluster.awaitLeader(Duration.ofSeconds(20));
        assertThat(firstLeaderHolder).as("a leader should be elected on startup").isNotNull();
        final String firstLeader = firstLeaderHolder.selfId();

        try (RaftClient client = cluster.newClient()) {
            // Cluster is alive before the kill: replicate an initial command.
            final ByteString before = client.submit(CounterStateMachine.encodeLong(1L));
            assertThat(CounterStateMachine.decodeLong(before))
                    .as("initial command applies on the original leader")
                    .isEqualTo(1L);

            // Kill the current leader.
            final long killStart = System.nanoTime();
            cluster.stopPeer(firstLeader);

            // The surviving cluster must re-elect a *different* leader.
            await().atMost(REELECTION_BOUND)
                    .pollInterval(Duration.ofMillis(200))
                    .until(() -> {
                        final var ldr = cluster.leader();
                        return ldr != null && !ldr.selfId().equals(firstLeader);
                    });

            final var newLeaderHolder = cluster.leader();
            final Duration reelection = Duration.ofNanos(System.nanoTime() - killStart);

            assertThat(newLeaderHolder).as("a new leader must emerge after the kill").isNotNull();
            assertThat(newLeaderHolder.selfId())
                    .as("new leader must differ from the killed leader")
                    .isNotEqualTo(firstLeader);
            assertThat(newLeaderHolder.isStarted())
                    .as("the new leader must be a surviving (still-running) peer")
                    .isTrue();
            assertThat(reelection)
                    .as("re-election should complete well within the generous bound "
                            + "(demo target is <10s; in-process bound is <30s)")
                    .isLessThan(REELECTION_BOUND);
        }

        // Cluster keeps serving: a *fresh* client must be able to submit a new
        // command, which the new leader commits. Use a new client so we exercise
        // leader rediscovery rather than a cached leader handle.
        //
        // A freshly-elected Ratis leader is briefly "not ready": it must commit a
        // no-op entry from its own term before it can serve writes
        // (LeaderNotReadyException). The Ratis client retries that rejection
        // internally under the same call id (so the command is appended at most
        // once); we just give it a generous request timeout via RPC_TIMEOUT so
        // that internal retry budget comfortably covers the not-ready window.
        try (RaftClient client = cluster.newClient()) {
            final ByteString after = client.submit(CounterStateMachine.encodeLong(4L));
            assertThat(CounterStateMachine.decodeLong(after))
                    .as("post-failover command applies on the new leader (1 + 4 = 5)")
                    .isEqualTo(5L);
        }

        // The command replicated to every surviving replica, not just the leader.
        final List<CounterStateMachine> survivors = cluster.survivingPeers().stream()
                .map(h -> (CounterStateMachine) h.stateMachine())
                .toList();
        assertThat(survivors)
                .as("exactly the two non-killed peers survive")
                .hasSize(2);
        await().atMost(Duration.ofSeconds(10))
                .pollInterval(Duration.ofMillis(100))
                .untilAsserted(() ->
                        assertThat(survivors).allSatisfy(sm ->
                                assertThat(sm.currentValue())
                                        .as("surviving replica converges to the replicated value")
                                        .isEqualTo(5L)));
    }
}
