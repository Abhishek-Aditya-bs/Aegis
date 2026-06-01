package io.aegis.locks.config;

import io.aegis.core.config.RaftClusterProperties;
import io.aegis.core.raft.RaftClient;
import io.aegis.core.raft.RaftServerHolder;
import io.aegis.core.telemetry.GrpcServerTimingInterceptor;
import io.aegis.locks.grpc.LeaseTicker;
import io.aegis.locks.grpc.LockGrpcServer;
import io.aegis.locks.grpc.LockServiceImpl;
import io.aegis.locks.service.LockCommandSubmitter;
import io.aegis.locks.service.LockEventBus;
import io.aegis.locks.service.LockMetrics;
import io.aegis.locks.statemachine.LockStateMachine;
import io.micrometer.core.instrument.MeterRegistry;
import org.apache.ratis.statemachine.StateMachine;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import java.util.List;

@Configuration
public class LocksConfiguration {

    @Bean
    public LockEventBus lockEventBus() {
        return new LockEventBus();
    }

    // Depend on RaftClusterProperties (a leaf @ConfigurationProperties bean) for
    // the node's self-id rather than on RaftServerHolder. RaftServerHolder needs
    // the StateMachine (= lockStateMachine -> lockMetrics), so injecting it here
    // formed a bean cycle (raftServerHolder -> stateMachine -> lockStateMachine ->
    // lockMetrics -> raftServerHolder) that prevented startup. selfId() reads the
    // same value straight from configuration, so this is cycle-free.
    @Bean
    public LockMetrics lockMetrics(MeterRegistry registry, RaftClusterProperties raftProps) {
        return new LockMetrics(registry, raftProps.selfId());
    }

    @Bean
    public LockStateMachine lockStateMachine(LockEventBus eventBus, LockMetrics metrics) {
        final LockStateMachine sm = new LockStateMachine();
        sm.setEventListener(eventBus);
        sm.setMetrics(metrics);
        return sm;
    }

    /**
     * Override the default counter state machine bean from the core module.
     */
    @Bean
    public StateMachine stateMachine(LockStateMachine sm) {
        return sm;
    }

    @Bean
    public LockCommandSubmitter lockCommandSubmitter(RaftClient raftClient) {
        return new LockCommandSubmitter(raftClient);
    }

    @Bean
    public LockServiceImpl lockServiceImpl(LockCommandSubmitter submitter,
                                           LockEventBus bus,
                                           LocksProperties props) {
        return new LockServiceImpl(submitter, bus, props.defaultSessionTtl());
    }

    @Bean(initMethod = "start", destroyMethod = "stop")
    public LockGrpcServer lockGrpcServer(LockServiceImpl lockService,
                                         LocksProperties props,
                                         MeterRegistry registry) {
        return new LockGrpcServer(
                props.grpcPort(), lockService, props.grpcShutdownTimeout(),
                List.of(new GrpcServerTimingInterceptor(registry, "locks")));
    }

    @Bean(initMethod = "start", destroyMethod = "stop")
    public LeaseTicker leaseTicker(RaftServerHolder holder,
                                   LockCommandSubmitter submitter,
                                   LocksProperties props) {
        return new LeaseTicker(holder, submitter, props.tickInterval());
    }
}
