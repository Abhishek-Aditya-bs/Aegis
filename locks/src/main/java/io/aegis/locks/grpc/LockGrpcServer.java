package io.aegis.locks.grpc;

import io.grpc.BindableService;
import io.grpc.Server;
import io.grpc.ServerInterceptor;
import io.grpc.ServerInterceptors;
import io.grpc.netty.shaded.io.grpc.netty.NettyServerBuilder;
import io.grpc.protobuf.services.ProtoReflectionService;
import jakarta.annotation.PostConstruct;
import jakarta.annotation.PreDestroy;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * Owns the public gRPC server. Bound on {@code aegis.locks.grpc-port}; serves
 * {@link io.aegis.locks.proto.LockServiceGrpc} plus reflection so that {@code grpcurl}
 * works out of the box during the demo.
 */
public class LockGrpcServer {

    private static final Logger log = LoggerFactory.getLogger(LockGrpcServer.class);

    private final int port;
    private final BindableService lockService;
    private final Duration shutdownTimeout;
    private final List<ServerInterceptor> interceptors;
    private Server server;

    public LockGrpcServer(int port, BindableService lockService, Duration shutdownTimeout) {
        this(port, lockService, shutdownTimeout, List.of());
    }

    public LockGrpcServer(int port, BindableService lockService, Duration shutdownTimeout,
                          List<ServerInterceptor> interceptors) {
        this.port = port;
        this.lockService = lockService;
        this.shutdownTimeout = shutdownTimeout;
        this.interceptors = List.copyOf(interceptors);
    }

    @PostConstruct
    public void start() throws IOException {
        final NettyServerBuilder builder = NettyServerBuilder.forPort(port);
        if (interceptors.isEmpty()) {
            builder.addService(lockService);
        } else {
            builder.addService(ServerInterceptors.intercept(lockService, interceptors));
        }
        server = builder
                .addService(ProtoReflectionService.newInstance())
                .build()
                .start();
        log.info("gRPC server started on :{} (interceptors={})", port, interceptors.size());
    }

    @PreDestroy
    public void stop() {
        if (server == null) {
            return;
        }
        log.info("shutting down gRPC server on :{}", port);
        server.shutdown();
        try {
            if (!server.awaitTermination(shutdownTimeout.toMillis(), TimeUnit.MILLISECONDS)) {
                server.shutdownNow();
            }
        } catch (InterruptedException e) {
            server.shutdownNow();
            Thread.currentThread().interrupt();
        }
    }

    public int port() {
        return port;
    }

    public boolean isRunning() {
        return server != null && !server.isTerminated();
    }
}
