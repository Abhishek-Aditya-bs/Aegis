package io.aegis.kv.config;

import io.aegis.core.raft.RaftClient;
import io.aegis.core.telemetry.GrpcServerTimingInterceptor;
import io.aegis.kv.grpc.KvGrpcServer;
import io.aegis.kv.grpc.KvServiceImpl;
import io.aegis.kv.service.KvCommandSubmitter;
import io.aegis.kv.service.KvEventBus;
import io.aegis.kv.statemachine.KvStateMachine;
import io.micrometer.core.instrument.MeterRegistry;
import org.apache.ratis.statemachine.StateMachine;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

import java.util.List;

@Configuration
public class KvConfiguration {

    @Bean
    public KvEventBus kvEventBus() {
        return new KvEventBus();
    }

    @Bean
    public KvStateMachine kvStateMachine(KvEventBus eventBus, KvProperties props) {
        final KvStateMachine sm = new KvStateMachine();
        sm.setEventListener(eventBus);
        sm.setMaxHistoryPerKey(props.maxHistoryPerKey());
        return sm;
    }

    /**
     * Override the default state machine bean from the core module.
     */
    @Bean
    public StateMachine stateMachine(KvStateMachine sm) {
        return sm;
    }

    @Bean
    public KvCommandSubmitter kvCommandSubmitter(RaftClient raftClient) {
        return new KvCommandSubmitter(raftClient);
    }

    @Bean
    public KvServiceImpl kvServiceImpl(KvCommandSubmitter submitter, KvEventBus bus) {
        return new KvServiceImpl(submitter, bus);
    }

    @Bean(initMethod = "start", destroyMethod = "stop")
    public KvGrpcServer kvGrpcServer(KvServiceImpl service, KvProperties props, MeterRegistry registry) {
        return new KvGrpcServer(
                props.grpcPort(), service, props.grpcShutdownTimeout(),
                List.of(new GrpcServerTimingInterceptor(registry, "kv")));
    }
}
