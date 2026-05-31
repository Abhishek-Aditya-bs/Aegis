package io.aegis.core.statemachine;

import org.apache.ratis.server.protocol.TermIndex;
import org.apache.ratis.thirdparty.com.google.protobuf.ByteString;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class CounterStateMachineTest {

    @Test
    void applyAddsDeltaAndReturnsCurrentValue() {
        final CounterStateMachine sm = new CounterStateMachine();
        final ByteString result = sm.apply(TermIndex.valueOf(1, 1), CounterStateMachine.encodeLong(5L));
        assertThat(CounterStateMachine.decodeLong(result)).isEqualTo(5L);
        assertThat(sm.currentValue()).isEqualTo(5L);
    }

    @Test
    void multipleAppliesAccumulate() {
        final CounterStateMachine sm = new CounterStateMachine();
        sm.apply(TermIndex.valueOf(1, 1), CounterStateMachine.encodeLong(3L));
        sm.apply(TermIndex.valueOf(1, 2), CounterStateMachine.encodeLong(-1L));
        sm.apply(TermIndex.valueOf(1, 3), CounterStateMachine.encodeLong(10L));
        assertThat(sm.currentValue()).isEqualTo(12L);
    }

    @Test
    void queryReturnsCurrentValue() {
        final CounterStateMachine sm = new CounterStateMachine();
        sm.apply(TermIndex.valueOf(1, 1), CounterStateMachine.encodeLong(42L));
        final ByteString result = sm.query(ByteString.EMPTY);
        assertThat(CounterStateMachine.decodeLong(result)).isEqualTo(42L);
    }

    @Test
    void snapshotRoundTripPreservesValue(@TempDir Path tmp) throws IOException {
        final CounterStateMachine sm1 = new CounterStateMachine();
        sm1.apply(TermIndex.valueOf(2, 7), CounterStateMachine.encodeLong(1234L));
        final Path snap = tmp.resolve("snap.bin");
        sm1.takeSnapshot(snap);

        assertThat(Files.size(snap)).isEqualTo(Long.BYTES);

        final CounterStateMachine sm2 = new CounterStateMachine();
        sm2.restoreSnapshot(snap);
        assertThat(sm2.currentValue()).isEqualTo(1234L);
    }

    @Test
    void decodeLongRejectsWrongSize() {
        assertThatThrownBy(() ->
                CounterStateMachine.decodeLong(ByteString.copyFromUtf8("hi")))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void encodeLongRoundTrip() {
        for (long v : new long[]{0L, 1L, -1L, Long.MAX_VALUE, Long.MIN_VALUE}) {
            assertThat(CounterStateMachine.decodeLong(CounterStateMachine.encodeLong(v))).isEqualTo(v);
        }
    }
}
