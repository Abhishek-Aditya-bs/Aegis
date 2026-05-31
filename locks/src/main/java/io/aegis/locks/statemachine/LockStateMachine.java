package io.aegis.locks.statemachine;

import com.google.protobuf.InvalidProtocolBufferException;
import io.aegis.core.statemachine.AegisStateMachine;
import io.aegis.locks.service.LockMetrics;
import io.aegis.locks.proto.AcquireLockResponse;
import io.aegis.locks.proto.AcquireOutcome;
import io.aegis.locks.proto.CloseSessionResponse;
import io.aegis.locks.proto.CreateSessionResponse;
import io.aegis.locks.proto.GetLockResponse;
import io.aegis.locks.proto.GetSessionResponse;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.LockCommandResult;
import io.aegis.locks.proto.LockEvent;
import io.aegis.locks.proto.LockEventType;
import io.aegis.locks.proto.LockQuery;
import io.aegis.locks.proto.LockQueryResult;
import io.aegis.locks.proto.LockSnapshot;
import io.aegis.locks.proto.LockSnapshotEntry;
import io.aegis.locks.proto.ReleaseLockResponse;
import io.aegis.locks.proto.ReleaseOutcome;
import io.aegis.locks.proto.RenewLeaseResponse;
import io.aegis.locks.proto.SessionSnapshot;
import io.aegis.locks.proto.TickResult;
import org.apache.ratis.server.protocol.TermIndex;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.locks.ReentrantReadWriteLock;
import java.util.function.Consumer;

/**
 * Deterministic state machine for AEGIS locks + leases.
 *
 * <h3>Determinism contract</h3>
 * Every command carries {@code leader_timestamp_ms} stamped by the leader before
 * the entry is appended to the log. The state machine only reads time from that
 * field, never from {@link System#currentTimeMillis()}. This is what makes session
 * TTL math reproducible across replicas.
 *
 * <h3>Events</h3>
 * Applies emit {@link LockEvent}s describing what changed. The state machine
 * forwards events to an optional listener registered via {@link #setEventListener(Consumer)};
 * the listener is invoked on every replica (so watch streams remain available
 * even after a leader failover binds new watchers).
 */
public class LockStateMachine extends AegisStateMachine {

    private static final Logger log = LoggerFactory.getLogger(LockStateMachine.class);

    private final ReentrantReadWriteLock rwLock = new ReentrantReadWriteLock();
    private final Map<String, Session> sessions = new HashMap<>();
    private final Map<String, Lock> locks = new HashMap<>();

    private volatile Consumer<LockEvent> eventListener = e -> { };
    private volatile LockMetrics metrics = LockMetrics.NOOP;

    public void setEventListener(Consumer<LockEvent> listener) {
        this.eventListener = (listener != null) ? listener : (e -> { });
    }

    public void setMetrics(LockMetrics metrics) {
        this.metrics = (metrics != null) ? metrics : LockMetrics.NOOP;
    }

    // ------------------------------------------------------------------
    // AegisStateMachine hooks
    // ------------------------------------------------------------------

    @Override
    protected ByteString apply(TermIndex termIndex, ByteString payload) {
        final LockCommand command;
        try {
            command = LockCommand.parseFrom(payload.toByteArray());
        } catch (InvalidProtocolBufferException e) {
            throw new IllegalArgumentException("malformed LockCommand at " + termIndex, e);
        }

        final long now = command.getLeaderTimestampMs();
        rwLock.writeLock().lock();
        try {
            final LockCommandResult result = switch (command.getCommandCase()) {
                case CREATE_SESSION -> applyCreateSession(command, now);
                case RENEW_LEASE -> applyRenewLease(command, now);
                case CLOSE_SESSION -> applyCloseSession(command, now);
                case ACQUIRE -> applyAcquire(command, termIndex, now);
                case RELEASE -> applyRelease(command, now);
                case TICK -> applyTick(now);
                case COMMAND_NOT_SET -> throw new IllegalArgumentException("empty LockCommand at " + termIndex);
            };
            result.getEmittedEventsList().forEach(this::dispatchEvent);
            return ByteString.copyFrom(result.toByteArray());
        } finally {
            rwLock.writeLock().unlock();
        }
    }

