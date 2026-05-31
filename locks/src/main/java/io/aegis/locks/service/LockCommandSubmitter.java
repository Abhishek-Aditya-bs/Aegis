package io.aegis.locks.service;

import io.aegis.core.raft.RaftClient;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.LockCommandResult;
import io.aegis.locks.proto.LockQuery;
import io.aegis.locks.proto.LockQueryResult;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;

import java.io.IOException;
import java.time.Clock;

/**
 * Submits {@link LockCommand}s through the Raft client and decodes results.
 *
 * <p>Wall-clock time is stamped here, on the node receiving the gRPC request
 * (assumed to be — or to be forwarded to — the leader), so that every replica
 * applies the entry against the same timestamp. The submitter never reads time
 * during {@code apply}.</p>
 */
public class LockCommandSubmitter {

    private final RaftClient client;
    private final Clock clock;

    public LockCommandSubmitter(RaftClient client) {
        this(client, Clock.systemUTC());
    }

    public LockCommandSubmitter(RaftClient client, Clock clock) {
        this.client = client;
        this.clock = clock;
    }

    /**
     * Submit a command. The {@code leader_timestamp_ms} field is overwritten with
     * the current {@link Clock} reading just before submission.
     */
    public LockCommandResult submit(LockCommand command) throws IOException {
        final LockCommand stamped = command.toBuilder()
                .setLeaderTimestampMs(clock.millis())
                .build();
        final ByteString payload = ByteString.copyFrom(stamped.toByteArray());
        final ByteString reply = client.submit(payload);
        try {
            return LockCommandResult.parseFrom(reply.toByteArray());
        } catch (com.google.protobuf.InvalidProtocolBufferException e) {
            throw new IOException("malformed LockCommandResult from Raft", e);
        }
    }

    /**
     * Issue a read-only query via Raft. Honors the linearizability mode of the
     * underlying client (leader-side read by default in Ratis).
     */
    public LockQueryResult query(LockQuery query) throws IOException {
        final ByteString payload = ByteString.copyFrom(query.toByteArray());
        final ByteString reply = client.query(payload);
        try {
            return LockQueryResult.parseFrom(reply.toByteArray());
        } catch (com.google.protobuf.InvalidProtocolBufferException e) {
            throw new IOException("malformed LockQueryResult from Raft", e);
        }
    }
}
