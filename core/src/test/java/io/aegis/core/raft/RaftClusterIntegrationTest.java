package io.aegis.core.raft;

import io.aegis.core.statemachine.CounterStateMachine;
import io.aegis.core.testing.MiniRatisCluster;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * End-to-end test of the Raft core service: stands up a real 3-node Ratis cluster in-process,
 * submits commands to a {@link CounterStateMachine}, verifies replication and
 * failover.
 */
@Tag("integration")
class RaftClusterIntegrationTest {

    private MiniRatisCluster cluster;

    @AfterEach
    void tearDown() throws Exception {
        if (cluster != null) {
            cluster.close();
            // Give Ratis background threads a moment to release sockets before
            // the next test starts a new cluster on fresh ports. Without this
            // pause, lingering log appender threads from the previous cluster
            // can interfere with PRE_VOTE traffic on the new cluster.
            Thread.sleep(500);
        }
    }

    @Test
    void electsLeaderAndReplicatesCommands(@TempDir Path tmp) throws Exception {
        cluster = MiniRatisCluster.start(3, tmp, CounterStateMachine::new);
        cluster.awaitLeader(Duration.ofSeconds(10));

        try (RaftClient client = cluster.newClient()) {
            ByteString reply = client.submit(CounterStateMachine.encodeLong(7L));
            assertThat(CounterStateMachine.decodeLong(reply)).isEqualTo(7L);

            reply = client.submit(CounterStateMachine.encodeLong(3L));
            assertThat(CounterStateMachine.decodeLong(reply)).isEqualTo(10L);

            // All replicas should converge.
            final List<CounterStateMachine> sms = cluster.stateMachines();
            await().atMost(Duration.ofSeconds(5))
                    .pollInterval(Duration.ofMillis(100))
                    .untilAsserted(() ->
                            assertThat(sms).allSatisfy(sm ->
                                    assertThat(sm.currentValue()).isEqualTo(10L)));
        }
    }

    @Test
    void exposesStateMachineLastAppliedTermIndex(@TempDir Path tmp) throws Exception {
        cluster = MiniRatisCluster.start(3, tmp, CounterStateMachine::new);
        cluster.awaitLeader(Duration.ofSeconds(10));

        try (RaftClient client = cluster.newClient()) {
            for (int i = 0; i < 5; i++) {
                client.submit(CounterStateMachine.encodeLong(1L));
            }
        }

        await().atMost(Duration.ofSeconds(10)).untilAsserted(() ->
                assertThat(cluster.peers()).allSatisfy(h ->
                        assertThat(h.lastAppliedTermIndex())
                                .isPresent()
                                .hasValueSatisfying(ti -> assertThat(ti.getIndex()).isGreaterThan(0))));
    }
}