    @Override
    protected ByteString query(ByteString queryPayload) {
        final LockQuery q;
        try {
            q = LockQuery.parseFrom(queryPayload.toByteArray());
        } catch (InvalidProtocolBufferException e) {
            throw new IllegalArgumentException("malformed LockQuery", e);
        }

        rwLock.readLock().lock();
        try {
            final LockQueryResult.Builder result = LockQueryResult.newBuilder();
            switch (q.getQueryCase()) {
                case GET_LOCK -> {
                    final Lock lock = locks.get(q.getGetLock().getName());
                    result.setGetLock(lock == null
                            ? GetLockResponse.newBuilder().setHeld(false).build()
                            : GetLockResponse.newBuilder()
                                    .setHeld(true)
                                    .setHolderSessionId(lock.sessionId)
                                    .setFencingToken(lock.fencingToken)
                                    .setAcquiredEpochMs(lock.acquiredEpochMs)
                                    .build());
                }
                case GET_SESSION -> {
                    final Session s = sessions.get(q.getGetSession().getSessionId());
                    result.setGetSession(s == null
                            ? GetSessionResponse.newBuilder().setFound(false).build()
                            : GetSessionResponse.newBuilder()
                                    .setFound(true)
                                    .setExpiryEpochMs(s.expiryEpochMs)
                                    .setTtlMs(s.ttlMs)
                                    .build());
                }
                case QUERY_NOT_SET -> throw new IllegalArgumentException("empty LockQuery");
            }
            return ByteString.copyFrom(result.build().toByteArray());
        } finally {
            rwLock.readLock().unlock();
        }
    }

    @Override
    protected void takeSnapshot(Path target) throws IOException {
        rwLock.readLock().lock();
        try {
            final LockSnapshot.Builder b = LockSnapshot.newBuilder();
            final TermIndex last = getLastAppliedTermIndex();
            if (last != null) {
                b.setLastAppliedTerm(last.getTerm()).setLastAppliedIndex(last.getIndex());
            }
            sessions.values().stream()
                    .sorted(Comparator.comparing(s -> s.sessionId))
                    .forEach(s -> b.addSessions(SessionSnapshot.newBuilder()
                            .setSessionId(s.sessionId)
                            .setTtlMs(s.ttlMs)
                            .setExpiryEpochMs(s.expiryEpochMs)
                            .build()));
            locks.values().stream()
                    .sorted(Comparator.comparing(l -> l.name))
                    .forEach(l -> b.addLocks(LockSnapshotEntry.newBuilder()
                            .setName(l.name)
                            .setSessionId(l.sessionId)
                            .setFencingToken(l.fencingToken)
                            .setAcquiredEpochMs(l.acquiredEpochMs)
                            .build()));
            Files.write(target, b.build().toByteArray());
        } finally {
            rwLock.readLock().unlock();
        }
    }

    @Override
    protected void restoreSnapshot(Path source) throws IOException {
        final byte[] bytes = Files.readAllBytes(source);
        final LockSnapshot snap = LockSnapshot.parseFrom(bytes);
        rwLock.writeLock().lock();
        try {
            sessions.clear();
            locks.clear();
            snap.getSessionsList().forEach(s -> sessions.put(s.getSessionId(),
                    new Session(s.getSessionId(), s.getTtlMs(), s.getExpiryEpochMs())));
            snap.getLocksList().forEach(l -> locks.put(l.getName(),
                    new Lock(l.getName(), l.getSessionId(), l.getFencingToken(), l.getAcquiredEpochMs())));
        } finally {
            rwLock.writeLock().unlock();
        }
    }

    // ------------------------------------------------------------------
    // Read-only helpers (callable from tests or in-process inspectors)
    // ------------------------------------------------------------------

    public boolean hasSession(String sessionId) {
        rwLock.readLock().lock();
        try {
            return sessions.containsKey(sessionId);
        } finally {
            rwLock.readLock().unlock();
        }
    }

    public Lock lockSnapshot(String name) {
        rwLock.readLock().lock();
        try {
            return locks.get(name);
        } finally {
            rwLock.readLock().unlock();
        }
    }

