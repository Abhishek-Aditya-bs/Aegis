package io.aegis.kv.grpc;

import io.aegis.kv.proto.DeleteCmd;
import io.aegis.kv.proto.DeleteRequest;
import io.aegis.kv.proto.DeleteResponse;
import io.aegis.kv.proto.GetRequest;
import io.aegis.kv.proto.GetResponse;
import io.aegis.kv.proto.HistoryRequest;
import io.aegis.kv.proto.HistoryResponse;
import io.aegis.kv.proto.KvCommand;
import io.aegis.kv.proto.KvEvent;
import io.aegis.kv.proto.KvQuery;
import io.aegis.kv.proto.KvQueryResult;
import io.aegis.kv.proto.KvServiceGrpc;
import io.aegis.kv.proto.PutCmd;
import io.aegis.kv.proto.PutRequest;
import io.aegis.kv.proto.PutResponse;
import io.aegis.kv.proto.RangeRequest;
import io.aegis.kv.proto.RangeResponse;
import io.aegis.kv.proto.WatchRequest;
import io.aegis.kv.service.KvCommandSubmitter;
import io.aegis.kv.service.KvEventBus;
import io.grpc.Status;
import io.grpc.stub.ServerCallStreamObserver;
import io.grpc.stub.StreamObserver;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;

/**
 * gRPC frontend for {@link io.aegis.kv.statemachine.KvStateMachine}.
 *
 * <p>All writes funnel through {@link KvCommandSubmitter} into the Raft log.
 * Reads use the linearizable read path. Watches subscribe to the in-process
 * {@link KvEventBus}, which is fed by every replica's state machine — so a
 * client connected to <em>any</em> live replica sees the same committed event
 * stream. That satisfies the spec's "watch survives leader failover" criterion
 * for clients connected to a surviving node.</p>
 */
public class KvServiceImpl extends KvServiceGrpc.KvServiceImplBase {

    private static final Logger log = LoggerFactory.getLogger(KvServiceImpl.class);

    private final KvCommandSubmitter submitter;
    private final KvEventBus eventBus;

    public KvServiceImpl(KvCommandSubmitter submitter, KvEventBus eventBus) {
        this.submitter = submitter;
        this.eventBus = eventBus;
    }

    @Override
    public void put(PutRequest req, StreamObserver<PutResponse> obs) {
        if (req.getKey().isEmpty()) {
            obs.onError(Status.INVALID_ARGUMENT.withDescription("key is required").asRuntimeException());
            return;
        }
        final KvCommand cmd = KvCommand.newBuilder()
                .setPut(PutCmd.newBuilder()
                        .setKey(req.getKey())
                        .setValue(req.getValue())
                        .build())
                .build();
        try {
            final PutResponse resp = submitter.submit(cmd).getPut();
            obs.onNext(resp);
            obs.onCompleted();
        } catch (IOException e) {
            log.warn("put failed: {}", e.toString());
            obs.onError(Status.UNAVAILABLE.withDescription(e.getMessage()).withCause(e).asRuntimeException());
        }
    }

    @Override
    public void delete(DeleteRequest req, StreamObserver<DeleteResponse> obs) {
        if (req.getKey().isEmpty()) {
            obs.onError(Status.INVALID_ARGUMENT.withDescription("key is required").asRuntimeException());
            return;
        }
        final KvCommand cmd = KvCommand.newBuilder()
                .setDelete(DeleteCmd.newBuilder().setKey(req.getKey()).build())
                .build();
        try {
            final DeleteResponse resp = submitter.submit(cmd).getDelete();
            obs.onNext(resp);
            obs.onCompleted();
        } catch (IOException e) {
            log.warn("delete failed: {}", e.toString());
            obs.onError(Status.UNAVAILABLE.withDescription(e.getMessage()).withCause(e).asRuntimeException());
        }
    }

    @Override
    public void get(GetRequest req, StreamObserver<GetResponse> obs) {
        if (req.getKey().isEmpty()) {
            obs.onError(Status.INVALID_ARGUMENT.withDescription("key is required").asRuntimeException());
            return;
        }
        try {
            final KvQueryResult r = submitter.query(KvQuery.newBuilder().setGet(req).build());
            obs.onNext(r.getGet());
            obs.onCompleted();
        } catch (IOException e) {
            obs.onError(Status.UNAVAILABLE.withDescription(e.getMessage()).withCause(e).asRuntimeException());
        }
    }

    @Override
    public void range(RangeRequest req, StreamObserver<RangeResponse> obs) {
        try {
            final KvQueryResult r = submitter.query(KvQuery.newBuilder().setRange(req).build());
            obs.onNext(r.getRange());
            obs.onCompleted();
        } catch (IOException e) {
            obs.onError(Status.UNAVAILABLE.withDescription(e.getMessage()).withCause(e).asRuntimeException());
        }
    }

    @Override
    public void history(HistoryRequest req, StreamObserver<HistoryResponse> obs) {
        if (req.getKey().isEmpty()) {
            obs.onError(Status.INVALID_ARGUMENT.withDescription("key is required").asRuntimeException());
            return;
        }
        try {
            final KvQueryResult r = submitter.query(KvQuery.newBuilder().setHistory(req).build());
            obs.onNext(r.getHistory());
            obs.onCompleted();
        } catch (IOException e) {
            obs.onError(Status.UNAVAILABLE.withDescription(e.getMessage()).withCause(e).asRuntimeException());
        }
    }

    @Override
    public void watch(WatchRequest req, StreamObserver<KvEvent> obs) {
        final ServerCallStreamObserver<KvEvent> serverObs = (ServerCallStreamObserver<KvEvent>) obs;
        final var subscription = eventBus.subscribe(req.getKeyPrefix(), event -> {
            if (!serverObs.isCancelled()) {
                serverObs.onNext(event);
            }
        });
        serverObs.setOnCancelHandler(subscription::cancel);
    }
}
