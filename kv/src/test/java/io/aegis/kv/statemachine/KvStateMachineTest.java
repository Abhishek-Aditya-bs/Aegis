package io.aegis.kv.statemachine;

import com.google.protobuf.ByteString;
import com.google.protobuf.InvalidProtocolBufferException;
import io.aegis.kv.proto.DeleteCmd;
import io.aegis.kv.proto.GetRequest;
import io.aegis.kv.proto.HistoryRequest;
import io.aegis.kv.proto.KvCommand;
import io.aegis.kv.proto.KvCommandResult;
import io.aegis.kv.proto.KvEvent;
import io.aegis.kv.proto.KvEventType;
import io.aegis.kv.proto.KvQuery;
import io.aegis.kv.proto.KvQueryResult;
import io.aegis.kv.proto.PutCmd;
import io.aegis.kv.proto.RangeRequest;
import org.apache.ratis.server.protocol.TermIndex;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class KvStateMachineTest {

    private KvStateMachine sm;
    private final AtomicLong index = new AtomicLong(0);
    private final List<KvEvent> events = new ArrayList<>();

    @BeforeEach
    void setUp() {
        sm = new KvStateMachine();
        sm.setEventListener(events::add);
        events.clear();
        index.set(0);
    }

    @Test
    void putCreatesEntryAtVersionOne() throws Exception {
        final KvCommandResult r = apply(put("/svc/a", "v1"), 1000);
        assertThat(r.getPut().getEntry().getVersion()).isEqualTo(1);
        assertThat(r.getPut().getEntry().getModRevision()).isEqualTo(1);
        assertThat(r.getPut().getEntry().getEpochMs()).isEqualTo(1000);
        assertThat(r.getPut().getHadPrevious()).isFalse();

        assertThat(events).singleElement().satisfies(e -> {
            assertThat(e.getType()).isEqualTo(KvEventType.PUT_EVENT);
            assertThat(e.getEntry().getKey()).isEqualTo("/svc/a");
            assertThat(e.getHadPrevious()).isFalse();
        });
    }

    @Test
    void putOverwriteBumpsVersionAndReportsPrevious() throws Exception {
        apply(put("/k", "first"), 1000);
        events.clear();
        final KvCommandResult r = apply(put("/k", "second"), 2000);

        assertThat(r.getPut().getEntry().getVersion()).isEqualTo(2);
        assertThat(r.getPut().getHadPrevious()).isTrue();
        assertThat(r.getPut().getPrevious().getValue().toStringUtf8()).isEqualTo("first");
        assertThat(events).singleElement().satisfies(e -> {
            assertThat(e.getHadPrevious()).isTrue();
            assertThat(e.getPrevious().getValue().toStringUtf8()).isEqualTo("first");
        });
    }

    @Test
    void deleteCreatesTombstone() throws Exception {
        apply(put("/k", "v"), 1000);
        events.clear();
        final KvCommandResult r = apply(deleteCmd("/k"), 2000);

        assertThat(r.getDelete().getDeleted()).isTrue();
        assertThat(r.getDelete().getTombstone().getDeleted()).isTrue();
        assertThat(r.getDelete().getTombstone().getVersion()).isEqualTo(2);
        assertThat(sm.hasLiveValue("/k")).isFalse();
        assertThat(sm.latest("/k").getDeleted()).isTrue();
        assertThat(events).singleElement()
                .satisfies(e -> assertThat(e.getType()).isEqualTo(KvEventType.DELETE_EVENT));
    }

    @Test
    void deleteOnMissingKeyIsNoOp() throws Exception {
        final KvCommandResult r = apply(deleteCmd("/ghost"), 1000);
        assertThat(r.getDelete().getDeleted()).isFalse();
        assertThat(r.getDelete().getHadPrevious()).isFalse();
        assertThat(events).isEmpty();
        assertThat(sm.keyCount()).isZero();
    }

    @Test
    void deleteOnAlreadyTombstonedIsNoOp() throws Exception {
        apply(put("/k", "v"), 1000);
        apply(deleteCmd("/k"), 2000);
        events.clear();

        final KvCommandResult r = apply(deleteCmd("/k"), 3000);
        assertThat(r.getDelete().getDeleted()).isFalse();
        assertThat(events).isEmpty();
    }

    @Test
    void putAfterDeleteContinuesVersionMonotonically() throws Exception {
        apply(put("/k", "v1"), 1000);
        apply(deleteCmd("/k"), 2000);
        final KvCommandResult r = apply(put("/k", "v2"), 3000);
        assertThat(r.getPut().getEntry().getVersion()).isEqualTo(3);
        assertThat(r.getPut().getHadPrevious()).isFalse(); // tombstone counts as absent for "previous"
    }

    @Test
    void getLatestReturnsCurrentEntry() throws Exception {
        apply(put("/k", "v"), 1000);
        final KvQueryResult r = query(KvQuery.newBuilder()
                .setGet(GetRequest.newBuilder().setKey("/k").build())
                .build());
        assertThat(r.getGet().getFound()).isTrue();
        assertThat(r.getGet().getEntry().getValue().toStringUtf8()).isEqualTo("v");
    }

    @Test
    void getMissingReturnsNotFound() throws Exception {
        final KvQueryResult r = query(KvQuery.newBuilder()
                .setGet(GetRequest.newBuilder().setKey("/nope").build())
                .build());
        assertThat(r.getGet().getFound()).isFalse();
    }

    @Test
    void getByExplicitVersionReturnsHistoricalEntry() throws Exception {
        apply(put("/k", "v1"), 1000);
        apply(put("/k", "v2"), 2000);
        apply(put("/k", "v3"), 3000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setGet(GetRequest.newBuilder().setKey("/k").setVersion(2).build())
                .build());
        assertThat(r.getGet().getFound()).isTrue();
        assertThat(r.getGet().getEntry().getValue().toStringUtf8()).isEqualTo("v2");
    }

    @Test
    void getByUnknownVersionReturnsNotFound() throws Exception {
        apply(put("/k", "v1"), 1000);
        final KvQueryResult r = query(KvQuery.newBuilder()
                .setGet(GetRequest.newBuilder().setKey("/k").setVersion(99).build())
                .build());
        assertThat(r.getGet().getFound()).isFalse();
    }

    @Test
    void rangeReturnsEntriesUnderPrefix() throws Exception {
        apply(put("/svc/a", "1"), 1000);
        apply(put("/svc/b", "2"), 1000);
        apply(put("/other/c", "3"), 1000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setRange(RangeRequest.newBuilder().setKeyPrefix("/svc/").build())
                .build());
        assertThat(r.getRange().getEntriesList())
                .extracting(e -> e.getKey())
                .containsExactly("/svc/a", "/svc/b");
    }

    @Test
    void rangeHonorsLimit() throws Exception {
        apply(put("/k1", "1"), 1000);
        apply(put("/k2", "2"), 1000);
        apply(put("/k3", "3"), 1000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setRange(RangeRequest.newBuilder().setKeyPrefix("/k").setLimit(2).build())
                .build());
        assertThat(r.getRange().getEntriesCount()).isEqualTo(2);
    }

    @Test
    void rangeExcludesTombstonedByDefault() throws Exception {
        apply(put("/a", "1"), 1000);
        apply(put("/b", "2"), 1000);
        apply(deleteCmd("/a"), 2000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setRange(RangeRequest.newBuilder().setKeyPrefix("/").build())
                .build());
        assertThat(r.getRange().getEntriesList())
                .extracting(e -> e.getKey())
                .containsExactly("/b");
    }

    @Test
    void rangeIncludesTombstonedWhenRequested() throws Exception {
        apply(put("/a", "1"), 1000);
        apply(deleteCmd("/a"), 2000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setRange(RangeRequest.newBuilder().setKeyPrefix("/").setIncludeDeleted(true).build())
                .build());
        assertThat(r.getRange().getEntriesList())
                .singleElement()
                .satisfies(e -> {
                    assertThat(e.getKey()).isEqualTo("/a");
                    assertThat(e.getDeleted()).isTrue();
                });
    }

    @Test
    void rangeWithEmptyPrefixReturnsAllKeys() throws Exception {
        apply(put("a", "1"), 1000);
        apply(put("z", "2"), 1000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setRange(RangeRequest.newBuilder().setKeyPrefix("").build())
                .build());
        assertThat(r.getRange().getEntriesCount()).isEqualTo(2);
    }

    @Test
    void historyReturnsAllVersionsNewestFirst() throws Exception {
        apply(put("/k", "v1"), 1000);
        apply(put("/k", "v2"), 2000);
        apply(put("/k", "v3"), 3000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setHistory(HistoryRequest.newBuilder().setKey("/k").build())
                .build());

        assertThat(r.getHistory().getEntriesList())
                .extracting(e -> e.getValue().toStringUtf8())
                .containsExactly("v3", "v2", "v1");
    }

    @Test
    void historyHonorsLimit() throws Exception {
        apply(put("/k", "v1"), 1000);
        apply(put("/k", "v2"), 2000);
        apply(put("/k", "v3"), 3000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setHistory(HistoryRequest.newBuilder().setKey("/k").setLimit(2).build())
                .build());

        assertThat(r.getHistory().getEntriesList())
                .extracting(e -> e.getValue().toStringUtf8())
                .containsExactly("v3", "v2");
    }

    @Test
    void historyOnMissingKeyReturnsEmpty() throws Exception {
        final KvQueryResult r = query(KvQuery.newBuilder()
                .setHistory(HistoryRequest.newBuilder().setKey("/nope").build())
                .build());
        assertThat(r.getHistory().getEntriesCount()).isZero();
    }

    @Test
    void historyBoundDropsOldestEntries() throws Exception {
        sm.setMaxHistoryPerKey(3);
        apply(put("/k", "v1"), 1000);
        apply(put("/k", "v2"), 2000);
        apply(put("/k", "v3"), 3000);
        apply(put("/k", "v4"), 4000);

        final KvQueryResult r = query(KvQuery.newBuilder()
                .setHistory(HistoryRequest.newBuilder().setKey("/k").build())
                .build());
        assertThat(r.getHistory().getEntriesList())
                .extracting(e -> e.getValue().toStringUtf8())
                .containsExactly("v4", "v3", "v2");
    }

    @Test
    void snapshotAndRestoreRoundTrip(@TempDir Path tmp) throws Exception {
        apply(put("/a", "1"), 1000);
        apply(put("/b", "2"), 1000);
        apply(put("/a", "1b"), 2000);
        apply(deleteCmd("/b"), 3000);

        final Path snap = tmp.resolve("snap.bin");
        sm.takeSnapshot(snap);

        final KvStateMachine restored = new KvStateMachine();
        restored.restoreSnapshot(snap);

        assertThat(restored.latest("/a").getValue().toStringUtf8()).isEqualTo("1b");
        assertThat(restored.latest("/b").getDeleted()).isTrue();
        assertThat(restored.keyCount()).isEqualTo(2);
    }

    @Test
    void applyOnMalformedPayloadThrows() {
        assertThatThrownBy(() -> sm.apply(
                TermIndex.valueOf(1, 1),
                org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFromUtf8("garbage")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void queryOnMalformedPayloadThrows() {
        assertThatThrownBy(() -> sm.query(
                org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFromUtf8("garbage")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void emptyCommandIsRejected() {
        assertThatThrownBy(() -> apply(KvCommand.newBuilder().setLeaderTimestampMs(1).build(), 1))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void prefixUpperBoundIncrementsLastCodeUnit() {
        assertThat(KvStateMachine.prefixUpperBound("a")).isEqualTo("b");
        assertThat(KvStateMachine.prefixUpperBound("/svc/")).isEqualTo("/svc0");
        assertThat(KvStateMachine.prefixUpperBound("abc")).isEqualTo("abd");
    }

    @Test
    void setMaxHistoryPerKeyRejectsNegative() {
        assertThatThrownBy(() -> sm.setMaxHistoryPerKey(-1))
                .isInstanceOf(IllegalArgumentException.class);
    }

    // --- helpers ---------------------------------------------------------

    private KvCommand put(String key, String value) {
        return KvCommand.newBuilder()
                .setPut(PutCmd.newBuilder().setKey(key).setValue(ByteString.copyFromUtf8(value)).build())
                .build();
    }

    private KvCommand deleteCmd(String key) {
        return KvCommand.newBuilder()
                .setDelete(DeleteCmd.newBuilder().setKey(key).build())
                .build();
    }

    private KvCommandResult apply(KvCommand cmd, long now) throws InvalidProtocolBufferException {
        final KvCommand stamped = cmd.toBuilder().setLeaderTimestampMs(now).build();
        final long i = index.incrementAndGet();
        final TermIndex ti = TermIndex.valueOf(1, i);
        final var payload = org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(stamped.toByteArray());
        final var result = sm.apply(ti, payload);
        return KvCommandResult.parseFrom(result.toByteArray());
    }

    private KvQueryResult query(KvQuery q) throws InvalidProtocolBufferException {
        final var result = sm.query(
                org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(q.toByteArray()));
        return KvQueryResult.parseFrom(result.toByteArray());
    }
}
