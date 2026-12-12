package halowbridge;

import java.io.ByteArrayOutputStream;
import java.util.function.Consumer;

/**
 * SLIP (RFC 1055) encoding/decoding and frame classification matching tunslip6
 * (tools/serial-io/tunslip6.c serial_to_tun): '!' config, '?' request, '\r' debug line,
 * IPv6 (version 6 + consistent payload length), or text. Plain log text arriving between frames
 * becomes a separate "text frame" on the next END; since Contiki slip_write() opens and closes
 * each frame with END, text does not mix into an IPv6 frame.
 */
public final class Slip {
  public static final int END = 0xC0, ESC = 0xDB, ESC_END = 0xDC, ESC_ESC = 0xDD;
  public static final int MAX_FRAME = 4096;

  public enum Kind { IPV6, PREFIX_REQUEST, CONFIG, DEBUG, BRIDGE_CTRL, TEXT }

  /** Phase 3C bridge control frames ("#HB" + type), never IPv6 (first byte 0x6X). */
  public static final byte[] CTRL_MAGIC = {'#', 'H', 'B'};

  private final ByteArrayOutputStream frame = new ByteArrayOutputStream();
  private final Consumer<byte[]> sink;
  private boolean esc;
  public long overflow;

  public Slip(Consumer<byte[]> sink) {
    this.sink = sink;
  }

  /** Single byte received from the serial port. Completed frames are passed to sink. */
  public void feed(int b) {
    b &= 0xFF;
    if (b == END) {
      if (frame.size() > 0) {
        sink.accept(frame.toByteArray());
      }
      frame.reset();
      esc = false;
      return;
    }
    if (esc) {
      b = b == ESC_END ? END : b == ESC_ESC ? ESC : b;
      esc = false;
    } else if (b == ESC) {
      esc = true;
      return;
    }
    if (frame.size() >= MAX_FRAME) { // unframed long text: discard
      frame.reset();
      overflow++;
    }
    frame.write(b);
  }

  public static byte[] encode(byte[] data) {
    var out = new ByteArrayOutputStream(data.length + 8);
    out.write(END);
    for (byte x : data) {
      int b = x & 0xFF;
      if (b == END) {
        out.write(ESC);
        out.write(ESC_END);
      } else if (b == ESC) {
        out.write(ESC);
        out.write(ESC_ESC);
      } else {
        out.write(b);
      }
    }
    out.write(END);
    return out.toByteArray();
  }

  public static Kind classify(byte[] f) {
    if (f.length >= 2 && f[0] == '?' && f[1] == 'P') return Kind.PREFIX_REQUEST;
    if (f.length >= 1 && (f[0] == '!' || f[0] == '?')) return Kind.CONFIG;
    if (f.length >= 1 && f[0] == '\r') return Kind.DEBUG;
    if (f.length >= 4 && f[0] == '#' && f[1] == 'H' && f[2] == 'B') return Kind.BRIDGE_CTRL;
    if (f.length >= 40 && (f[0] & 0xF0) == 0x60) {
      int plen = ((f[4] & 0xFF) << 8) | (f[5] & 0xFF);
      if (40 + plen == f.length) return Kind.IPV6;
    }
    return Kind.TEXT;
  }

  /** Bridge control frame "#HB" + type + payload (SLIP-encoded). */
  public static byte[] ctrlFrame(char type, byte[] payload) {
    byte[] r = new byte[4 + payload.length];
    System.arraycopy(CTRL_MAGIC, 0, r, 0, 3);
    r[3] = (byte) type;
    System.arraycopy(payload, 0, r, 4, payload.length);
    return encode(r);
  }

  /** tunslip6 '?P' reply: '!' 'P' + first 8 bytes of the prefix (SLIP-encoded). */
  public static byte[] prefixReply(byte[] prefix16) {
    byte[] r = new byte[10];
    r[0] = '!';
    r[1] = 'P';
    System.arraycopy(prefix16, 0, r, 2, 8);
    return encode(r);
  }
}
