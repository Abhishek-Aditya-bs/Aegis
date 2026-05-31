package io.aegis.kv.integration;

import com.google.protobuf.ByteString;
import io.aegis.core.raft.RaftClient;
import io.aegis.core.testing.MiniRatisCluster;
import io.aegis.kv.proto.DeleteCmd;
import io.aegis.kv.proto.GetRequest;
import io.aegis.kv.proto.HistoryRequest;
import io.aegis.kv.proto.KvCommand;
import io.aegis.kv.proto.KvEvent;
import io.aegis.kv.proto.KvEventType;
import io.aegis.kv.proto.KvQuery;
import io.aegis.kv.proto.PutCmd;
import io.aegis.kv.proto.RangeRequest;
import io.aegis.kv.service.KvCommandSubmitter;
import io.aegis.kv.service.KvEventBus;
import io.aegis.kv.statemachine.KvStateMachine;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.awaitility.Awaitility.await;

/**
 * End-to-end test of the KV configuration store: a real 3-node Ratis cluster with {@link KvStateMachine}.
 * Verifies replication, range/history queries via Raft's read-only path, and
 * watch event propagation on every replica (the "watch survives leader failover"
 * guarantee — events flow on followers, so a client connected to any surviving
 * node continues to receive them).
 */
@Tag("integration")
class KvServiceIntegrationTest {

    private MiniRatisCluster cluster;
    private final List<KvStateMachine> machines = new ArrayList<>();
    private final List<KvEventBus> buses = new ArrayList<>();

    @AfterEach
    void tearDown() throws Exception {
        if (cluster != null) {
            cluster.close();
            Thread.sleep(500);
        }
    }

    @Test
    void putReplicatesAcrossReplicas(@TempDir Path tmp) throws Exception {
        startCluster(tmp);

        try (RaftClient client = cluster.newClient()) {
            final KvCommandSubmitter sub = new KvCommandSubmitter(client);

            sub.submit(KvCommand.newBuilder()
                    .setPut(PutCmd.newBuilder().setKey("/cluster/leader").setValue(utf8("node-1")).build())
                    .build());
            sub.submit(KvCommand.newBuilder()
                    .setPut(PutCmd.newBuilder().setKey("/cluster/leader").setValue(utf8("node-2")).build())
                    .build());

            // Every replica converges on the latest value with version=2.
            await().atMost(Duration.ofSeconds(5))
                    .untilAsserted(() -> assertThat(machines).allSatisfy(m -> {
                        final var entry = m.latest("/cluster/leader");
                        assertThat(entry).isNotNull();
                        assertThat(entry.getValue().toStringUtf8()).isEqualTo("node-2");
                        assertThat(entry.getVersion()).isEqualTo(2);
                    }));
        }
    }

    @Test
    void readsViaRaftQueryReturnLatest(@TempDir Path tmp) throws Exception {
        startCluster(tmp);
        try (RaftClient client = cluster.newClient()) {
            final KvCommandSubmitter sub = new KvCommandSubmitter(client);
            sub.submit(KvCommand.newBuilder()
                    .setPut(PutCmd.newBuilder().setKey("/k").setValue(utf8("hello")).build())
                    .build());

            final var result = sub.query(KvQuery.newBuilder()
                    .setGet(GetRequest.newBuilder().setKey("/k").build()).build());
            assertThat(result.getGet().getFound()).isTrue();
            assertThat(result.getGet().getEntry().getValue().toStringUtf8()).isEqualTo("hello");
        }
    }

    @Test
    void rangeQueryReturnsPrefixMatches(@TempDir Path tmp) throws Exception {
        startCluster(tmp);
        try (RaftClient client = cluster.newClient()) {
            final KvCommandSubmitter sub = new KvCommandSubmitter(client);
            sub.submit(put("/svc/a", "1"));
            sub.submit(put("/svc/b", "2"));
            sub.submit(put("/other/c", "3"));

            final var result = sub.query(KvQuery.newBuilder()
                    .setRange(RangeRequest.newBuilder().setKeyPrefix("/svc/").build()).build());
            assertThat(result.getRange().getEntriesList())
                    .extracting(e -> e.getKey())
                    .containsExactly("/svc/a", "/svc/b");
        }
    }

