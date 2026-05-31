package io.aegis.client.kv;

import com.google.protobuf.ByteString;
import io.aegis.client.AegisClientException;
import io.aegis.client.internal.EndpointPool;
import io.aegis.kv.proto.DeleteRequest;
import io.aegis.kv.proto.DeleteResponse;
import io.aegis.kv.proto.GetRequest;
import io.aegis.kv.proto.GetResponse;
import io.aegis.kv.proto.HistoryRequest;
import io.aegis.kv.proto.HistoryResponse;
import io.aegis.kv.proto.KvEntry;
import io.aegis.kv.proto.KvEvent;
import io.aegis.kv.proto.KvServiceGrpc;
import io.aegis.kv.proto.PutRequest;
import io.aegis.kv.proto.PutResponse;
import io.aegis.kv.proto.RangeRequest;
import io.aegis.kv.proto.RangeResponse;
import io.aegis.kv.proto.WatchRequest;
import io.grpc.stub.ClientCallStreamObserver;
import io.grpc.stub.ClientResponseObserver;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.Optional;
import java.util.function.Consumer;

/**
 * K-V configuration store client.
 *
 * <p>Writes (Put / Delete) and reads (Get / Range / History) are blocking RPCs
 * that go through {@link EndpointPool}'s failover routing. Watches use the
 * async stub — pass a {@link Consumer} for events and an optional handler for
 * stream errors; the returned {@link WatchHandle} cancels the stream on
 * {@link WatchHandle#close()}.</p>
 */
public final class KvClient implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(KvClient.class);

    private final EndpointPool pool;
    private volatile boolean closed;

    public KvClient(EndpointPool pool) {
        this.pool = pool;
    }

    /** Idempotent put — every call advances the per-key version. */
    public PutResponse put(String key, byte[] value) {
        ensureOpen();
        return pool.withFailover(channel ->
                KvServiceGrpc.newBlockingStub(channel)
                        .put(PutRequest.newBuilder()
                                .setKey(key)
                                .setValue(ByteString.copyFrom(value))
                                .build()));
    }

    /** Linearizable read of the latest version (or absent). */
    public Optional<KvEntry> get(String key) {
        ensureOpen();
        final GetResponse resp = pool.withFailover(channel ->
                KvServiceGrpc.newBlockingStub(channel)
                        .get(GetRequest.newBuilder().setKey(key).build()));
        return resp.getFound() ? Optional.of(resp.getEntry()) : Optional.empty();
    }

    /** Read a specific historical version of a key. */
    public Optional<KvEntry> getVersion(String key, long version) {
        ensureOpen();
        if (version <= 0) {
            throw new IllegalArgumentException("version must be > 0; use get() for latest");
        }
        final GetResponse resp = pool.withFailover(channel ->
                KvServiceGrpc.newBlockingStub(channel)
                        .get(GetRequest.newBuilder().setKey(key).setVersion(version).build()));
        return resp.getFound() ? Optional.of(resp.getEntry()) : Optional.empty();
    }

    /** @return true if the key existed and was newly tombstoned. */
    public boolean delete(String key) {
        ensureOpen();
        final DeleteResponse resp = pool.withFailover(channel ->
                KvServiceGrpc.newBlockingStub(channel)
                        .delete(DeleteRequest.newBuilder().setKey(key).build()));
        return resp.getDeleted();
    }

    /** Prefix range scan. {@code limit=0} returns all matches. */
    public RangeResponse range(String keyPrefix, int limit, boolean includeDeleted) {
        ensureOpen();
        return pool.withFailover(channel ->
                KvServiceGrpc.newBlockingStub(channel)
                        .range(RangeRequest.newBuilder()
                                .setKeyPrefix(keyPrefix)
                                .setLimit(limit)
                                .setIncludeDeleted(includeDeleted)
                                .build()));
    }

    /** Returns newest-first version history for {@code key}. */
    public HistoryResponse history(String key, int limit) {
        ensureOpen();
        return pool.withFailover(channel ->
                KvServiceGrpc.newBlockingStub(channel)
                        .history(HistoryRequest.newBuilder().setKey(key).setLimit(limit).build()));
    }

    /**
     * Subscribe to events under {@code keyPrefix}. Events are delivered to
     * {@code onEvent} from the gRPC executor thread. Bind the watch to the
     * pool's current endpoint; on stream error, the handle terminates and the
     * caller is expected to re-subscribe (a leader-aware client wrapper can do
     * this transparently — see {@code resilientWatch}).
     */
    public WatchHandle watch(String keyPrefix, Consumer<KvEvent> onEvent, Consumer<Throwable> onError) {
        ensureOpen();
        final WatchHandle handle = new WatchHandle();
        bindWatch(keyPrefix, onEvent, onError, handle);
        return handle;
    }

    /**
     * Like {@link #watch} but transparently reconnects if the current endpoint
     * dies. Events delivered around a reconnect may be duplicated; until M5's
     * resumable watches land, the consumer should be idempotent on event
     * application.
     */
    public WatchHandle resilientWatch(String keyPrefix, Consumer<KvEvent> onEvent) {
        ensureOpen();
        final WatchHandle handle = new WatchHandle();
        bindWatch(keyPrefix, onEvent, err -> {
            if (handle.isClosed()) return;
            log.warn("watch on '{}' errored, failing over: {}", keyPrefix, err.toString());
            pool.markCurrentFailed();
            bindWatch(keyPrefix, onEvent, t -> log.error("resilient watch gave up: {}", t.toString()), handle);
        }, handle);
        return handle;
    }

    private void bindWatch(String prefix,
                           Consumer<KvEvent> onEvent,
                           Consumer<Throwable> onError,
                           WatchHandle handle) {
        if (closed || handle.isClosed()) return;
        final var asyncStub = KvServiceGrpc.newStub(pool.currentChannel());
        asyncStub.watch(WatchRequest.newBuilder().setKeyPrefix(prefix).build(),
                new ClientResponseObserver<WatchRequest, KvEvent>() {
                    @Override
                    public void beforeStart(ClientCallStreamObserver<WatchRequest> requestStream) {
                        handle.attach(requestStream);
                    }

                    @Override
                    public void onNext(KvEvent event) {
                        if (handle.isClosed()) return;
                        try {
                            onEvent.accept(event);
                        } catch (RuntimeException re) {
                            log.warn("watch consumer threw: {}", re.toString());
                        }
                    }

                    @Override
                    public void onError(Throwable t) {
                        if (handle.isClosed()) return;
                        if (onError != null) {
                            try {
                                onError.accept(t);
                            } catch (RuntimeException re) {
                                log.warn("watch error handler threw: {}", re.toString());
                            }
                        }
                    }

                    @Override
                    public void onCompleted() {
                        // Server-initiated close. Treat like an error so the resilient
                        // watcher can re-bind.
                        if (handle.isClosed()) return;
                        if (onError != null) {
                            onError.accept(new AegisClientException("watch stream closed by server"));
                        }
                    }
                });
    }

    private void ensureOpen() {
        if (closed) throw new IllegalStateException("KvClient is closed");
    }

    @Override
    public synchronized void close() {
        closed = true;
    }
}
