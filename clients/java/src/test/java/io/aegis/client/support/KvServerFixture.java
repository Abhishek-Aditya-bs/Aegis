package io.aegis.client.support;

import io.aegis.core.config.RaftClusterProperties;
import io.aegis.core.raft.RaftClient;
import io.aegis.core.testing.MiniRatisCluster;
import io.aegis.kv.grpc.KvGrpcServer;
import io.aegis.kv.grpc.KvServiceImpl;
import io.aegis.kv.service.KvCommandSubmitter;
import io.aegis.kv.service.KvEventBus;
import io.aegis.kv.statemachine.KvStateMachine;

import java.io.IOException;
import java.net.ServerSocket;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/**
 * Same shape as {@link LockServerFixture} but for the K-V service.
 */
public final class KvServerFixture implements AutoCloseable {

    private final MiniRatisCluster cluster;
    private final List<KvGrpcServer> grpcServers = new ArrayList<>();
    private final List<RaftClient> raftClients = new ArrayList<>();
    private final List<Integer> grpcPorts = new ArrayList<>();

    private KvServerFixture(MiniRatisCluster cluster) {
        this.cluster = cluster;
    }

    public static KvServerFixture start(int nodeCount, Path baseDir) throws IOException {
        final List<KvStateMachine> stateMachines = new ArrayList<>();
        final List<KvEventBus> buses = new ArrayList<>();
        final MiniRatisCluster cluster = MiniRatisCluster.start(nodeCount, baseDir, () -> {
            final KvStateMachine sm = new KvStateMachine();
            final KvEventBus bus = new KvEventBus();
            sm.setEventListener(bus);
            stateMachines.add(sm);
            buses.add(bus);
            return sm;
        });
        cluster.awaitLeader(Duration.ofSeconds(10));

        final KvServerFixture fixture = new KvServerFixture(cluster);
        for (int i = 0; i < nodeCount; i++) {
            final RaftClient raftClient = newRaftClient(cluster);
            fixture.raftClients.add(raftClient);

            final KvCommandSubmitter submitter = new KvCommandSubmitter(raftClient);
            final KvServiceImpl service = new KvServiceImpl(submitter, buses.get(i));

            final int port = freePort();
            final KvGrpcServer grpc = new KvGrpcServer(port, service, Duration.ofSeconds(5));
            grpc.start();
            fixture.grpcServers.add(grpc);
            fixture.grpcPorts.add(port);
        }
        return fixture;
    }

    public List<String> endpoints() {
        return grpcPorts.stream().map(p -> "127.0.0.1:" + p).toList();
    }

    public void stopGrpcServer(int nodeIndex) {
        grpcServers.get(nodeIndex).stop();
    }

    @Override
    public void close() {
        for (KvGrpcServer s : grpcServers) {
            try { s.stop(); } catch (RuntimeException ignored) { }
        }
        for (RaftClient c : raftClients) {
            try { c.close(); } catch (RuntimeException ignored) { }
        }
        cluster.close();
        try {
            Thread.sleep(500);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static int freePort() throws IOException {
        try (ServerSocket s = new ServerSocket(0)) {
            return s.getLocalPort();
        }
    }

    private static RaftClient newRaftClient(MiniRatisCluster cluster) {
        final var firstPeer = cluster.peers().getFirst();
        final List<RaftClusterProperties.PeerSpec> peers = cluster.peers().stream()
                .map(h -> {
                    final var spec = h.properties().self();
                    return new RaftClusterProperties.PeerSpec(spec.id(), spec.host(), spec.port());
                })
                .toList();
        final var props = new RaftClusterProperties(
                firstPeer.selfId(),
                cluster.groupId(),
                firstPeer.properties().storageDir().resolveSibling("kv-client-" + System.nanoTime()),
                peers,
                Duration.ofMillis(500),
                Duration.ofMillis(1000),
                Duration.ofSeconds(2));
        return new RaftClient(props);
    }
}
