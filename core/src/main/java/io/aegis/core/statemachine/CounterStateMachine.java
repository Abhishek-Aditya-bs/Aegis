package io.aegis.core.statemachine;

import org.apache.ratis.server.protocol.TermIndex;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Demo state machine for M1: a replicated counter.
 *
 * <p>Payload format: an 8-byte big-endian long {@code delta} added to the counter
 * on apply. Query payload is ignored; query returns the current counter as an
 * 8-byte long.</p>
 *
 * <p>Used by core's standalone demo and by tests that need a non-trivial state
 * machine to exercise leader election and log replication without depending on
 * the lock module.</p>
 */
public class CounterStateMachine extends AegisStateMachine {

    private static final Logger log = LoggerFactory.getLogger(CounterStateMachine.class);

    private final AtomicLong counter = new AtomicLong(0L);

    @Override
    protected ByteString apply(TermIndex termIndex, ByteString payload) {
        final long delta = decodeLong(payload);
        final long updated = counter.addAndGet(delta);
        log.debug("apply term={} index={} delta={} -> {}",
                termIndex.getTerm(), termIndex.getIndex(), delta, updated);
        return encodeLong(updated);
    }

    @Override
    protected ByteString query(ByteString queryPayload) {
        return encodeLong(counter.get());
    }

    @Override
    protected void takeSnapshot(Path target) throws IOException {
        try (var os = Files.newOutputStream(target);
             var dos = new DataOutputStream(os)) {
            dos.writeLong(counter.get());
        }
    }

    @Override
    protected void restoreSnapshot(Path source) throws IOException {
        try (var is = Files.newInputStream(source);
             var dis = new DataInputStream(is)) {
            counter.set(dis.readLong());
        }
    }

    public long currentValue() {
        return counter.get();
    }

    public static ByteString encodeLong(long value) {
        return ByteString.copyFrom(ByteBuffer.allocate(Long.BYTES).putLong(value).array());
    }

    public static long decodeLong(ByteString bs) {
        if (bs.size() != Long.BYTES) {
            throw new IllegalArgumentException(
                    "expected " + Long.BYTES + "-byte long payload, got " + bs.size());
        }
        return ByteBuffer.wrap(bs.toByteArray()).getLong();
    }
}
