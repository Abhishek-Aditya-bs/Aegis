package io.aegis.core.testing;

import io.aegis.core.config.RaftClusterProperties;
import io.aegis.core.config.RaftClusterProperties.PeerSpec;
import io.aegis.core.raft.RaftClient;
import io.aegis.core.raft.RaftServerHolder;
import org.apache.ratis.statemachine.StateMachine;
import org.awaitility.Awaitility;

import java.io.IOException;
import java.net.ServerSocket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;
import java.util.function.Supplier;

/**
 * Spins up an in-process Ratis cluster of N peers, each with its own gRPC port
 * and storage directory, for integration testing. All peers share one
 * {@link RaftClusterProperties#groupId()}.
 *
 * <p>State machines are produced by a supplier so the caller can give each peer
 * a fresh instance (the canonical Ratis pattern).</p>
 */
public final class MiniRatisCluster implements AutoCloseable {

    private final UUID groupId = UUID.randomUUID();
    private final List<RaftServerHolder> holders = new ArrayList<>();
    private final List<StateMachine> stateMachines = new ArrayList<>();
    private final List<PeerSpec> peers;
    private final Path baseDir;

    /** Default in-process election timing: tight, for fast happy-path tests. */
    private static final Duration DEFAULT_ELECTION_MIN = Duration.ofMillis(500);
    private static final Duration DEFAULT_ELECTION_MAX = Duration.ofMillis(1000);
    private static final Duration DEFAULT_RPC_TIMEOUT = Duration.ofSeconds(2);

    private MiniRatisCluster(int nodeCount, Path baseDir, Supplier<StateMachine> smSupplier,
                             Duration electionTimeoutMin, Duration electionTimeoutMax,
                             Duration rpcRequestTimeout) throws IOException {
        this.baseDir = baseDir;
        this.peers = new ArrayList<>();
        for (int i = 1; i <= nodeCount; i++) {
            peers.add(new PeerSpec("n" + i, "127.0.0.1", freePort()));
        }

        for (PeerSpec peer : peers) {
            final Path storage = baseDir.resolve(peer.id());
            Files.createDirectories(storage);
            final StateMachine sm = smSupplier.get();
            final RaftClusterProperties props = new RaftClusterProperties(
                    peer.id(), groupId, storage, peers,
                    electionTimeoutMin,
                    electionTimeoutMax,
                    rpcRequestTimeout);
            final RaftServerHolder holder = new RaftServerHolder(props, sm);
            holders.add(holder);
            stateMachines.add(sm);
        }
    }

    public static MiniRatisCluster start(int nodeCount, Path baseDir,
                                         Supplier<StateMachine> smSupplier) throws IOException {
        return start(nodeCount, baseDir, smSupplier,
                DEFAULT_ELECTION_MIN, DEFAULT_ELECTION_MAX, DEFAULT_RPC_TIMEOUT);
    }

    /**
     * Start a cluster with explicit Ratis election timing. Tests that exercise
     * re-election (e.g. kill-leader/failover) should give Ratis a more generous
     * election window than the happy-path default: in-process, dozens of Ratis
     * background threads share one JVM's pools, so ultra-short timeouts race and
     * make re-election non-deterministic. A wider window (e.g. 1.5s–3s) lets a
     * single surviving follower reliably win the post-kill election.
     */
    public static MiniRatisCluster start(int nodeCount, Path baseDir,
                                         Supplier<StateMachine> smSupplier,
                                         Duration electionTimeoutMin,
                                         Duration electionTimeoutMax,
                                         Duration rpcRequestTimeout) throws IOException {
        final MiniRatisCluster cluster = new MiniRatisCluster(
                nodeCount, baseDir, smSupplier,
                electionTimeoutMin, electionTimeoutMax, rpcRequestTimeout);
        for (RaftServerHolder h : cluster.holders) {
            h.start();
        }
        return cluster;
    }

    public RaftClient newClient() {
        // Build a properties instance that points the client at the cluster peers.
        final RaftClusterProperties props = new RaftClusterProperties(
                peers.get(0).id(), groupId, baseDir.resolve("client"), peers,
                Duration.ofMillis(500), Duration.ofMillis(1000), Duration.ofSeconds(2));
        return new RaftClient(props);
    }

    public List<RaftServerHolder> peers() {
        return List.copyOf(holders);
    }

    /**
     * Peers that are still running (have not been stopped via {@link #stopPeer}).
     * Useful after a kill-leader scenario to assert replication only on the
     * survivors.
     */
    public List<RaftServerHolder> survivingPeers() {
        return holders.stream().filter(RaftServerHolder::isStarted).toList();
    }

    @SuppressWarnings("unchecked")
    public <T extends StateMachine> List<T> stateMachines() {
        return (List<T>) List.copyOf(stateMachines);
    }

    public UUID groupId() {
        return groupId;
    }

    /**
     * The current leader among <em>running</em> peers, or {@code null} if none.
     *
     * <p>Stopped peers are skipped on purpose: after {@link #stopPeer} closes a
     * server, Ratis can still hand back that server's cached {@code Division}
     * whose role is the stale {@code LEADER} it held at shutdown, so a killed
     * leader would otherwise keep reporting {@code isLeader() == true}. Filtering
     * on {@link RaftServerHolder#isStarted()} ensures a kill-leader/failover poll
     * observes only the genuinely-live leader.</p>
     */
    public RaftServerHolder leader() {
        for (RaftServerHolder h : holders) {
            if (h.isStarted() && h.isLeader()) {
                return h;
            }
        }
        return null;
    }

    public RaftServerHolder awaitLeader(Duration timeout) {
        Awaitility.await()
                .atMost(timeout)
                .pollInterval(Duration.ofMillis(100))
                .until(() -> leader() != null);
        return leader();
    }

    public void stopPeer(String peerId) throws IOException {
        for (RaftServerHolder h : holders) {
            if (h.selfId().equals(peerId)) {
                h.close();
                return;
            }
        }
        throw new IllegalArgumentException("unknown peer " + peerId);
    }

    @Override
    public void close() {
        for (RaftServerHolder h : holders) {
            try {
                h.close();
            } catch (IOException ignored) {
            }
        }
    }

    private static int freePort() throws IOException {
        try (ServerSocket s = new ServerSocket(0)) {
            return s.getLocalPort();
        }
    }
}
