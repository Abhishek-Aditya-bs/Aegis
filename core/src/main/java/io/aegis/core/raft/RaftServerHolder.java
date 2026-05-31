package io.aegis.core.raft;

import io.aegis.core.config.RaftClusterProperties;
import org.apache.ratis.protocol.RaftGroup;
import org.apache.ratis.protocol.RaftPeer;
import org.apache.ratis.proto.RaftProtos.RoleInfoProto;
import org.apache.ratis.server.RaftServer;
import org.apache.ratis.server.protocol.TermIndex;
import org.apache.ratis.statemachine.StateMachine;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.util.List;
import java.util.Optional;

/**
 * Owns the {@link RaftServer} lifecycle and exposes a narrow set of read accessors
 * for the rest of the application. Created and stopped by Spring lifecycle in
 * {@code RaftConfiguration}; no business code should hold the {@link RaftServer}
 * reference directly.
 */
public class RaftServerHolder implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(RaftServerHolder.class);

    private final RaftServer server;
    private final RaftClusterProperties properties;
    private final StateMachine stateMachine;
    private final RaftGroup group;
    private volatile boolean started;

    public RaftServerHolder(RaftClusterProperties properties, StateMachine stateMachine) throws IOException {
        this.properties = properties;
        this.stateMachine = stateMachine;
        this.server = RaftServerFactory.build(properties, stateMachine);
        this.group = RaftServerFactory.buildGroup(properties);
    }

    public synchronized void start() throws IOException {
        if (started) {
            return;
        }
        log.info("starting Raft server {} on {}", properties.selfId(), properties.self().address());
        server.start();
        started = true;
    }

    @Override
    public synchronized void close() throws IOException {
        if (!started) {
            return;
        }
        log.info("stopping Raft server {}", properties.selfId());
        try {
            server.close();
        } finally {
            started = false;
        }
    }

    public boolean isStarted() {
        return started;
    }

    public RaftServer raftServer() {
        return server;
    }

    public RaftGroup raftGroup() {
        return group;
    }

    public StateMachine stateMachine() {
        return stateMachine;
    }

    public RaftClusterProperties properties() {
        return properties;
    }

    public List<RaftPeer> peers() {
        return List.copyOf(group.getPeers());
    }

    /**
     * @return the {@link TermIndex} this peer has last applied to its state machine,
     * or empty if not yet initialized.
     */
    public Optional<TermIndex> lastAppliedTermIndex() {
        return Optional.ofNullable(stateMachine.getLastAppliedTermIndex());
    }

    /**
     * @return current role information for this peer (leader/follower/candidate),
     * or empty if not yet established.
     */
    public Optional<RoleInfoProto> currentRole() {
        try {
            final var div = server.getDivision(group.getGroupId());
            return Optional.ofNullable(div.getInfo().getRoleInfoProto());
        } catch (IOException e) {
            log.warn("failed to read role info: {}", e.toString());
            return Optional.empty();
        }
    }

    /**
     * @return true if this peer currently considers itself the leader.
     */
    public boolean isLeader() {
        try {
            final var div = server.getDivision(group.getGroupId());
            return div.getInfo().isLeader();
        } catch (IOException e) {
            return false;
        }
    }

    public String selfId() {
        return properties.selfId();
    }

    /**
     * Current Raft term this peer believes in, or -1 if not yet established.
     */
    public long currentTerm() {
        try {
            final var div = server.getDivision(group.getGroupId());
            return div.getInfo().getCurrentTerm();
        } catch (IOException | RuntimeException e) {
            return -1L;
        }
    }

    /**
     * Leader's view of the commit index each peer (including self) has
     * acknowledged. Empty list when this peer is not the leader or on error.
     */
    public List<org.apache.ratis.proto.RaftProtos.CommitInfoProto> commitInfos() {
        try {
            final var div = server.getDivision(group.getGroupId());
            return List.copyOf(div.getCommitInfos());
        } catch (IOException | RuntimeException e) {
            return List.of();
        }
    }

    /**
     * Last log index this peer has committed (visible to its state machine),
     * or -1 if not yet established.
     */
    public long commitIndex() {
        try {
            final var div = server.getDivision(group.getGroupId());
            return div.getRaftLog().getLastCommittedIndex();
        } catch (IOException | RuntimeException e) {
            return -1L;
        }
    }

    /**
     * Id of the peer this node currently believes to be leader, or empty if
     * none is known yet. Returns this peer's own id when it is the leader.
     */
    public Optional<String> currentLeaderId() {
        final var roleOpt = currentRole();
        if (roleOpt.isEmpty()) {
            return Optional.empty();
        }
        final var role = roleOpt.get();
        if (role.hasLeaderInfo()) {
            return Optional.of(properties.selfId());
        }
        if (role.hasFollowerInfo() && role.getFollowerInfo().hasLeaderInfo()) {
            final var leaderId = role.getFollowerInfo().getLeaderInfo().getId().getId();
            return leaderId.isEmpty()
                    ? Optional.empty()
                    : Optional.of(leaderId.toStringUtf8());
        }
        return Optional.empty();
    }
}