    public int sessionCount() {
        rwLock.readLock().lock();
        try {
            return sessions.size();
        } finally {
            rwLock.readLock().unlock();
        }
    }

    public int lockCount() {
        rwLock.readLock().lock();
        try {
            return locks.size();
        } finally {
            rwLock.readLock().unlock();
        }
    }

    // ------------------------------------------------------------------
    // Command handlers
    // ------------------------------------------------------------------

    private LockCommandResult applyCreateSession(LockCommand cmd, long now) {
        final String sessionId = cmd.getCreateSession().getSessionId();
        final long ttlMs = cmd.getCreateSession().getTtlMs();
        final long expiry = now + ttlMs;
        sessions.put(sessionId, new Session(sessionId, ttlMs, expiry));
        log.debug("session created id={} ttl={} expiry={}", sessionId, ttlMs, expiry);
        return LockCommandResult.newBuilder()
                .setCreateSession(CreateSessionResponse.newBuilder()
                        .setSessionId(sessionId)
                        .setExpiryEpochMs(expiry)
                        .setTtlMs(ttlMs)
                        .build())
                .build();
    }

    private LockCommandResult applyRenewLease(LockCommand cmd, long now) {
        final String sessionId = cmd.getRenewLease().getSessionId();
        final Session s = sessions.get(sessionId);
        if (s == null) {
            return LockCommandResult.newBuilder()
                    .setRenewLease(RenewLeaseResponse.newBuilder().setFound(false).build())
                    .build();
        }
        s.expiryEpochMs = now + s.ttlMs;
        metrics.recordRenewal();
        return LockCommandResult.newBuilder()
                .setRenewLease(RenewLeaseResponse.newBuilder()
                        .setFound(true)
                        .setExpiryEpochMs(s.expiryEpochMs)
                        .build())
                .build();
    }

    private LockCommandResult applyCloseSession(LockCommand cmd, long now) {
        final String sessionId = cmd.getCloseSession().getSessionId();
        final boolean removed = sessions.remove(sessionId) != null;
        final List<LockEvent> events = new ArrayList<>();
        final int released = releaseLocksOwnedBy(sessionId, now, LockEventType.RELEASED_EVENT, events);
        return LockCommandResult.newBuilder()
                .setCloseSession(CloseSessionResponse.newBuilder()
                        .setClosed(removed)
                        .setLocksReleased(released)
                        .build())
                .addAllEmittedEvents(events)
                .build();
    }

    private LockCommandResult applyAcquire(LockCommand cmd, TermIndex ti, long now) {
        final String name = cmd.getAcquire().getName();
        final String sessionId = cmd.getAcquire().getSessionId();

        if (!sessions.containsKey(sessionId)) {
            return LockCommandResult.newBuilder()
                    .setAcquire(AcquireLockResponse.newBuilder()
                            .setOutcome(AcquireOutcome.NO_SESSION)
                            .build())
                    .build();
        }

        final Lock existing = locks.get(name);
        if (existing != null) {
            if (existing.sessionId.equals(sessionId)) {
                return LockCommandResult.newBuilder()
                        .setAcquire(AcquireLockResponse.newBuilder()
                                .setOutcome(AcquireOutcome.ALREADY_HELD_BY_SESSION)
                                .setHolderSessionId(sessionId)
                                .setFencingToken(existing.fencingToken)
                                .build())
                        .build();
            }
            return LockCommandResult.newBuilder()
                    .setAcquire(AcquireLockResponse.newBuilder()
                            .setOutcome(AcquireOutcome.HELD_BY_OTHER)
                            .setHolderSessionId(existing.sessionId)
                            .setFencingToken(existing.fencingToken)
                            .build())
                    .build();
        }

        final long token = ti.getIndex();
        locks.put(name, new Lock(name, sessionId, token, now));
        return LockCommandResult.newBuilder()
                .setAcquire(AcquireLockResponse.newBuilder()
                        .setOutcome(AcquireOutcome.ACQUIRED)
                        .setHolderSessionId(sessionId)
                        .setFencingToken(token)
                        .build())
                .addEmittedEvents(LockEvent.newBuilder()
                        .setType(LockEventType.ACQUIRED_EVENT)
                        .setName(name)
                        .setHolderSessionId(sessionId)
                        .setFencingToken(token)
                        .setTimestampEpochMs(now)
                        .build())
                .build();
    }

