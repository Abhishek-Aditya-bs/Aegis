package io.aegis.client.kv;

import io.grpc.stub.ClientCallStreamObserver;

import java.util.concurrent.atomic.AtomicReference;

/**
 * Server-streaming watch subscription. Closing this handle cancels the
 * underlying gRPC stream — the consumer's {@code onCompleted} will not be
 * invoked, but no further events will be delivered either.
 */
public final class WatchHandle implements AutoCloseable {

    private final AtomicReference<ClientCallStreamObserver<?>> obs = new AtomicReference<>();
    private volatile boolean closed;

    void attach(ClientCallStreamObserver<?> observer) {
        this.obs.set(observer);
    }

    @Override
    public synchronized void close() {
        if (closed) return;
        closed = true;
        final var o = obs.getAndSet(null);
        if (o != null) {
            o.cancel("client closed watch", null);
        }
    }

    public boolean isClosed() {
        return closed;
    }
}
