package io.aegis.locks.grpc;

import io.aegis.locks.proto.AcquireLockCmd;
import io.aegis.locks.proto.AcquireLockRequest;
import io.aegis.locks.proto.AcquireLockResponse;
import io.aegis.locks.proto.AcquireOutcome;
import io.aegis.locks.proto.CloseSessionCmd;
import io.aegis.locks.proto.CloseSessionRequest;
import io.aegis.locks.proto.CloseSessionResponse;
import io.aegis.locks.proto.CreateSessionCmd;
import io.aegis.locks.proto.CreateSessionRequest;
import io.aegis.locks.proto.CreateSessionResponse;
import io.aegis.locks.proto.GetLockRequest;
import io.aegis.locks.proto.GetLockResponse;
import io.aegis.locks.proto.LockCommand;
import io.aegis.locks.proto.LockCommandResult;
import io.aegis.locks.proto.LockEvent;
import io.aegis.locks.proto.LockQuery;
import io.aegis.locks.proto.LockQueryResult;
import io.aegis.locks.proto.LockServiceGrpc;
import io.aegis.locks.proto.ReleaseLockCmd;
import io.aegis.locks.proto.ReleaseLockRequest;
import io.aegis.locks.proto.ReleaseLockResponse;
import io.aegis.locks.proto.RenewLeaseCmd;
import io.aegis.locks.proto.RenewLeaseRequest;
import io.aegis.locks.proto.RenewLeaseResponse;
import io.aegis.locks.proto.WatchLockRequest;
import io.aegis.locks.service.LockCommandSubmitter;
import io.aegis.locks.service.LockEventBus;
import io.grpc.Status;
import io.grpc.stub.ServerCallStreamObserver;
import io.grpc.stub.StreamObserver;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.time.Duration;
import java.util.UUID;

/**
 * gRPC frontend for {@link io.aegis.locks.statemachine.LockStateMachine}.
 *
 * <p>All write RPCs translate into a single {@link LockCommand} submitted through
 * Raft via {@link LockCommandSubmitter}. Read RPCs use the linearizable Raft
 * read path. Watches subscribe to the in-process {@link LockEventBus}, which is
 * fed by the state machine on every apply.</p>
 */
public class LockServiceImpl extends LockServiceGrpc.LockServiceImplBase {

    private static final Logger log = LoggerFactory.getLogger(LockServiceImpl.class);

    private final LockCommandSubmitter submitter;
    private final LockEventBus eventBus;
    private final Duration defaultSessionTtl;

    public LockServiceImpl(LockCommandSubmitter submitter, LockEventBus eventBus, Duration defaultSessionTtl) {
        this.submitter = submitter;
        this.eventBus = eventBus;
        this.defaultSessionTtl = defaultSessionTtl;
    }

    @Override
    public void createSession(CreateSessionRequest request, StreamObserver<CreateSessionResponse> obs) {
        final long ttlMs = request.getTtlMs() > 0 ? request.getTtlMs() : defaultSessionTtl.toMillis();
        final String sessionId = UUID.randomUUID().toString();
        final LockCommand cmd = LockCommand.newBuilder()
                .setCreateSession(CreateSessionCmd.newBuilder()
                        .setSessionId(sessionId)
                        .setTtlMs(ttlMs)
                        .build())
                .build();
        forwardWrite(cmd, obs, LockCommandResult::getCreateSession);
    }

    @Override
    public void renewLease(RenewLeaseRequest request, StreamObserver<RenewLeaseResponse> obs) {
        final LockCommand cmd = LockCommand.newBuilder()
                .setRenewLease(RenewLeaseCmd.newBuilder()
                        .setSessionId(request.getSessionId())
                        .build())
                .build();
        forwardWrite(cmd, obs, LockCommandResult::getRenewLease);
    }

    @Override
    public void closeSession(CloseSessionRequest request, StreamObserver<CloseSessionResponse> obs) {
        final LockCommand cmd = LockCommand.newBuilder()
                .setCloseSession(CloseSessionCmd.newBuilder()
                        .setSessionId(request.getSessionId())
                        .build())
                .build();
        forwardWrite(cmd, obs, LockCommandResult::getCloseSession);
    }

    @Override
    public void acquireLock(AcquireLockRequest request, StreamObserver<AcquireLockResponse> obs) {
        if (request.getName().isEmpty() || request.getSessionId().isEmpty()) {
            obs.onError(Status.INVALID_ARGUMENT
                    .withDescription("name and session_id are required")
                    .asRuntimeException());
            return;
        }
        final LockCommand cmd = LockCommand.newBuilder()
                .setAcquire(AcquireLockCmd.newBuilder()
                        .setName(request.getName())
                        .setSessionId(request.getSessionId())
                        .build())
                .build();
        forwardWrite(cmd, obs, LockCommandResult::getAcquire);
    }

    @Override
    public void releaseLock(ReleaseLockRequest request, StreamObserver<ReleaseLockResponse> obs) {
        if (request.getName().isEmpty() || request.getSessionId().isEmpty()) {
            obs.onError(Status.INVALID_ARGUMENT
                    .withDescription("name and session_id are required")
                    .asRuntimeException());
            return;
        }
        final LockCommand cmd = LockCommand.newBuilder()
                .setRelease(ReleaseLockCmd.newBuilder()
                        .setName(request.getName())
                        .setSessionId(request.getSessionId())
                        .build())
                .build();
        forwardWrite(cmd, obs, LockCommandResult::getRelease);
    }

    @Override
    public void getLock(GetLockRequest request, StreamObserver<GetLockResponse> obs) {
        final LockQuery q = LockQuery.newBuilder()
                .setGetLock(request)
                .build();
        try {
            final LockQueryResult res = submitter.query(q);
            obs.onNext(res.getGetLock());
            obs.onCompleted();
        } catch (IOException e) {
            log.warn("getLock failed: {}", e.toString());
            obs.onError(Status.UNAVAILABLE
                    .withDescription(e.getMessage())
                    .withCause(e)
                    .asRuntimeException());
        }
    }

    @Override
    public void watchLock(WatchLockRequest request, StreamObserver<LockEvent> obs) {
        final ServerCallStreamObserver<LockEvent> serverObs = (ServerCallStreamObserver<LockEvent>) obs;
        final var subscription = eventBus.subscribe(request.getName(), event -> {
            if (!serverObs.isCancelled()) {
                serverObs.onNext(event);
            }
        });
        serverObs.setOnCancelHandler(subscription::cancel);
    }

    private <T> void forwardWrite(LockCommand cmd,
                                  StreamObserver<T> obs,
                                  java.util.function.Function<LockCommandResult, T> extractor) {
        try {
            final LockCommandResult result = submitter.submit(cmd);
            final T mapped = extractor.apply(result);
            if (mapped instanceof AcquireLockResponse alr
                    && alr.getOutcome() == AcquireOutcome.ACQUIRE_OUTCOME_UNSPECIFIED) {
                obs.onError(Status.INTERNAL
                        .withDescription("acquire returned UNSPECIFIED outcome")
                        .asRuntimeException());
                return;
            }
            obs.onNext(mapped);
            obs.onCompleted();
        } catch (IOException e) {
            log.warn("submit failed: {}", e.toString());
            obs.onError(Status.UNAVAILABLE
                    .withDescription(e.getMessage())
                    .withCause(e)
                    .asRuntimeException());
        }
    }
}
