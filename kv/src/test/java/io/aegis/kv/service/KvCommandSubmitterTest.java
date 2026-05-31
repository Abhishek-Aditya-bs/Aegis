package io.aegis.kv.service;

import com.google.protobuf.ByteString;
import io.aegis.core.raft.RaftClient;
import io.aegis.kv.proto.GetRequest;
import io.aegis.kv.proto.KvCommand;
import io.aegis.kv.proto.KvCommandResult;
import io.aegis.kv.proto.KvEntry;
import io.aegis.kv.proto.KvQuery;
import io.aegis.kv.proto.KvQueryResult;
import io.aegis.kv.proto.PutCmd;
import io.aegis.kv.proto.PutResponse;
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

class KvCommandSubmitterTest {

    @Test
    void stampsLeaderTimestampFromInjectedClock() throws Exception {
        final RaftClient client = mock(RaftClient.class);
        final ArgumentCaptor<org.apache.ratis.thirdparty.com.google.protobuf.ByteString> captor =
                ArgumentCaptor.forClass(org.apache.ratis.thirdparty.com.google.protobuf.ByteString.class);

        final var fixed = Clock.fixed(Instant.ofEpochMilli(987_654L), ZoneOffset.UTC);
        final KvCommandSubmitter sub = new KvCommandSubmitter(client, fixed);

        final KvCommand original = KvCommand.newBuilder()
                .setLeaderTimestampMs(0)
                .setPut(PutCmd.newBuilder()
                        .setKey("k").setValue(ByteString.copyFromUtf8("v"))
                        .build())
                .build();

        final byte[] replyBytes = KvCommandResult.newBuilder()
                .setPut(PutResponse.newBuilder()
                        .setEntry(KvEntry.newBuilder().setKey("k").setVersion(1).build())
                        .build())
                .build()
                .toByteArray();
        when(client.submit(captor.capture()))
                .thenReturn(org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(replyBytes));

        final KvCommandResult result = sub.submit(original);
        assertThat(result.getPut().getEntry().getKey()).isEqualTo("k");

        final KvCommand sent = KvCommand.parseFrom(captor.getValue().toByteArray());
        assertThat(sent.getLeaderTimestampMs()).isEqualTo(987_654L);
    }

    @Test
    void wrapsMalformedReplyAsIOException() throws Exception {
        final RaftClient client = mock(RaftClient.class);
        when(client.submit(any())).thenReturn(
                org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFromUtf8("garbage"));
        final KvCommandSubmitter sub = new KvCommandSubmitter(client);
        assertThatThrownBy(() -> sub.submit(KvCommand.getDefaultInstance()))
                .isInstanceOf(IOException.class);
    }

    @Test
    void queryDelegatesToRaftClient() throws Exception {
        final RaftClient client = mock(RaftClient.class);
        when(client.query(any())).thenReturn(
                org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(
                        KvQueryResult.getDefaultInstance().toByteArray()));
        final KvCommandSubmitter sub = new KvCommandSubmitter(client);
        final KvQueryResult res = sub.query(KvQuery.newBuilder()
                .setGet(GetRequest.newBuilder().setKey("k").build()).build());
        assertThat(res).isNotNull();
    }

}
