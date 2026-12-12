/*
 * Faz 2.0: JeroMQ (saf Java) DEALER <-> pyzmq ROUTER birlikte çalışabilirlik testi.
 *   java -cp 'third_party/jeromq/*' contiki-side/cooja-lockstep/test/JeromqSmoke.java <endpoint>
 * HELLO gönderir, broker'dan bir yanıt bekler (3 s), "JEROMQ_SMOKE ok ..." basar; aksi halde çıkış kodu 1.
 */
import org.zeromq.SocketType;
import org.zeromq.ZContext;
import org.zeromq.ZMQ;
import java.nio.charset.StandardCharsets;

public class JeromqSmoke {
  public static void main(String[] args) {
    String ep = args.length > 0 ? args[0] : "tcp://127.0.0.1:5555";
    try (ZContext ctx = new ZContext()) {
      ZMQ.Socket s = ctx.createSocket(SocketType.DEALER);
      s.setReceiveTimeOut(3000);
      s.connect(ep);
      s.send("{\"type\":\"HELLO\",\"body\":{\"name\":\"cooja\",\"proto\":2}}".getBytes(StandardCharsets.UTF_8));
      byte[] r = s.recv();
      if (r == null) { System.out.println("JEROMQ_SMOKE fail: timeout"); System.exit(1); }
      System.out.println("JEROMQ_SMOKE ok jeromq=" + ZMQ.getFullVersion() + " reply=" + new String(r, StandardCharsets.UTF_8));
    }
  }
}
