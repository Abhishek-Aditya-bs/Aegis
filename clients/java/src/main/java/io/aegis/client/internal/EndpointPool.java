package io.aegis.client.internal;

import io.aegis.client.AegisClientException;
import io.grpc.ManagedChannel;
import io.grpc.Status;
import io.grpc.StatusRuntimeException;
import io.grpc.netty.shaded.io.grpc.netty.NettyChannelBuilder;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Function;

/**
 * Owns one {@link ManagedChannel} per configured endpoint and routes RPC calls
 * through them, failing over to the next endpoint when a call fails with a
 * transport-level status (UNAVAILABLE / DEADLINE_EXCEEDED). Application-level
 * errors (FAILED_PRECONDITION, NOT_FOUND, etc.) propagate unchanged.
 *
 * <p>This is the unit of "reconnect on leader change" — when the node the
 * client is currently bound to dies, the next call lands on a peer. The pool
 * sticks with the last successful endpoint to keep watch streams stable as
 * long as that node is reachable.</p>
 */
public final class EndpointPool implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(EndpointPool.class);

    private final List<Endpoint> endpoints;
    private final List<ManagedChannel> channels;
    private final AtomicInteger cursor = new AtomicInteger();

    public EndpointPool(List<Endpoint> endpoints) {
        if (endpoints == null || endpoints.isEmpty()) {
            throw new IllegalArgumentException("at least one endpoint is required");
        }
        this.endpoints = List.copyOf(endpoints);
        final List<ManagedChannel> built = new ArrayList<>(endpoints.size());
        for (Endpoint e : endpoints) {
            built.add(NettyChannelBuilder.forAddress(e.host(), e.port())
                    .usePlaintext()
                    .keepAliveTime(30, TimeUnit.SECONDS)
                    .build());
        }
        this.channels = Collections.unmodifiableList(built);
    }

    /**
     * Run {@code call} against the current endpoint. If it raises a transport
     * error, advance the cursor and retry against the next endpoint, up to
     * {@code endpoints.size()} times total.
     */
    public <T> T withFailover(Function<ManagedChannel, T> call) {
        StatusRuntimeException last = null;
        for (int attempt = 0; attempt < channels.size(); attempt++) {
            final int idx = Math.floorMod(cursor.get(), channels.size());
            final ManagedChannel ch = channels.get(idx);
            try {
                return call.apply(ch);
            } catch (StatusRuntimeException sre) {
                if (!isRetryable(sre.getStatus())) {
                    throw sre;
                }
                log.debug("endpoint {} unavailable: {}; failing over",
                        endpoints.get(idx).authority(), sre.getStatus());
                last = sre;
                cursor.incrementAndGet();
            }
        }
        throw new AegisClientException(
                "all endpoints unavailable: " + endpoints.stream().map(Endpoint::authority).toList(),
                last);
    }

    /**
     * For streaming RPCs: return the current channel. The caller is responsible
     * for binding a stream to it; if the stream errors out the caller should
     * re-invoke this method to get a fresh (possibly different) channel.
     */
    public ManagedChannel currentChannel() {
        final int idx = Math.floorMod(cursor.get(), channels.size());
        return channels.get(idx);
    }

    /** Signal that the current endpoint failed so subsequent calls land elsewhere. */
    public void markCurrentFailed() {
        cursor.incrementAndGet();
    }

    public int size() {
        return endpoints.size();
    }

    public List<Endpoint> endpoints() {
        return endpoints;
    }

    private static boolean isRetryable(Status status) {
        return status.getCode() == Status.Code.UNAVAILABLE
                || status.getCode() == Status.Code.DEADLINE_EXCEEDED;
    }

    @Override
    public void close() {
        for (ManagedChannel ch : channels) {
            ch.shutdown();
        }
        for (ManagedChannel ch : channels) {
            try {
                if (!ch.awaitTermination(5, TimeUnit.SECONDS)) {
                    ch.shutdownNow();
                }
            } catch (InterruptedException e) {
                ch.shutdownNow();
                Thread.currentThread().interrupt();
            }
        }
    }
}
