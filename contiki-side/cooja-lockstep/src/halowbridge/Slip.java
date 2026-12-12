package halowbridge;

import java.io.ByteArrayOutputStream;
import java.util.function.Consumer;

/**
 * SLIP (RFC 1055) kodlama/çözme ve tunslip6 ile aynı çerçeve sınıflandırması
 * (tools/serial-io/tunslip6.c serial_to_tun): '!' yapılandırma, '?' istek, '\r' hata ayıklama satırı,
 * IPv6 (sürüm 6 + tutarlı payload uzunluğu) veya metin. Çerçeveler arasında gelen düz log metni bir sonraki
 * END ile ayrı bir "metin çerçevesi" olur; Contiki slip_write() her çerçeveyi END ile açıp kapattığından
 * metin bir IPv6 çerçevesine karışmaz.
 */
public final class Slip {
  public static final int END = 0xC0, ESC = 0xDB, ESC_END = 0xDC, ESC_ESC = 0xDD;
  public static final int MAX_FRAME = 4096;

  public enum Kind { IPV6, PREFIX_REQUEST, CONFIG, DEBUG, TEXT }

  private final ByteArrayOutputStream frame = new ByteArrayOutputStream();
  private final Consumer<byte[]> sink;
  private boolean esc;
  public long overflow;

  public Slip(Consumer<byte[]> sink) {
    this.sink = sink;
  }

  /** Seri porttan gelen tek bayt. Tamamlanan çerçeve sink'e verilir. */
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
    if (frame.size() >= MAX_FRAME) { // çerçevesiz uzun metin: at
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
    if (f.length >= 40 && (f[0] & 0xF0) == 0x60) {
      int plen = ((f[4] & 0xFF) << 8) | (f[5] & 0xFF);
      if (40 + plen == f.length) return Kind.IPV6;
    }
    return Kind.TEXT;
  }

  /** tunslip6'nın '?P' yanıtı: '!' 'P' + önekin ilk 8 baytı (SLIP kodlu). */
  public static byte[] prefixReply(byte[] prefix16) {
    byte[] r = new byte[10];
    r[0] = '!';
    r[1] = 'P';
    System.arraycopy(prefix16, 0, r, 2, 8);
    return encode(r);
  }
}
