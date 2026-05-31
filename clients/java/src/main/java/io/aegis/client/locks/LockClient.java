package io.aegis.client.locks;

import io.aegis.client.AegisClientException;
import io.aegis.client.internal.EndpointPool;
import io.aegis.locks.proto.AcquireLockRequest;
import io.aegis.locks.proto.AcquireLockResponse;
import io.aegis.locks.proto.AcquireOutcome;
import io.aegis.locks.proto.CloseSessionRequest;
import io.aegis.locks.proto.CreateSessionRequest;
import io.aegis.locks.proto.CreateSessionResponse;
import io.aegis.locks.proto.LockServiceGrpc;
import io.aegis.locks.proto.ReleaseLockRequest;
import io.aegis.locks.proto.ReleaseLockResponse;
import io.aegis.locks.proto.ReleaseOutcome;
import io.aegis.locks.proto.RenewLeaseRequest;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

/**
 * Lock + lease client. Maintains a single AEGIS session (created lazily on
 * first acquire) and a background daemon that renews the lease at
 * {@code renewInterval} cadence. Closing the client closes the session, which
 * releases every lock it held.
 *
 * <p>All RPCs go through the configured {@link EndpointPool}, so if the node
 * the session was created on dies, subsequent renewals / acquires / releases
 * fail over to a peer.</p>
 */
public final class LockClient implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(LockClient.class);

    private final EndpointPool pool;
    private final Duration sessionTtl;
    private final Duration renewInterval;
    private final AtomicReference<String> sessionId = new AtomicReference<>();
    private final ScheduledExecutorService renewer;
    private volatile ScheduledFuture<?> renewTask;
    private volatile boolean closed;

    public LockClient(EndpointPool pool, Duration sessionTtl, Duration renewInterval) {
        this.pool = pool;
        this.sessionTtl = sessionTtl;
        this.renewInterval = renewInterval;
        this.renewer = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "aegis-lock-renewer");
            t.setDaemon(true);
            return t;
        });
    }

    /**
     * Acquire {@code lockName}. Blocks for one RPC round-trip; throws
     * {@link AegisClientException#getMessage()}-described exceptions on
     * contention or transport failure.
     *
     * @throws LockHeldByOtherException if another session currently holds it.
     */
    public ScopedLock acquire(String lockName) {
        ensureOpen();
        final String sid = ensureSession();

        final AcquireLockResponse resp = pool.withFailover(channel ->
                LockServiceGrpc.newBlockingStub(channel)
                        .acquireLock(AcquireLockRequest.newBuilder()
                                .setName(lockName).setSessionId(sid).build()));

        return switch (resp.getOutcome()) {
            case ACQUIRED, ALREADY_HELD_BY_SESSION ->
                    new ScopedLock(this, lockName, sid, resp.getFencingToken());
            case HELD_BY_OTHER ->
                    throw new LockHeldByOtherException(lockName, resp.getHolderSessionId(), resp.getFencingToken());
            case NO_SESSION ->
                    throw new AegisClientException(
                            "session " + sid + " unknown to server (expired?); reconnect required");
            case ACQUIRE_OUTCOME_UNSPECIFIED, UNRECOGNIZED ->
                    throw new AegisClientException("server returned UNSPECIFIED acquire outcome");
        };
    }

    /**
     * Release {@code lock}. Idempotent — releasing an already-closed lock is a no-op.
     * Equivalent to {@code lock.close()}.
     */
    public void release(ScopedLock lock) {
        lock.close();
    }

    void releaseInternal(ScopedLock lock) {
        if (closed) return;
        try {
            final ReleaseLockResponse resp = pool.withFailover(channel ->
                    LockServiceGrpc.newBlockingStub(channel)
                            .releaseLock(ReleaseLockRequest.newBuilder()
                                    .setName(lock.name())
                                    .setSessionId(lock.sessionId())
                                    .build()));
            if (resp.getOutcome() != ReleaseOutcome.RELEASED) {
                log.warn("release {} returned {} (lock may have expired)", lock.name(), resp.getOutcome());
            }
        } catch (RuntimeException e) {
            log.warn("release {} failed: {}", lock.name(), e.toString());
        }
    }

    /** @return the current session id, or null if no session has been created yet. */
    public String currentSessionId() {
        return sessionId.get();
    }

    private String ensureSession() {
        String sid = sessionId.get();
        if (sid != null) return sid;

        synchronized (this) {
            sid = sessionId.get();
            if (sid != null) return sid;

            final CreateSessionResponse resp = pool.withFailover(channel ->
                    LockServiceGrpc.newBlockingStub(channel)
                            .createSession(CreateSessionRequest.newBuilder()
                                    .setTtlMs(sessionTtl.toMillis())
                                    .build()));
            sessionId.set(resp.getSessionId());
            startRenewer();
            log.info("AEGIS session created: {} (ttl={}ms)", resp.getSessionId(), resp.getTtlMs());
            return resp.getSessionId();
        }
    }

    private void startRenewer() {
        renewTask = renewer.scheduleAtFixedRate(this::renewOnce,
                renewInterval.toMillis(), renewInterval.toMillis(), TimeUnit.MILLISECONDS);
    }

    private void renewOnce() {
        final String sid = sessionId.get();
        if (sid == null || closed) return;
        try {
            pool.withFailover(channel ->
                    LockServiceGrpc.newBlockingStub(channel)
                            .renewLease(RenewLeaseRequest.newBuilder().setSessionId(sid).build()));
        } catch (RuntimeException e) {
            log.warn("lease renewal failed for {}: {}", sid, e.toString());
        }
    }

    private void ensureOpen() {
        if (closed) {
            throw new IllegalStateException("LockClient is closed");
        }
    }

    @Override
    public synchronized void close() {
        if (closed) return;
        closed = true;
        if (renewTask != null) {
            renewTask.cancel(false);
        }
        renewer.shutdownNow();
        try {
            renewer.awaitTermination(2, TimeUnit.SECONDS);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }

        final String sid = sessionId.getAndSet(null);
        if (sid != null) {
            try {
                pool.withFailover(channel ->
                        LockServiceGrpc.newBlockingStub(channel)
                                .closeSession(CloseSessionRequest.newBuilder().setSessionId(sid).build()));
            } catch (RuntimeException e) {
                log.warn("close session {} failed (server will reap via TTL): {}", sid, e.toString());
            }
        }
    }
}
