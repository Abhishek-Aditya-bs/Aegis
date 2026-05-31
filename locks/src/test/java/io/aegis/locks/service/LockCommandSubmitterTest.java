package io.aegis.locks.service;

import io.aegis.core.raft.RaftClient;
import io.aegis.locks.proto.AcquireLockCmd;
import io.aegis.locks.proto.AcquireLockResponse;
import io.aegis.locks.proto.AcquireOutcome;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.LockCommandResult;
import io.aegis.locks.proto.LockQuery;
import io.aegis.locks.proto.LockQueryResult;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;

import java.io.IOException;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class LockCommandSubmitterTest {

    @Test
    void stampsLeaderTimestampFromInjectedClock() throws Exception {
        final RaftClient client = mock(RaftClient.class);
        final ArgumentCaptor<ByteString> captor = ArgumentCaptor.forClass(ByteString.class);

        final var fixed = Clock.fixed(Instant.ofEpochMilli(123_456L), ZoneOffset.UTC);
        final LockCommandSubmitter sub = new LockCommandSubmitter(client, fixed);

        final LockCommand original = LockCommand.newBuilder()
                .setLeaderTimestampMs(0)
                .setAcquire(AcquireLockCmd.newBuilder().setName("L").setSessionId("s").build())
                .build();
        when(client.submit(captor.capture()))
                .thenReturn(ByteString.copyFrom(LockCommandResult.newBuilder()
                        .setAcquire(AcquireLockResponse.newBuilder()
                                .setOutcome(AcquireOutcome.ACQUIRED).build())
                        .build()
                        .toByteArray()));

        final LockCommandResult result = sub.submit(original);
        assertThat(result.getAcquire().getOutcome()).isEqualTo(AcquireOutcome.ACQUIRED);

        final LockCommand sent = LockCommand.parseFrom(captor.getValue().toByteArray());
        assertThat(sent.getLeaderTimestampMs()).isEqualTo(123_456L);
    }

    @Test
    void wrapsMalformedReplyAsIOException() throws Exception {
        final RaftClient client = mock(RaftClient.class);
        when(client.submit(any())).thenReturn(ByteString.copyFromUtf8("garbage"));
        final LockCommandSubmitter sub = new LockCommandSubmitter(client);
        assertThatThrownBy(() -> sub.submit(LockCommand.getDefaultInstance()))
                .isInstanceOf(IOException.class);
    }

    @Test
    void queryDelegatesToRaftClient() throws Exception {
        final RaftClient client = mock(RaftClient.class);
        when(client.query(any())).thenReturn(ByteString.copyFrom(
                LockQueryResult.getDefaultInstance().toByteArray()));
        final LockCommandSubmitter sub = new LockCommandSubmitter(client);
        final LockQueryResult res = sub.query(LockQuery.getDefaultInstance());
        assertThat(res).isNotNull();
    }
}
