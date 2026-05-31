package io.aegis.client.locks;

import io.aegis.client.AegisClientException;

/**
 * Thrown by {@link LockClient#acquire(String)} when the lock is currently held
 * by a different session. The caller can decide to retry, give up, or wait.
 */
public final class LockHeldByOtherException extends AegisClientException {

    private final String lockName;
    private final String holderSessionId;
    private final long fencingToken;

    public LockHeldByOtherException(String lockName, String holderSessionId, long fencingToken) {
        super("lock '" + lockName + "' is held by session " + holderSessionId
                + " (fencing_token=" + fencingToken + ")");
        this.lockName = lockName;
        this.holderSessionId = holderSessionId;
        this.fencingToken = fencingToken;
    }

    public String lockName() {
        return lockName;
    }

    public String holderSessionId() {
        return holderSessionId;
    }

    public long fencingToken() {
        return fencingToken;
    }
}
