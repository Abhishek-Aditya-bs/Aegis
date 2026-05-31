package io.aegis.kv.statemachine;

import com.google.protobuf.ByteString;
import com.google.protobuf.InvalidProtocolBufferException;
import io.aegis.core.statemachine.AegisStateMachine;
import io.aegis.kv.proto.DeleteResponse;
import io.aegis.kv.proto.GetResponse;
import io.aegis.kv.proto.HistoryResponse;
import io.aegis.kv.proto.KvCommand;
import io.aegis.kv.proto.KvCommandResult;
import io.aegis.kv.proto.KvEntry;
import io.aegis.kv.proto.KvEvent;
import io.aegis.kv.proto.KvEventType;
import io.aegis.kv.proto.KvKeyHistory;
import io.aegis.kv.proto.KvQuery;
import io.aegis.kv.proto.KvQueryResult;
import io.aegis.kv.proto.KvSnapshot;
import io.aegis.kv.proto.PutResponse;
import io.aegis.kv.proto.RangeRequest;
import io.aegis.kv.proto.RangeResponse;
import org.apache.ratis.server.protocol.TermIndex;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.Deque;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.locks.ReentrantReadWriteLock;
import java.util.function.Consumer;

/**
 * Deterministic state machine for the AEGIS configuration store.
 *
 * <h3>Versioning model</h3>
 * Every key carries a per-key monotonic {@code version} (starts at 1, increments on
 * each Put or Delete) and a cluster-wide {@code mod_revision} (the Raft log index
 * at which the entry was applied). Both deletes and tombstones live in history;
 * a tombstone is a {@link KvEntry} with {@code deleted=true} and empty value.
 *
 * <h3>Determinism</h3>
 * Every command carries a leader-stamped {@code leader_timestamp_ms}; the state
 * machine reads time only from there. Same payload + same {@link TermIndex} ⇒
 * identical state on every replica.
 *
 * <h3>History bound</h3>
 * Each key retains up to {@code maxHistoryPerKey} most-recent entries; older
 * entries are dropped LIFO. Set in {@link #setMaxHistoryPerKey(int)}; 0 disables.
 */
public class KvStateMachine extends AegisStateMachine {

    private static final Logger log = LoggerFactory.getLogger(KvStateMachine.class);

    private final ReentrantReadWriteLock rwLock = new ReentrantReadWriteLock();
    // TreeMap so prefix range scans are efficient via subMap().
    private final TreeMap<String, Deque<KvEntry>> store = new TreeMap<>();

    private volatile Consumer<KvEvent> eventListener = e -> { };
    private volatile int maxHistoryPerKey = 1024;

    public void setEventListener(Consumer<KvEvent> listener) {
        this.eventListener = (listener != null) ? listener : (e -> { });
    }

    public void setMaxHistoryPerKey(int max) {
        if (max < 0) {
            throw new IllegalArgumentException("maxHistoryPerKey must be >= 0");
        }
        this.maxHistoryPerKey = max;
    }

    // ------------------------------------------------------------------
    // AegisStateMachine hooks
    // ------------------------------------------------------------------

    @Override
    protected org.apache.ratis.thirdparty.com.google.protobuf.ByteString apply(
            TermIndex termIndex, org.apache.ratis.thirdparty.com.google.protobuf.ByteString payload) {
        final KvCommand command;
        try {
            command = KvCommand.parseFrom(payload.toByteArray());
        } catch (InvalidProtocolBufferException e) {
            throw new IllegalArgumentException("malformed KvCommand at " + termIndex, e);
        }

        final long now = command.getLeaderTimestampMs();
        final long revision = termIndex.getIndex();

        rwLock.writeLock().lock();
        try {
            final KvCommandResult result = switch (command.getCommandCase()) {
                case PUT -> applyPut(command, revision, now);
                case DELETE -> applyDelete(command, revision, now);
                case COMMAND_NOT_SET -> throw new IllegalArgumentException("empty KvCommand at " + termIndex);
            };
            if (result.hasEmittedEvent()) {
                dispatchEvent(result.getEmittedEvent());
            }
            return toRatisByteString(result.toByteArray());
        } finally {
            rwLock.writeLock().unlock();
        }
    }

    @Override
    protected org.apache.ratis.thirdparty.com.google.protobuf.ByteString query(
            org.apache.ratis.thirdparty.com.google.protobuf.ByteString queryPayload) {
        final KvQuery q;
        try {
            q = KvQuery.parseFrom(queryPayload.toByteArray());
        } catch (InvalidProtocolBufferException e) {
            throw new IllegalArgumentException("malformed KvQuery", e);
        }

        rwLock.readLock().lock();
        try {
            final KvQueryResult.Builder result = KvQueryResult.newBuilder();
            switch (q.getQueryCase()) {
                case GET -> result.setGet(handleGet(q.getGet().getKey(), q.getGet().getVersion()));
                case RANGE -> result.setRange(handleRange(q.getRange()));
                case HISTORY -> result.setHistory(handleHistory(q.getHistory().getKey(), q.getHistory().getLimit()));
                case QUERY_NOT_SET -> throw new IllegalArgumentException("empty KvQuery");
            }
            return toRatisByteString(result.build().toByteArray());
        } finally {
            rwLock.readLock().unlock();
        }
    }

