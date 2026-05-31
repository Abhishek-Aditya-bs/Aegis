package io.aegis.core.statemachine;

import org.apache.ratis.proto.RaftProtos.LogEntryProto;
import org.apache.ratis.protocol.Message;
import org.apache.ratis.protocol.RaftGroupId;
import org.apache.ratis.server.RaftServer;
import org.apache.ratis.server.protocol.TermIndex;
import org.apache.ratis.server.storage.RaftStorage;
import org.apache.ratis.statemachine.StateMachineStorage;
import org.apache.ratis.statemachine.TransactionContext;
import org.apache.ratis.statemachine.impl.BaseStateMachine;
import org.apache.ratis.statemachine.impl.SimpleStateMachineStorage;
import org.apache.ratis.statemachine.impl.SingleFileSnapshotInfo;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.apache.ratis.util.MD5FileUtil;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.File;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.CompletableFuture;
import java.util.function.LongConsumer;

/**
 * Common base for AEGIS state machines. Handles snapshotting boilerplate and
 * exposes a tighter contract: subclasses implement {@link #apply(TermIndex, ByteString)}
 * for committed writes, {@link #query(ByteString)} for reads, and
 * {@link #takeSnapshot(Path)} / {@link #restoreSnapshot(Path)} for persistence.
 *
 * <p>This is the only abstraction the rest of AEGIS needs to understand
 * about Ratis. It deliberately does <em>not</em> expose Ratis types to
 * downstream modules so that the consensus engine remains swappable.</p>
 */
public abstract class AegisStateMachine extends BaseStateMachine {

    private static final Logger log = LoggerFactory.getLogger(AegisStateMachine.class);

    private final SimpleStateMachineStorage storage = new SimpleStateMachineStorage();

    /**
     * Optional hook invoked when a snapshot is successfully written. Receives
     * the snapshot's log index. Wired by RaftMetrics so {@link io.aegis.core.telemetry.RaftEvent.SnapshotInstalled}
     * events fire without coupling the state machine to telemetry types.
     */
    private volatile LongConsumer snapshotListener = idx -> { };

    public void setSnapshotListener(LongConsumer listener) {
        this.snapshotListener = (listener == null) ? idx -> { } : listener;
    }

    @Override
    public void initialize(RaftServer server, RaftGroupId groupId, RaftStorage raftStorage) throws IOException {
        super.initialize(server, groupId, raftStorage);
        storage.init(raftStorage);
        loadLatestSnapshot();
    }

    @Override
    public void reinitialize() throws IOException {
        loadLatestSnapshot();
    }

    @Override
    public StateMachineStorage getStateMachineStorage() {
        return storage;
    }

    @Override
    public CompletableFuture<Message> applyTransaction(TransactionContext trx) {
        final LogEntryProto entry = trx.getLogEntry();
        final TermIndex termIndex = TermIndex.valueOf(entry);
        final ByteString payload = entry.getStateMachineLogEntry().getLogData();

        try {
            final ByteString result = apply(termIndex, payload);
            updateLastAppliedTermIndex(termIndex.getTerm(), termIndex.getIndex());
            return CompletableFuture.completedFuture(Message.valueOf(result));
        } catch (Exception e) {
            log.error("apply failed at {}: {}", termIndex, e.toString(), e);
            return CompletableFuture.failedFuture(e);
        }
    }

    @Override
    public CompletableFuture<Message> query(Message request) {
        try {
            final ByteString result = query(request.getContent());
            return CompletableFuture.completedFuture(Message.valueOf(result));
        } catch (Exception e) {
            return CompletableFuture.failedFuture(e);
        }
    }

    @Override
    public long takeSnapshot() {
        final TermIndex last = getLastAppliedTermIndex();
        if (last == null || last.getIndex() < 0) {
            return -1L;
        }
        final File snapshotFile = storage.getSnapshotFile(last.getTerm(), last.getIndex());
        try {
            takeSnapshot(snapshotFile.toPath());
            MD5FileUtil.computeAndSaveMd5ForFile(snapshotFile);
            storage.loadLatestSnapshot();
            log.info("snapshot taken at {} -> {}", last, snapshotFile);
            try {
                snapshotListener.accept(last.getIndex());
            } catch (RuntimeException re) {
                log.warn("snapshot listener threw: {}", re.toString());
            }
            return last.getIndex();
        } catch (IOException e) {
            log.error("snapshot write failed at {}", last, e);
            return -1L;
        }
    }

    private void loadLatestSnapshot() throws IOException {
        final SingleFileSnapshotInfo snapshot = storage.getLatestSnapshot();
        if (snapshot == null) {
            log.info("no snapshot present, starting from empty state");
            return;
        }
        final Path path = snapshot.getFile().getPath();
        if (!Files.exists(path)) {
            log.warn("snapshot file missing on disk: {}", path);
            return;
        }
        restoreSnapshot(path);
        final TermIndex ti = snapshot.getTermIndex();
        setLastAppliedTermIndex(ti);
        log.info("restored snapshot {} from {}", ti, path);
    }

    /**
     * Apply a committed log entry. Implementations must be deterministic — same
     * {@code payload} must produce identical state on every replica.
     */
    protected abstract ByteString apply(TermIndex termIndex, ByteString payload);

    /**
     * Read-only query against the current state.
     */
    protected abstract ByteString query(ByteString queryPayload);

    /**
     * Write the full state to the given path. Used during snapshotting.
     */
    protected abstract void takeSnapshot(Path target) throws IOException;

    /**
     * Restore state from a previously-written snapshot at the given path.
     */
    protected abstract void restoreSnapshot(Path source) throws IOException;
}
