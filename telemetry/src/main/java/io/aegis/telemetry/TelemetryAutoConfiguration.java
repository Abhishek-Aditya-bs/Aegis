package io.aegis.telemetry;

import io.aegis.core.telemetry.RaftEventListener;
import org.springframework.boot.autoconfigure.AutoConfiguration;
import org.springframework.boot.autoconfigure.condition.ConditionalOnClass;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.boot.context.properties.EnableConfigurationProperties;
import org.springframework.context.annotation.Bean;

/**
 * Auto-config that lights up Redis Streams publishing when
 * {@code aegis.telemetry.redis.url} is set and Lettuce is on the classpath.
 *
 * <p>No-op otherwise; the locks / kv apps can include {@code aegis-telemetry}
 * on classpath unconditionally and only activate it in production via env vars.</p>
 */
@AutoConfiguration
@ConditionalOnClass(io.lettuce.core.RedisClient.class)
@EnableConfigurationProperties(TelemetryProperties.class)
public class TelemetryAutoConfiguration {

    @Bean(destroyMethod = "close")
    @ConditionalOnProperty(name = "aegis.telemetry.redis.url")
    public StreamPublisher aegisStreamPublisher(TelemetryProperties props) {
        return new LettuceStreamPublisher(props.url(), props.maxStreamLength());
    }

    @Bean(destroyMethod = "close")
    @ConditionalOnProperty(name = "aegis.telemetry.redis.url")
    public RaftEventListener redisRaftEventPublisher(StreamPublisher publisher,
                                                     TelemetryProperties props) {
        return new RedisRaftEventPublisher(publisher, props.streamKey());
    }
}