    @Override
    protected void takeSnapshot(Path target) throws IOException {
        rwLock.readLock().lock();
        try {
            final KvSnapshot.Builder b = KvSnapshot.newBuilder();
            final TermIndex last = getLastAppliedTermIndex();
            if (last != null) {
                b.setLastAppliedTerm(last.getTerm()).setLastAppliedIndex(last.getIndex());
            }
            store.forEach((key, history) ->
                    b.addKeys(KvKeyHistory.newBuilder()
                            .setKey(key)
                            .addAllVersions(history)
                            .build()));
            Files.write(target, b.build().toByteArray());
        } finally {
            rwLock.readLock().unlock();
        }
    }

    @Override
    protected void restoreSnapshot(Path source) throws IOException {
        final KvSnapshot snap = KvSnapshot.parseFrom(Files.readAllBytes(source));
        rwLock.writeLock().lock();
        try {
            store.clear();
            for (KvKeyHistory kh : snap.getKeysList()) {
                final Deque<KvEntry> history = new ArrayDeque<>(kh.getVersionsList());
                store.put(kh.getKey(), history);
            }
        } finally {
            rwLock.writeLock().unlock();
        }
    }

    // ------------------------------------------------------------------
    // Read-only helpers (visible to in-process callers and tests)
    // ------------------------------------------------------------------

    /** @return the latest {@link KvEntry} for {@code key}, or null. */
    public KvEntry latest(String key) {
        rwLock.readLock().lock();
        try {
            final Deque<KvEntry> history = store.get(key);
            return history == null ? null : history.peekLast();
        } finally {
            rwLock.readLock().unlock();
        }
    }

    /** @return true if {@code key} has a value (i.e. its newest entry is not a tombstone). */
    public boolean hasLiveValue(String key) {
        final KvEntry e = latest(key);
        return e != null && !e.getDeleted();
    }

    /** @return number of distinct keys (including tombstoned). */
    public int keyCount() {
        rwLock.readLock().lock();
        try {
            return store.size();
        } finally {
            rwLock.readLock().unlock();
        }
    }

    // ------------------------------------------------------------------
    // Command handlers
    // ------------------------------------------------------------------

    private KvCommandResult applyPut(KvCommand cmd, long revision, long now) {
        final String key = cmd.getPut().getKey();
        final com.google.protobuf.ByteString value = cmd.getPut().getValue();

        final Deque<KvEntry> history = store.computeIfAbsent(key, k -> new ArrayDeque<>());
        final KvEntry previous = history.peekLast();
        final boolean hadPrevious = previous != null && !previous.getDeleted();
        final long nextVersion = (previous == null ? 0L : previous.getVersion()) + 1L;

        final KvEntry entry = KvEntry.newBuilder()
                .setKey(key)
                .setValue(value)
                .setVersion(nextVersion)
                .setModRevision(revision)
                .setEpochMs(now)
                .setDeleted(false)
                .build();
        appendBounded(history, entry);

        final PutResponse.Builder respB = PutResponse.newBuilder()
                .setEntry(entry)
                .setHadPrevious(hadPrevious);
        if (hadPrevious) {
            respB.setPrevious(previous);
        }
        final PutResponse resp = respB.build();

        final KvEvent.Builder eventB = KvEvent.newBuilder()
                .setType(KvEventType.PUT_EVENT)
                .setEntry(entry)
                .setHadPrevious(hadPrevious);
        if (hadPrevious) {
            eventB.setPrevious(previous);
        }

        log.debug("PUT key={} version={} mod_revision={}", key, nextVersion, revision);
        return KvCommandResult.newBuilder()
                .setPut(resp)
                .setEmittedEvent(eventB.build())
                .build();
    }

