/*
 * Faz 2.3: Cooja olmadan SLIP/JSON birim testi.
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
    // IPv6 çerçevesi: payload 4 bayt, END ve ESC içerir
    byte[] ip = new byte[44];
    ip[0] = 0x60; ip[5] = 4; ip[6] = 17;
    ip[40] = (byte) 0xC0; ip[41] = (byte) 0xDB; ip[42] = 1; ip[43] = (byte) 0xC0;
    byte[] enc = Slip.encode(ip);
    List<byte[]> got = new ArrayList<>();
    Slip d = new Slip(got::add);
    for (byte b : "log satiri\n".getBytes()) d.feed(b);   // çerçeve dışı metin
    for (byte b : enc) d.feed(b);
    for (byte b : Slip.encode(new byte[] {'?', 'P'})) d.feed(b);
    check(got.size() == 3, "3 çerçeve (metin, ipv6, ?P): " + got.size());
    check(Slip.classify(got.get(0)) == Slip.Kind.TEXT, "metin çerçevesi");
    check(Arrays.equals(got.get(1), ip), "IPv6 kaçış çözme bayt-bayt");
    check(Slip.classify(got.get(1)) == Slip.Kind.IPV6, "IPv6 sınıflandırma");
    check(Slip.classify(got.get(2)) == Slip.Kind.PREFIX_REQUEST, "?P sınıflandırma");
    byte[] bad = Arrays.copyOf(ip, 43);
    check(Slip.classify(bad) == Slip.Kind.TEXT, "uzunluğu tutarsız IPv6 -> metin");
    byte[] pfx = new byte[16]; pfx[0] = (byte) 0xfd;
    byte[] rep = Slip.prefixReply(pfx);
    check(rep.length == 12 && rep[0] == (byte) 0xC0 && rep[1] == '!' && rep[2] == 'P' && rep[3] == (byte) 0xfd
          && rep[11] == (byte) 0xC0, "!P yanıtı");

    String js = "{\"body\":{\"pkts\":[{\"data_hex\":\"60ff\",\"t_rx_us\":2000,\"src\":\"fd00::1\"}],\"until_us\":3000,"
              + "\"reason\":\"a\\\"b\\u00e7\"},\"type\":\"ADVANCE\"}";
    Object m = MiniJson.parse(js);
    @SuppressWarnings("unchecked") Map<String, Object> top = (Map<String, Object>) m;
    Map<String, Object> body = MiniJson.obj(m, "body");
    check(MiniJson.str(top, "type").equals("ADVANCE"), "type");
    check(MiniJson.num(body, "until_us") == 3000, "until_us");
    @SuppressWarnings("unchecked") Map<String, Object> p0 = (Map<String, Object>) MiniJson.list(body, "pkts").get(0);
    check(MiniJson.num(p0, "t_rx_us") == 2000 && Arrays.equals(MiniJson.unhex(MiniJson.str(p0, "data_hex")),
          new byte[] {0x60, (byte) 0xff}), "pkt alanları");
    check(MiniJson.str(body, "reason").equals("a\"bç"), "kaçış/unicode");
    check(MiniJson.hex(new byte[] {0, (byte) 0xab}).equals("00ab"), "hex");
    boolean threw = false;
    try { MiniJson.parse("{\"a\":1.5}"); } catch (IllegalArgumentException e) { threw = true; }
    check(threw, "kesirli sayı reddedilir");
    System.out.println(fails == 0 ? "SELFTEST OK" : "SELFTEST FAIL " + fails);
    System.exit(fails == 0 ? 0 : 1);
  }
}