    private LockCommandResult applyRelease(LockCommand cmd, long now) {
        final String name = cmd.getRelease().getName();
        final String sessionId = cmd.getRelease().getSessionId();
        final Lock existing = locks.get(name);
        if (existing == null) {
            return LockCommandResult.newBuilder()
                    .setRelease(ReleaseLockResponse.newBuilder()
                            .setOutcome(ReleaseOutcome.NOT_HELD)
                            .build())
                    .build();
        }
        if (!existing.sessionId.equals(sessionId)) {
            return LockCommandResult.newBuilder()
                    .setRelease(ReleaseLockResponse.newBuilder()
                            .setOutcome(ReleaseOutcome.NOT_HELD_BY_SESSION)
                            .build())
                    .build();
        }
        locks.remove(name);
        return LockCommandResult.newBuilder()
                .setRelease(ReleaseLockResponse.newBuilder()
                        .setOutcome(ReleaseOutcome.RELEASED)
                        .build())
                .addEmittedEvents(LockEvent.newBuilder()
                        .setType(LockEventType.RELEASED_EVENT)
                        .setName(name)
                        .setHolderSessionId(sessionId)
                        .setFencingToken(existing.fencingToken)
                        .setTimestampEpochMs(now)
                        .build())
                .build();
    }

    private LockCommandResult applyTick(long now) {
        final List<LockEvent> events = new ArrayList<>();
        int expired = 0;
        int releasedLocks = 0;
        final List<String> expiredSessionIds = new ArrayList<>();
        for (Session s : sessions.values()) {
            if (s.expiryEpochMs <= now) {
                expiredSessionIds.add(s.sessionId);
            }
        }
        for (String sid : expiredSessionIds) {
            sessions.remove(sid);
            expired++;
            releasedLocks += releaseLocksOwnedBy(sid, now, LockEventType.EXPIRED_EVENT, events);
        }
        metrics.recordExpirations(expired);
        metrics.recordLocksReleasedByExpiry(releasedLocks);
        return LockCommandResult.newBuilder()
                .setTick(TickResult.newBuilder()
                        .setSessionsExpired(expired)
                        .setLocksReleased(releasedLocks)
                        .build())
                .addAllEmittedEvents(events)
                .build();
    }

    private int releaseLocksOwnedBy(String sessionId, long now, LockEventType evtType, List<LockEvent> events) {
        int n = 0;
        final List<String> names = new ArrayList<>();
        for (Lock l : locks.values()) {
            if (l.sessionId.equals(sessionId)) {
                names.add(l.name);
            }
        }
        for (String name : names) {
            final Lock l = locks.remove(name);
            if (l != null) {
                n++;
                events.add(LockEvent.newBuilder()
                        .setType(evtType)
                        .setName(name)
                        .setHolderSessionId(sessionId)
                        .setFencingToken(l.fencingToken)
                        .setTimestampEpochMs(now)
                        .build());
            }
        }
        return n;
    }

    private void dispatchEvent(LockEvent e) {
        try {
            eventListener.accept(e);
        } catch (Exception ex) {
            log.warn("event listener threw: {}", ex.toString());
        }
    }

    // ------------------------------------------------------------------
    // Data classes
    // ------------------------------------------------------------------

    public static final class Session {
        public final String sessionId;
        public final long ttlMs;
        public volatile long expiryEpochMs;

        public Session(String sessionId, long ttlMs, long expiryEpochMs) {
            this.sessionId = sessionId;
            this.ttlMs = ttlMs;
            this.expiryEpochMs = expiryEpochMs;
        }
    }

    public static final class Lock {
        public final String name;
        public final String sessionId;
        public final long fencingToken;
        public final long acquiredEpochMs;

        public Lock(String name, String sessionId, long fencingToken, long acquiredEpochMs) {
            this.name = name;
            this.sessionId = sessionId;
            this.fencingToken = fencingToken;
            this.acquiredEpochMs = acquiredEpochMs;
        }
    }
}