    private KvCommandResult applyDelete(KvCommand cmd, long revision, long now) {
        final String key = cmd.getDelete().getKey();
        final Deque<KvEntry> history = store.get(key);
        final KvEntry previous = (history == null) ? null : history.peekLast();
        final boolean hadPrevious = previous != null && !previous.getDeleted();

        if (!hadPrevious) {
            // Deleting an unknown or already-tombstoned key is a no-op; do not
            // append another tombstone and do not emit an event.
            final DeleteResponse.Builder respB = DeleteResponse.newBuilder().setDeleted(false);
            if (previous != null) {
                respB.setPrevious(previous).setHadPrevious(false);
            }
            return KvCommandResult.newBuilder().setDelete(respB.build()).build();
        }

        final long nextVersion = previous.getVersion() + 1L;
        final KvEntry tombstone = KvEntry.newBuilder()
                .setKey(key)
                .setValue(com.google.protobuf.ByteString.EMPTY)
                .setVersion(nextVersion)
                .setModRevision(revision)
                .setEpochMs(now)
                .setDeleted(true)
                .build();
        appendBounded(history, tombstone);

        final DeleteResponse resp = DeleteResponse.newBuilder()
                .setDeleted(true)
                .setPrevious(previous)
                .setHadPrevious(true)
                .setTombstone(tombstone)
                .build();

        final KvEvent event = KvEvent.newBuilder()
                .setType(KvEventType.DELETE_EVENT)
                .setEntry(tombstone)
                .setPrevious(previous)
                .setHadPrevious(true)
                .build();

        log.debug("DELETE key={} version={} mod_revision={}", key, nextVersion, revision);
        return KvCommandResult.newBuilder()
                .setDelete(resp)
                .setEmittedEvent(event)
                .build();
    }

    private void appendBounded(Deque<KvEntry> history, KvEntry entry) {
        history.addLast(entry);
        if (maxHistoryPerKey > 0) {
            while (history.size() > maxHistoryPerKey) {
                history.pollFirst();
            }
        }
    }

    // ------------------------------------------------------------------
    // Query handlers
    // ------------------------------------------------------------------

    private GetResponse handleGet(String key, long version) {
        final Deque<KvEntry> history = store.get(key);
        if (history == null || history.isEmpty()) {
            return GetResponse.newBuilder().setFound(false).build();
        }
        if (version <= 0) {
            final KvEntry latest = history.peekLast();
            // Return latest entry even if it's a tombstone — the caller can read
            // deleted=true. This keeps Get(latest) symmetric with History().
            return GetResponse.newBuilder().setFound(true).setEntry(latest).build();
        }
        for (KvEntry e : history) {
            if (e.getVersion() == version) {
                return GetResponse.newBuilder().setFound(true).setEntry(e).build();
            }
        }
        return GetResponse.newBuilder().setFound(false).build();
    }

    private RangeResponse handleRange(RangeRequest req) {
        final String prefix = req.getKeyPrefix();
        final int limit = req.getLimit();
        final boolean includeDeleted = req.getIncludeDeleted();

        final Map<String, Deque<KvEntry>> view;
        if (prefix.isEmpty()) {
            view = store;
        } else {
            // TreeMap subMap with inclusive lower and exclusive upper based on
            // bumping the prefix's last code point.
            final String upper = prefixUpperBound(prefix);
            view = (upper == null)
                    ? store.tailMap(prefix, true)
                    : store.subMap(prefix, true, upper, false);
        }

        final RangeResponse.Builder b = RangeResponse.newBuilder();
        int added = 0;
        for (Map.Entry<String, Deque<KvEntry>> e : view.entrySet()) {
            final KvEntry latest = e.getValue().peekLast();
            if (latest == null) continue;
            if (latest.getDeleted() && !includeDeleted) continue;
            b.addEntries(latest);
            added++;
            if (limit > 0 && added >= limit) break;
        }
        return b.build();
    }

    private HistoryResponse handleHistory(String key, int limit) {
        final Deque<KvEntry> history = store.get(key);
        final HistoryResponse.Builder b = HistoryResponse.newBuilder();
        if (history == null) return b.build();

        // Snapshot to a list and emit newest-first.
        final List<KvEntry> snapshot = new ArrayList<>(history);
        snapshot.sort(Comparator.comparingLong(KvEntry::getVersion).reversed());
        final int cap = (limit > 0) ? Math.min(limit, snapshot.size()) : snapshot.size();
        for (int i = 0; i < cap; i++) {
            b.addEntries(snapshot.get(i));
        }
        return b.build();
    }

    /**
     * Compute the exclusive upper bound of a prefix scan, by incrementing the
     * last UTF-16 code unit. Returns null if {@code prefix} is unbounded (e.g.
     * "￿").
     */
    static String prefixUpperBound(String prefix) {
        final char[] chars = prefix.toCharArray();
        for (int i = chars.length - 1; i >= 0; i--) {
            if (chars[i] != Character.MAX_VALUE) {
                chars[i]++;
                return new String(chars, 0, i + 1);
            }
        }
        return null;
    }

    // ------------------------------------------------------------------
    // Plumbing
    // ------------------------------------------------------------------

    private void dispatchEvent(KvEvent event) {
        try {
            eventListener.accept(event);
        } catch (Exception ex) {
            log.warn("event listener threw: {}", ex.toString());
        }
    }

    private static org.apache.ratis.thirdparty.com.google.protobuf.ByteString toRatisByteString(byte[] bytes) {
        return org.apache.ratis.thirdparty.com.google.protobuf.ByteString.copyFrom(bytes);
    }

    /** Suppress unused-import warnings for the protobuf ByteString reference. */
    @SuppressWarnings("unused")
    private static final Class<?> KEEP_BYTESTRING = ByteString.class;
}
