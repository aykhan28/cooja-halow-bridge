/*
 * Phase 2.3: SLIP/JSON unit test without Cooja.
 *   java -cp contiki-side/cooja-lockstep/lib/lockstep.jar contiki-side/cooja-lockstep/test/LockstepSelfTest.java
 */
import halowbridge.MiniJson;
import halowbridge.Slip;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

public class LockstepSelfTest {
  static int fails = 0;

  static void check(boolean ok, String what) {
    System.out.println((ok ? "PASS " : "FAIL ") + what);
    if (!ok) fails++;
  }

  public static void main(String[] a) {
    // IPv6 frame: 4-byte payload containing END and ESC
    byte[] ip = new byte[44];
    ip[0] = 0x60; ip[5] = 4; ip[6] = 17;
    ip[40] = (byte) 0xC0; ip[41] = (byte) 0xDB; ip[42] = 1; ip[43] = (byte) 0xC0;
    byte[] enc = Slip.encode(ip);
    List<byte[]> got = new ArrayList<>();
    Slip d = new Slip(got::add);
    for (byte b : "log line\n".getBytes()) d.feed(b);   // out-of-frame text
    for (byte b : enc) d.feed(b);
    for (byte b : Slip.encode(new byte[] {'?', 'P'})) d.feed(b);
    check(got.size() == 3, "3 frames (text, ipv6, ?P): " + got.size());
    check(Slip.classify(got.get(0)) == Slip.Kind.TEXT, "text frame");
    check(Arrays.equals(got.get(1), ip), "IPv6 unescape byte-by-byte");
    check(Slip.classify(got.get(1)) == Slip.Kind.IPV6, "IPv6 classification");
    check(Slip.classify(got.get(2)) == Slip.Kind.PREFIX_REQUEST, "?P classification");
    byte[] bad = Arrays.copyOf(ip, 43);
    check(Slip.classify(bad) == Slip.Kind.TEXT, "mismatched-length IPv6 -> text");
    byte[] pfx = new byte[16]; pfx[0] = (byte) 0xfd;
    byte[] rep = Slip.prefixReply(pfx);
    check(rep.length == 12 && rep[0] == (byte) 0xC0 && rep[1] == '!' && rep[2] == 'P' && rep[3] == (byte) 0xfd
          && rep[11] == (byte) 0xC0, "!P reply");

    String js = "{\"body\":{\"pkts\":[{\"data_hex\":\"60ff\",\"t_rx_us\":2000,\"src\":\"fd00::1\"}],\"until_us\":3000,"
              + "\"reason\":\"a\\\"b\\u00e7\"},\"type\":\"ADVANCE\"}";
    Object m = MiniJson.parse(js);
    @SuppressWarnings("unchecked") Map<String, Object> top = (Map<String, Object>) m;
    Map<String, Object> body = MiniJson.obj(m, "body");
    check(MiniJson.str(top, "type").equals("ADVANCE"), "type");
    check(MiniJson.num(body, "until_us") == 3000, "until_us");
    @SuppressWarnings("unchecked") Map<String, Object> p0 = (Map<String, Object>) MiniJson.list(body, "pkts").get(0);
    check(MiniJson.num(p0, "t_rx_us") == 2000 && Arrays.equals(MiniJson.unhex(MiniJson.str(p0, "data_hex")),
          new byte[] {0x60, (byte) 0xff}), "pkt fields");
    check(MiniJson.str(body, "reason").equals("a\"b\u00e7"), "escape/unicode");
    check(MiniJson.hex(new byte[] {0, (byte) 0xab}).equals("00ab"), "hex");
    boolean threw = false;
    try { MiniJson.parse("{\"a\":1.5}"); } catch (IllegalArgumentException e) { threw = true; }
    check(threw, "fractional number rejected");
    // Phase 3C: bridge control frames and JSON writer
    byte[] cf = Slip.ctrlFrame('H', new byte[] {0, 1, 0x0b, (byte) 0xb8, 2, 11, 12});
    List<byte[]> cfr = new ArrayList<>();
    Slip d2 = new Slip(cfr::add);
    for (byte b : cf) d2.feed(b);
    check(cfr.size() == 1 && Slip.classify(cfr.get(0)) == Slip.Kind.BRIDGE_CTRL && cfr.get(0)[3] == 'H'
          && cfr.get(0).length == 11, "#HBH control frame");
    check(Slip.classify("#HBJ{}".getBytes()) == Slip.Kind.BRIDGE_CTRL, "#HBJ telemetry frame");
    check(Slip.classify("#HB".getBytes()) == Slip.Kind.TEXT, "short # frame is text");
    String tj = "{\"kind\":\"br_status\",\"data\":{\"br\":1,\"net_us\":-1,\"seq\":[11,12],\"ok\":true,\"x\":null}}";
    check(MiniJson.write(MiniJson.parse(tj)).equals(tj), "JSON write round trip");
    System.out.println(fails == 0 ? "SELFTEST OK" : "SELFTEST FAIL " + fails);
    System.exit(fails == 0 ? 0 : 1);
  }
}
