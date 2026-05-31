package io.aegis.telemetry;

import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.XAddArgs;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.api.sync.RedisCommands;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.time.Duration;
import java.util.Map;

/**
 * Real Redis-backed {@link StreamPublisher} via Lettuce.
 *
 * <p>One client + one connection per AEGIS node — kept open for the process'
 * lifetime since the publisher is hit on every Raft event poll.</p>
 */
public final class LettuceStreamPublisher implements StreamPublisher {

    private static final Logger log = LoggerFactory.getLogger(LettuceStreamPublisher.class);

    private final RedisClient client;
    private final StatefulRedisConnection<String, String> connection;
    private final RedisCommands<String, String> commands;
    private final long maxStreamLength;

    public LettuceStreamPublisher(String redisUri, long maxStreamLength) {
        this.client = RedisClient.create(RedisURI.create(redisUri));
        this.client.setDefaultTimeout(Duration.ofSeconds(5));
        this.connection = client.connect();
        this.commands = connection.sync();
        this.maxStreamLength = maxStreamLength;
        log.info("LettuceStreamPublisher connected to {} (max-stream-length={})",
                redisUri, maxStreamLength);
    }

    @Override
    public String xadd(String streamKey, Map<String, String> fields) {
        final XAddArgs args = (maxStreamLength > 0)
                ? new XAddArgs().maxlen(maxStreamLength).approximateTrimming()
                : new XAddArgs();
        return commands.xadd(streamKey, args, fields);
    }

    @Override
    public void close() {
        try {
            connection.close();
        } finally {
            client.shutdown();
        }
    }
}
