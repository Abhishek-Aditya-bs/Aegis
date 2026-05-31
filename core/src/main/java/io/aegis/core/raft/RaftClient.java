package io.aegis.core.raft;

import io.aegis.core.config.RaftClusterProperties;
import org.apache.ratis.RaftConfigKeys;
import org.apache.ratis.client.RaftClientConfigKeys;
import org.apache.ratis.conf.RaftProperties;
import org.apache.ratis.protocol.Message;
import org.apache.ratis.protocol.RaftClientReply;
import org.apache.ratis.protocol.RaftGroup;
import org.apache.ratis.rpc.SupportedRpcType;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.apache.ratis.util.TimeDuration;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.util.concurrent.TimeUnit;

/**
 * Thin wrapper around a Ratis {@code RaftClient} for in-process command submission.
 * Each instance holds a client connected to {@code group}; callers submit raw
 * payloads as {@link ByteString} and receive the state-machine result.
 *
 * <p>Used by gRPC service implementations (e.g. lock service) to forward
 * client RPCs into the consensus log.</p>
 */
public class RaftClient implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(RaftClient.class);

    private final org.apache.ratis.client.RaftClient delegate;
    private final RaftGroup group;

    public RaftClient(RaftClusterProperties cfg) {
        this.group = RaftServerFactory.buildGroup(cfg);
        final RaftProperties properties = new RaftProperties();
        RaftConfigKeys.Rpc.setType(properties, SupportedRpcType.GRPC);
        RaftClientConfigKeys.Rpc.setRequestTimeout(properties,
                TimeDuration.valueOf(cfg.rpcRequestTimeout().toSeconds(), TimeUnit.SECONDS));

        this.delegate = org.apache.ratis.client.RaftClient.newBuilder()
                .setProperties(properties)
                .setRaftGroup(group)
                .build();
    }

    /**
     * Send a write command through Raft. The payload is committed to the log and
     * applied on every replica; this method returns the leader-side apply result.
     */
    public ByteString submit(ByteString payload) throws IOException {
        final RaftClientReply reply = delegate.io().send(Message.valueOf(payload));
        if (!reply.isSuccess()) {
            throw new IOException("raft submit failed: " + reply);
        }
        return reply.getMessage().getContent();
    }

    /**
     * Send a read-only query that bypasses the log. Routed to the leader by default.
     */
    public ByteString query(ByteString payload) throws IOException {
        final RaftClientReply reply = delegate.io().sendReadOnly(Message.valueOf(payload));
        if (!reply.isSuccess()) {
            throw new IOException("raft query failed: " + reply);
        }
        return reply.getMessage().getContent();
    }

    @Override
    public void close() {
        try {
            delegate.close();
        } catch (IOException e) {
            log.warn("error closing raft client: {}", e.toString());
        }
    }
}
