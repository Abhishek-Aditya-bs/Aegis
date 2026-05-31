package io.aegis.locks.statemachine;

import com.google.protobuf.InvalidProtocolBufferException;
import io.aegis.locks.proto.AcquireLockCmd;
import io.aegis.locks.proto.AcquireOutcome;
import io.aegis.locks.proto.CloseSessionCmd;
import io.aegis.locks.proto.CreateSessionCmd;
import io.aegis.locks.proto.GetLockRequest;
import io.aegis.locks.proto.GetSessionRequest;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.LockCommandResult;
import io.aegis.locks.proto.LockEvent;
import io.aegis.locks.proto.LockEventType;
import io.aegis.locks.proto.LockQuery;
import io.aegis.locks.proto.LockQueryResult;
import io.aegis.locks.proto.ReleaseLockCmd;
import io.aegis.locks.proto.ReleaseOutcome;
import io.aegis.locks.proto.RenewLeaseCmd;
import io.aegis.locks.proto.TickCmd;
import org.apache.ratis.server.protocol.TermIndex;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class LockStateMachineTest {

    private LockStateMachine sm;
    private final AtomicLong index = new AtomicLong(0);
    private final List<LockEvent> events = new ArrayList<>();

    @BeforeEach
    void setUp() {
        sm = new LockStateMachine();
        sm.setEventListener(events::add);
        events.clear();
        index.set(0);
    }

    @Test
    void createSessionStoresIt() throws Exception {
        final LockCommandResult result = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1000)
                .setCreateSession(CreateSessionCmd.newBuilder()
                        .setSessionId("s1")
                        .setTtlMs(5000)
                        .build())
                .build());

        assertThat(result.getCreateSession().getSessionId()).isEqualTo("s1");
        assertThat(result.getCreateSession().getExpiryEpochMs()).isEqualTo(6000);
        assertThat(sm.hasSession("s1")).isTrue();
    }

    @Test
    void acquireWithoutSessionFails() throws Exception {
        final LockCommandResult result = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1000)
                .setAcquire(AcquireLockCmd.newBuilder()
                        .setName("L")
                        .setSessionId("ghost")
                        .build())
                .build());
        assertThat(result.getAcquire().getOutcome()).isEqualTo(AcquireOutcome.NO_SESSION);
        assertThat(sm.lockSnapshot("L")).isNull();
    }

    @Test
    void acquireSucceedsAndEmitsEvent() throws Exception {
        createSession("s1", 5000, 1000);
        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1500)
                .setAcquire(AcquireLockCmd.newBuilder()
                        .setName("L")
                        .setSessionId("s1")
                        .build())
                .build());

        assertThat(r.getAcquire().getOutcome()).isEqualTo(AcquireOutcome.ACQUIRED);
        assertThat(r.getAcquire().getHolderSessionId()).isEqualTo("s1");
        assertThat(sm.lockSnapshot("L").sessionId).isEqualTo("s1");

        assertThat(events).hasSize(1);
        assertThat(events.getFirst().getType()).isEqualTo(LockEventType.ACQUIRED_EVENT);
        assertThat(events.getFirst().getName()).isEqualTo("L");
    }

    @Test
    void reacquireBySameSessionReportsAlreadyHeld() throws Exception {
        createSession("s1", 5000, 1000);
        acquireLock("L", "s1", 1100);

        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1200)
                .setAcquire(AcquireLockCmd.newBuilder()
                        .setName("L")
                        .setSessionId("s1")
                        .build())
                .build());

        assertThat(r.getAcquire().getOutcome()).isEqualTo(AcquireOutcome.ALREADY_HELD_BY_SESSION);
    }

    @Test
    void contendingSessionGetsHeldByOther() throws Exception {
        createSession("s1", 5000, 1000);
        createSession("s2", 5000, 1000);
        acquireLock("L", "s1", 1100);

        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1200)
                .setAcquire(AcquireLockCmd.newBuilder()
                        .setName("L")
                        .setSessionId("s2")
                        .build())
                .build());

        assertThat(r.getAcquire().getOutcome()).isEqualTo(AcquireOutcome.HELD_BY_OTHER);
        assertThat(r.getAcquire().getHolderSessionId()).isEqualTo("s1");
    }

    @Test
    void releaseByHolderSucceedsAndEmitsEvent() throws Exception {
        createSession("s1", 5000, 1000);
        acquireLock("L", "s1", 1100);
        events.clear();

        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1200)
                .setRelease(ReleaseLockCmd.newBuilder()
                        .setName("L")
                        .setSessionId("s1")
                        .build())
                .build());

        assertThat(r.getRelease().getOutcome()).isEqualTo(ReleaseOutcome.RELEASED);
        assertThat(sm.lockSnapshot("L")).isNull();
        assertThat(events).singleElement()
                .satisfies(e -> assertThat(e.getType()).isEqualTo(LockEventType.RELEASED_EVENT));
    }

    @Test
    void releaseByDifferentSessionIsRejected() throws Exception {
        createSession("s1", 5000, 1000);
        createSession("s2", 5000, 1000);
        acquireLock("L", "s1", 1100);

        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1200)
                .setRelease(ReleaseLockCmd.newBuilder()
                        .setName("L")
                        .setSessionId("s2")
                        .build())
                .build());

        assertThat(r.getRelease().getOutcome()).isEqualTo(ReleaseOutcome.NOT_HELD_BY_SESSION);
        assertThat(sm.lockSnapshot("L").sessionId).isEqualTo("s1");
    }

    @Test
    void releaseUnheldReportsNotHeld() throws Exception {
        createSession("s1", 5000, 1000);
        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1200)
                .setRelease(ReleaseLockCmd.newBuilder()
                        .setName("ghost")
                        .setSessionId("s1")
                        .build())
                .build());
        assertThat(r.getRelease().getOutcome()).isEqualTo(ReleaseOutcome.NOT_HELD);
    }

    @Test
    void renewLeaseExtendsExpiry() throws Exception {
        createSession("s1", 5000, 1000);
        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(3000)
                .setRenewLease(RenewLeaseCmd.newBuilder().setSessionId("s1").build())
                .build());

        assertThat(r.getRenewLease().getFound()).isTrue();
        assertThat(r.getRenewLease().getExpiryEpochMs()).isEqualTo(8000);
    }

    @Test
    void renewLeaseOnUnknownSessionReturnsNotFound() throws Exception {
        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(3000)
                .setRenewLease(RenewLeaseCmd.newBuilder().setSessionId("nope").build())
                .build());
        assertThat(r.getRenewLease().getFound()).isFalse();
    }

    @Test
    void tickExpiresSessionsAndReleasesLocks() throws Exception {
        createSession("s1", 5000, 1000);
        createSession("s2", 10_000, 1000);
        acquireLock("LA", "s1", 1100);
        acquireLock("LB", "s2", 1100);
        events.clear();

        // Now=7000 -> s1 expires (expiry 6000), s2 still alive (expiry 11000)
        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(7000)
                .setTick(TickCmd.getDefaultInstance())
                .build());

        assertThat(r.getTick().getSessionsExpired()).isEqualTo(1);
        assertThat(r.getTick().getLocksReleased()).isEqualTo(1);
        assertThat(sm.hasSession("s1")).isFalse();
        assertThat(sm.hasSession("s2")).isTrue();
        assertThat(sm.lockSnapshot("LA")).isNull();
        assertThat(sm.lockSnapshot("LB")).isNotNull();

        assertThat(events).singleElement().satisfies(e -> {
            assertThat(e.getType()).isEqualTo(LockEventType.EXPIRED_EVENT);
            assertThat(e.getName()).isEqualTo("LA");
        });
    }

    @Test
    void closeSessionReleasesItsLocks() throws Exception {
        createSession("s1", 5000, 1000);
        acquireLock("L1", "s1", 1100);
        acquireLock("L2", "s1", 1100);
        events.clear();

        final LockCommandResult r = apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(2000)
                .setCloseSession(CloseSessionCmd.newBuilder().setSessionId("s1").build())
                .build());

        assertThat(r.getCloseSession().getClosed()).isTrue();
        assertThat(r.getCloseSession().getLocksReleased()).isEqualTo(2);
        assertThat(sm.lockCount()).isZero();
        assertThat(sm.sessionCount()).isZero();
        assertThat(events).hasSize(2);
    }

    @Test
    void queryReturnsLockState() throws Exception {
        createSession("s1", 5000, 1000);
        acquireLock("L", "s1", 1500);

        final LockQuery q = LockQuery.newBuilder()
                .setGetLock(GetLockRequest.newBuilder().setName("L").build())
                .build();
        final LockQueryResult res = LockQueryResult.parseFrom(
                sm.query(org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(q.toByteArray()))
                        .toByteArray());

        assertThat(res.getGetLock().getHeld()).isTrue();
        assertThat(res.getGetLock().getHolderSessionId()).isEqualTo("s1");
    }

    @Test
    void queryReturnsAbsentLockAsNotHeld() throws Exception {
        final LockQuery q = LockQuery.newBuilder()
                .setGetLock(GetLockRequest.newBuilder().setName("missing").build())
                .build();
        final LockQueryResult res = LockQueryResult.parseFrom(
                sm.query(org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(q.toByteArray()))
                        .toByteArray());
        assertThat(res.getGetLock().getHeld()).isFalse();
    }

    @Test
    void queryReturnsSessionState() throws Exception {
        createSession("s1", 5000, 1000);
        final LockQuery q = LockQuery.newBuilder()
                .setGetSession(GetSessionRequest.newBuilder().setSessionId("s1").build())
                .build();
        final LockQueryResult res = LockQueryResult.parseFrom(
                sm.query(org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(q.toByteArray()))
                        .toByteArray());
        assertThat(res.getGetSession().getFound()).isTrue();
        assertThat(res.getGetSession().getExpiryEpochMs()).isEqualTo(6000);
        assertThat(res.getGetSession().getTtlMs()).isEqualTo(5000);
    }

    @Test
    void snapshotAndRestoreRoundTrip(@TempDir Path tmp) throws Exception {
        createSession("s1", 5000, 1000);
        createSession("s2", 9000, 1000);
        acquireLock("L1", "s1", 1100);
        acquireLock("L2", "s2", 1200);

        final Path snap = tmp.resolve("snap.bin");
        sm.takeSnapshot(snap);

        final LockStateMachine restored = new LockStateMachine();
        restored.restoreSnapshot(snap);

        assertThat(restored.sessionCount()).isEqualTo(2);
        assertThat(restored.lockCount()).isEqualTo(2);
        assertThat(restored.lockSnapshot("L1").sessionId).isEqualTo("s1");
        assertThat(restored.lockSnapshot("L2").sessionId).isEqualTo("s2");
        assertThat(restored.hasSession("s1")).isTrue();
        assertThat(restored.hasSession("s2")).isTrue();
    }

    @Test
    void applyOnMalformedPayloadThrows() {
        assertThatThrownBy(() -> sm.apply(
                TermIndex.valueOf(1, 1),
                org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFromUtf8("not-a-command")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void emptyCommandIsRejected() {
        assertThatThrownBy(() -> apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(1).build()))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void queryOnMalformedPayloadThrows() {
        assertThatThrownBy(() -> sm.query(
                org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFromUtf8("garbage")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    // --- helpers ---------------------------------------------------------

    private LockCommandResult apply(LockCommand cmd) throws InvalidProtocolBufferException {
        final long i = index.incrementAndGet();
        final TermIndex ti = TermIndex.valueOf(1, i);
        final var payload = org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(cmd.toByteArray());
        final var result = sm.apply(ti, payload);
        return LockCommandResult.parseFrom(result.toByteArray());
    }

    private void createSession(String id, long ttl, long now) throws Exception {
        apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(now)
                .setCreateSession(CreateSessionCmd.newBuilder().setSessionId(id).setTtlMs(ttl).build())
                .build());
    }

    private void acquireLock(String name, String sessionId, long now) throws Exception {
        apply(LockCommand.newBuilder()
                .setLeaderTimestampMs(now)
                .setAcquire(AcquireLockCmd.newBuilder().setName(name).setSessionId(sessionId).build())
                .build());
    }
}
