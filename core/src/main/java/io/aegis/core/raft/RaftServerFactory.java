package io.aegis.core.raft;

import io.aegis.core.config.RaftClusterProperties;
import io.aegis.core.config.RaftClusterProperties.PeerSpec;
import org.apache.ratis.RaftConfigKeys;
import org.apache.ratis.conf.RaftProperties;
import org.apache.ratis.grpc.GrpcConfigKeys;
import org.apache.ratis.protocol.RaftGroup;
import org.apache.ratis.protocol.RaftGroupId;
import org.apache.ratis.protocol.RaftPeer;
import org.apache.ratis.protocol.RaftPeerId;
import org.apache.ratis.rpc.SupportedRpcType;
import org.apache.ratis.server.RaftServer;
import org.apache.ratis.server.RaftServerConfigKeys;
import org.apache.ratis.statemachine.StateMachine;
import org.apache.ratis.util.SizeInBytes;
import org.apache.ratis.util.TimeDuration;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.File;
import java.io.IOException;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * Builds a {@link RaftServer} from {@link RaftClusterProperties} and a user-supplied
 * {@link StateMachine}. Encapsulates Ratis-specific tuning so callers only deal with
 * AEGIS configuration semantics.
 */
public final class RaftServerFactory {

    private static final Logger log = LoggerFactory.getLogger(RaftServerFactory.class);

    private RaftServerFactory() {
    }

    /**
     * Build (but do not start) a Raft server for the given cluster spec and state machine.
     */
    public static RaftServer build(RaftClusterProperties cfg, StateMachine stateMachine) throws IOException {
        final PeerSpec self = cfg.self();
        final RaftPeerId selfPeerId = RaftPeerId.valueOf(self.id());

        final RaftGroup group = buildGroup(cfg);
        final RaftProperties props = buildProperties(cfg, self);

        log.info("Building Raft server peerId={} group={} storageDir={} peers={}",
                self.id(), cfg.groupId(), cfg.storageDir(), group.getPeers());

        return RaftServer.newBuilder()
                .setServerId(selfPeerId)
                .setProperties(props)
                .setGroup(group)
                .setStateMachine(stateMachine)
                .build();
    }

    public static RaftGroup buildGroup(RaftClusterProperties cfg) {
        final List<RaftPeer> peers = cfg.peers().stream()
                .map(p -> RaftPeer.newBuilder()
                        .setId(p.id())
                        .setAddress(p.address())
                        .build())
                .toList();
        final RaftGroupId groupId = RaftGroupId.valueOf(cfg.groupId());
        return RaftGroup.valueOf(groupId, peers);
    }

    static RaftProperties buildProperties(RaftClusterProperties cfg, PeerSpec self) throws IOException {
        final RaftProperties props = new RaftProperties();

        // Storage directory for this peer
        final File storageRoot = cfg.storageDir().toFile();
        if (!storageRoot.exists() && !storageRoot.mkdirs()) {
            throw new IOException("Could not create storage dir: " + storageRoot);
        }
        RaftServerConfigKeys.setStorageDir(props, List.of(storageRoot));

        // gRPC transport
        RaftConfigKeys.Rpc.setType(props, SupportedRpcType.GRPC);
        GrpcConfigKeys.Server.setPort(props, self.port());
        GrpcConfigKeys.setMessageSizeMax(props, SizeInBytes.valueOf("8MB"));

        // Election timeouts
        RaftServerConfigKeys.Rpc.setTimeoutMin(props,
                TimeDuration.valueOf(cfg.leaderElectionTimeoutMin().toMillis(), TimeUnit.MILLISECONDS));
        RaftServerConfigKeys.Rpc.setTimeoutMax(props,
                TimeDuration.valueOf(cfg.leaderElectionTimeoutMax().toMillis(), TimeUnit.MILLISECONDS));
        RaftServerConfigKeys.Rpc.setRequestTimeout(props,
                TimeDuration.valueOf(cfg.rpcRequestTimeout().toSeconds(), TimeUnit.SECONDS));

        // Reasonable defaults for a coordination service
        RaftServerConfigKeys.Log.setSegmentSizeMax(props, SizeInBytes.valueOf("16MB"));
        RaftServerConfigKeys.Log.Appender.setBufferElementLimit(props, 1024);
        RaftServerConfigKeys.Snapshot.setAutoTriggerEnabled(props, true);
        RaftServerConfigKeys.Snapshot.setAutoTriggerThreshold(props, 4096L);

        return props;
    }
}
