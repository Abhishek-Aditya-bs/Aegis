package io.aegis.client.support;

import io.aegis.core.config.RaftClusterProperties;
import io.aegis.core.raft.RaftClient;
import io.aegis.core.testing.MiniRatisCluster;
import io.aegis.locks.grpc.LeaseTicker;
import io.aegis.locks.grpc.LockGrpcServer;
import io.aegis.locks.grpc.LockServiceImpl;
import io.aegis.locks.service.LockCommandSubmitter;
import io.aegis.locks.service.LockEventBus;
import io.aegis.locks.statemachine.LockStateMachine;

import java.io.IOException;
import java.net.ServerSocket;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/**
 * Boots a small in-process AEGIS lock service: a {@link MiniRatisCluster} of
 * {@code n} nodes, with a {@link LockGrpcServer} fronting each. Yields a list
 * of {@code host:port} strings that the {@link io.aegis.client.AegisClient}
 * can be pointed at.
 *
 * <p>Used by client integration tests to exercise the full path: client ->
 * gRPC -> LockCommandSubmitter -> Raft -> state machine -> response.</p>
 */
public final class LockServerFixture implements AutoCloseable {

    private final MiniRatisCluster cluster;
    private final List<LockGrpcServer> grpcServers = new ArrayList<>();
    private final List<LeaseTicker> tickers = new ArrayList<>();
    private final List<RaftClient> raftClients = new ArrayList<>();
    private final List<Integer> grpcPorts = new ArrayList<>();

    private LockServerFixture(MiniRatisCluster cluster) {
        this.cluster = cluster;
    }

    public static LockServerFixture start(int nodeCount, Path baseDir) throws IOException {
        final List<LockStateMachine> stateMachines = new ArrayList<>();
        final List<LockEventBus> buses = new ArrayList<>();
        final MiniRatisCluster cluster = MiniRatisCluster.start(nodeCount, baseDir, () -> {
            final LockStateMachine sm = new LockStateMachine();
            final LockEventBus bus = new LockEventBus();
            sm.setEventListener(bus);
            stateMachines.add(sm);
            buses.add(bus);
            return sm;
        });
        cluster.awaitLeader(Duration.ofSeconds(10));

        final LockServerFixture fixture = new LockServerFixture(cluster);
        for (int i = 0; i < nodeCount; i++) {
            final RaftClient raftClient = newRaftClient(cluster);
            fixture.raftClients.add(raftClient);

            final LockCommandSubmitter submitter = new LockCommandSubmitter(raftClient);
            final LockServiceImpl service =
                    new LockServiceImpl(submitter, buses.get(i), Duration.ofSeconds(15));

            final int port = freePort();
            final LockGrpcServer grpc = new LockGrpcServer(port, service, Duration.ofSeconds(5));
            grpc.start();
            fixture.grpcServers.add(grpc);
            fixture.grpcPorts.add(port);

            final LeaseTicker ticker = new LeaseTicker(
                    cluster.peers().get(i), submitter, Duration.ofMillis(500));
            ticker.start();
            fixture.tickers.add(ticker);
        }
        return fixture;
    }

    public List<String> endpoints() {
        return grpcPorts.stream().map(p -> "127.0.0.1:" + p).toList();
    }

    public int grpcPortOf(int nodeIndex) {
        return grpcPorts.get(nodeIndex);
    }

    public MiniRatisCluster cluster() {
        return cluster;
    }

    /** Stop the gRPC server on {@code nodeIndex} only; the underlying Raft peer
     * stays up. Simulates a client losing its endpoint while the cluster is
     * otherwise healthy. */
    public void stopGrpcServer(int nodeIndex) {
        grpcServers.get(nodeIndex).stop();
        tickers.get(nodeIndex).stop();
    }

    @Override
    public void close() {
        for (LeaseTicker t : tickers) {
            try { t.stop(); } catch (RuntimeException ignored) { }
        }
        for (LockGrpcServer s : grpcServers) {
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
        final var props = clientProperties(cluster);
        return new RaftClient(props);
    }

    private static RaftClusterProperties clientProperties(MiniRatisCluster cluster) {
        // Reuse the cluster's group + peer addresses via reflection-light shim:
        // fixture only needs a properties object that points at the same peers.
        final var firstPeer = cluster.peers().getFirst();
        final List<RaftClusterProperties.PeerSpec> peers = cluster.peers().stream()
                .map(h -> {
                    final var spec = h.properties().self();
                    return new RaftClusterProperties.PeerSpec(spec.id(), spec.host(), spec.port());
                })
                .toList();
        return new RaftClusterProperties(
                firstPeer.selfId(),
                cluster.groupId(),
                firstPeer.properties().storageDir().resolveSibling("client-" + System.nanoTime()),
                peers,
                Duration.ofMillis(500),
                Duration.ofMillis(1000),
                Duration.ofSeconds(2));
    }
}
