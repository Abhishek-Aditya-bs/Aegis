package io.aegis.kv.service;

import com.google.protobuf.InvalidProtocolBufferException;
import io.aegis.core.raft.RaftClient;
import io.aegis.kv.proto.KvCommand;
import io.aegis.kv.proto.KvCommandResult;
import io.aegis.kv.proto.KvQuery;
import io.aegis.kv.proto.KvQueryResult;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;

import java.io.IOException;
import java.time.Clock;

/**
 * Submits {@link KvCommand}s through the Raft client and decodes the
 * {@link KvCommandResult} envelope.
 *
 * <p>Wall-clock time is stamped here, before the command enters the Raft log,
 * so every replica applies the entry against the same timestamp. The state
 * machine never reads wall-clock time during {@code apply}.</p>
 */
public class KvCommandSubmitter {

    private final RaftClient client;
    private final Clock clock;

    public KvCommandSubmitter(RaftClient client) {
        this(client, Clock.systemUTC());
    }

    public KvCommandSubmitter(RaftClient client, Clock clock) {
        this.client = client;
        this.clock = clock;
    }

    public KvCommandResult submit(KvCommand command) throws IOException {
        final KvCommand stamped = command.toBuilder()
                .setLeaderTimestampMs(clock.millis())
                .build();
        final ByteString payload = ByteString.copyFrom(stamped.toByteArray());
        final ByteString reply = client.submit(payload);
        try {
            return KvCommandResult.parseFrom(reply.toByteArray());
        } catch (InvalidProtocolBufferException e) {
            throw new IOException("malformed KvCommandResult from Raft", e);
        }
    }

    public KvQueryResult query(KvQuery q) throws IOException {
        final ByteString payload = ByteString.copyFrom(q.toByteArray());
        final ByteString reply = client.query(payload);
        try {
            return KvQueryResult.parseFrom(reply.toByteArray());
        } catch (InvalidProtocolBufferException e) {
            throw new IOException("malformed KvQueryResult from Raft", e);
        }
    }
}
