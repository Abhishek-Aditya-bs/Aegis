package io.aegis.core.config;

import io.aegis.core.raft.RaftClient;
import io.aegis.core.raft.RaftServerHolder;
import io.aegis.core.statemachine.CounterStateMachine;
import org.apache.ratis.statemachine.StateMachine;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnMissingBean;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import java.io.IOException;

/**
 * Wires the Raft server, default demo state machine, and an in-process Raft client.
 *
 * <p>Downstream modules (e.g. {@code locks}) can replace the state machine by
 * declaring their own {@link StateMachine} bean; this class will then defer
 * to that one via {@link ConditionalOnMissingBean}.</p>
 */
@Configuration
public class RaftConfiguration {

    @Bean
    @ConditionalOnMissingBean(StateMachine.class)
    public StateMachine defaultStateMachine() {
        return new CounterStateMachine();
    }

    @Bean(destroyMethod = "close")
    public RaftServerHolder raftServerHolder(RaftClusterProperties properties,
                                             StateMachine stateMachine) throws IOException {
        final RaftServerHolder holder = new RaftServerHolder(properties, stateMachine);
        holder.start();
        return holder;
    }

    @Bean(destroyMethod = "close")
    @ConditionalOnProperty(name = "aegis.raft.client.enabled", havingValue = "true", matchIfMissing = true)
    public RaftClient raftClient(RaftClusterProperties properties,
                                 @Value("${aegis.raft.client.startup-delay-ms:0}") long startupDelayMs)
            throws InterruptedException {
        if (startupDelayMs > 0) {
            Thread.sleep(startupDelayMs);
        }
        return new RaftClient(properties);
    }
}