    @Test
    void historyQueryReturnsAllVersionsNewestFirst(@TempDir Path tmp) throws Exception {
        startCluster(tmp);
        try (RaftClient client = cluster.newClient()) {
            final KvCommandSubmitter sub = new KvCommandSubmitter(client);
            sub.submit(put("/k", "v1"));
            sub.submit(put("/k", "v2"));
            sub.submit(put("/k", "v3"));

            final var result = sub.query(KvQuery.newBuilder()
                    .setHistory(HistoryRequest.newBuilder().setKey("/k").build()).build());
            assertThat(result.getHistory().getEntriesList())
                    .extracting(e -> e.getValue().toStringUtf8())
                    .containsExactly("v3", "v2", "v1");
        }
    }

    @Test
    void deleteCreatesTombstoneSeenOnEveryReplica(@TempDir Path tmp) throws Exception {
        startCluster(tmp);
        try (RaftClient client = cluster.newClient()) {
            final KvCommandSubmitter sub = new KvCommandSubmitter(client);
            sub.submit(put("/k", "v"));
            sub.submit(KvCommand.newBuilder()
                    .setDelete(DeleteCmd.newBuilder().setKey("/k").build()).build());

            await().atMost(Duration.ofSeconds(5))
                    .untilAsserted(() -> assertThat(machines).allSatisfy(m -> {
                        final var entry = m.latest("/k");
                        assertThat(entry).isNotNull();
                        assertThat(entry.getDeleted()).isTrue();
                    }));
        }
    }

    @Test
    void watchersOnEveryReplicaReceiveTheSameEvents(@TempDir Path tmp) throws Exception {
        startCluster(tmp);

        final List<KvEvent> observed = new ArrayList<>();
        buses.forEach(b -> b.subscribe("", e -> {
            synchronized (observed) {
                observed.add(e);
            }
        }));

        try (RaftClient client = cluster.newClient()) {
            final KvCommandSubmitter sub = new KvCommandSubmitter(client);
            sub.submit(put("/w/a", "1"));
            sub.submit(put("/w/b", "2"));
            sub.submit(KvCommand.newBuilder()
                    .setDelete(DeleteCmd.newBuilder().setKey("/w/a").build()).build());

            // 3 events × 3 replicas = 9 deliveries.
            await().atMost(Duration.ofSeconds(5))
                    .untilAsserted(() -> {
                        synchronized (observed) {
                            assertThat(observed).hasSize(3 * 3);
                        }
                    });

            synchronized (observed) {
                assertThat(observed).extracting(KvEvent::getType)
                        .containsOnly(KvEventType.PUT_EVENT, KvEventType.DELETE_EVENT);
            }
        }
    }

    @Test
    void prefixWatcherIsolatesEvents(@TempDir Path tmp) throws Exception {
        startCluster(tmp);

        // Subscribe to only one replica's bus with a narrow prefix.
        final List<KvEvent> observed = new ArrayList<>();
        buses.get(0).subscribe("/match/", e -> {
            synchronized (observed) {
                observed.add(e);
            }
        });

        try (RaftClient client = cluster.newClient()) {
            final KvCommandSubmitter sub = new KvCommandSubmitter(client);
            sub.submit(put("/match/a", "1"));
            sub.submit(put("/other/b", "2"));
            sub.submit(put("/match/c", "3"));

            await().atMost(Duration.ofSeconds(5))
                    .untilAsserted(() -> {
                        synchronized (observed) {
                            assertThat(observed).hasSize(2);
                            assertThat(observed).extracting(e -> e.getEntry().getKey())
                                    .containsExactly("/match/a", "/match/c");
                        }
                    });
        }
    }

    // --- helpers ---------------------------------------------------------

    private void startCluster(Path tmp) throws Exception {
        cluster = MiniRatisCluster.start(3, tmp, () -> {
            final KvStateMachine sm = new KvStateMachine();
            final KvEventBus bus = new KvEventBus();
            sm.setEventListener(bus);
            machines.add(sm);
            buses.add(bus);
            return sm;
        });
        cluster.awaitLeader(Duration.ofSeconds(10));
    }

    private KvCommand put(String key, String value) {
        return KvCommand.newBuilder()
                .setPut(PutCmd.newBuilder().setKey(key).setValue(utf8(value)).build())
                .build();
    }

    private ByteString utf8(String s) {
        return ByteString.copyFromUtf8(s);
    }
}
