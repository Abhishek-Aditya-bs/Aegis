package io.aegis.client;

import io.aegis.client.internal.Endpoint;
import io.aegis.client.internal.EndpointPool;
import io.aegis.client.kv.KvClient;
import io.aegis.client.locks.LockClient;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/**
 * Idiomatic Java client for AEGIS.
 *
 * <p>Constructed via {@link #builder()}. Each instance owns one gRPC channel
 * pool (locks) and optionally another (kv). The client transparently fails over
 * between configured endpoints when one becomes unreachable, so the user code
 * does not have to think about leader changes.</p>
 *
 * <h3>Example</h3>
 * <pre>{@code
 * try (AegisClient client = AegisClient.builder()
 *         .lockEndpoints("localhost:7001", "localhost:7002", "localhost:7003")
 *         .kvEndpoints("localhost:7101", "localhost:7102", "localhost:7103")
 *         .build()) {
 *
 *     try (var lock = client.locks().acquire("/db/leader")) {
 *         // critical section, lease auto-renewed while the AutoCloseable is open
 *     }
 *
 *     client.kv().put("/config/foo", "bar".getBytes());
 *     var entry = client.kv().get("/config/foo");
 * }
 * }</pre>
 */
public final class AegisClient implements AutoCloseable {

    private static final Logger log = LoggerFactory.getLogger(AegisClient.class);

    private final LockClient locks;
    private final KvClient kv;
    private final EndpointPool lockPool;
    private final EndpointPool kvPool;

    private AegisClient(Builder b) {
        if (b.lockEndpoints.isEmpty() && b.kvEndpoints.isEmpty()) {
            throw new IllegalArgumentException(
                    "at least one of lockEndpoints / kvEndpoints must be provided");
        }
        this.lockPool = b.lockEndpoints.isEmpty() ? null : new EndpointPool(b.lockEndpoints);
        this.kvPool = b.kvEndpoints.isEmpty() ? null : new EndpointPool(b.kvEndpoints);
        this.locks = (lockPool == null) ? null : new LockClient(lockPool, b.sessionTtl, b.renewInterval);
        this.kv = (kvPool == null) ? null : new KvClient(kvPool);
        log.info("AegisClient ready (lock endpoints={}, kv endpoints={})",
                b.lockEndpoints.size(), b.kvEndpoints.size());
    }

    public static Builder builder() {
        return new Builder();
    }

    public LockClient locks() {
        if (locks == null) {
            throw new IllegalStateException("client was not configured with lock endpoints");
        }
        return locks;
    }

    public KvClient kv() {
        if (kv == null) {
            throw new IllegalStateException("client was not configured with kv endpoints");
        }
        return kv;
    }

    @Override
    public void close() {
        if (locks != null) {
            locks.close();
        }
        if (kv != null) {
            kv.close();
        }
        if (lockPool != null) {
            lockPool.close();
        }
        if (kvPool != null) {
            kvPool.close();
        }
    }

    public static final class Builder {
        private final List<Endpoint> lockEndpoints = new ArrayList<>();
        private final List<Endpoint> kvEndpoints = new ArrayList<>();
        private Duration sessionTtl = Duration.ofSeconds(15);
        private Duration renewInterval = Duration.ofSeconds(5);

        private Builder() {
        }

        /** {@code host:port} format. Provide all known peers; the client cycles
         * through them on transport failure. */
        public Builder lockEndpoints(String... hostPort) {
            for (String hp : hostPort) {
                lockEndpoints.add(Endpoint.parse(hp));
            }
            return this;
        }

        public Builder kvEndpoints(String... hostPort) {
            for (String hp : hostPort) {
                kvEndpoints.add(Endpoint.parse(hp));
            }
            return this;
        }

        /** Session TTL. The auto-renewer extends the lease at {@code renewInterval} cadence. */
        public Builder sessionTtl(Duration ttl) {
            this.sessionTtl = ttl;
            return this;
        }

        public Builder renewInterval(Duration interval) {
            this.renewInterval = interval;
            return this;
        }

        public AegisClient build() {
            return new AegisClient(this);
        }
    }
}
