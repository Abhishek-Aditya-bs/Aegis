package io.aegis.client.locks;

/**
 * An acquired AEGIS lock. Closing this object releases the lock through
 * Raft. Holds the {@code fencingToken} (the Raft log index at which the
 * acquire committed) — pass it to downstream systems that need to fence
 * stale leaders.
 */
public final class ScopedLock implements AutoCloseable {

    private final LockClient owner;
    private final String name;
    private final String sessionId;
    private final long fencingToken;
    private volatile boolean closed;

    ScopedLock(LockClient owner, String name, String sessionId, long fencingToken) {
        this.owner = owner;
        this.name = name;
        this.sessionId = sessionId;
        this.fencingToken = fencingToken;
    }

    public String name() {
        return name;
    }

    public long fencingToken() {
        return fencingToken;
    }

    String sessionId() {
        return sessionId;
    }

    public boolean isClosed() {
        return closed;
    }

    @Override
    public synchronized void close() {
        if (closed) return;
        closed = true;
        owner.releaseInternal(this);
    }
}
