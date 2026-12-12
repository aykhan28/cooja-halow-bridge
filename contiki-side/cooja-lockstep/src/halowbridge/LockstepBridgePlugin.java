package halowbridge;

import java.io.BufferedWriter;
import java.io.IOException;
import java.net.InetAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import javax.swing.JInternalFrame;
import org.contikios.cooja.ClassDescription;
import org.contikios.cooja.Cooja;
import org.contikios.cooja.Mote;
import org.contikios.cooja.Plugin;
import org.contikios.cooja.PluginType;
import org.contikios.cooja.SimEventCentral;
import org.contikios.cooja.Simulation;
import org.contikios.cooja.TimeEvent;
import org.contikios.cooja.interfaces.SerialPort;
import org.jdom2.Element;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.zeromq.SocketType;
import org.zeromq.ZContext;
import org.zeromq.ZMQ;

/**
 * Phase 2.3 — Cooja lockstep client (docs/lockstep_design.md §5).
 *
 * <p>Drives the border router serial line directly instead of tunslip6: replies to '?P' requests
 * with '!P' + prefix, forwards IPv6 packets sent by the BR over SLIP to the broker via READY, and
 * writes packets arriving from the broker in ADVANCE to the BR over SLIP at t_rx. The barrier event
 * blocks the simulation thread at the end of each window (at exact time until) waiting for the next
 * ADVANCE → Cooja virtual clock advances in lockstep with the broker.
 *
 * <p>.csc configuration (plugin_config): broker, name, prefix, br_mote_id, events_log, recv_timeout_ms.
 *
 * <p>Phase 3A: several border routers are supported. {@code br_mote_id} and {@code prefix} then hold
 * comma-separated lists of equal length; BR i answers '?P' with prefix i, every prefix is announced in
 * HELLO, and a delivery is injected into the BR whose prefix matches the IPv6 destination (longest match).
 * With more than one BR, the TX/INJECT/PREFIX_REPLY event lines carry a trailing {@code br=<mote id>}.
 *
 * <p>Phase 3C (plugin_config {@code ctrl=true}): the plugin announces {@code caps:["ctrl"]} in HELLO and closes
 * the cross-layer loop inside Cooja (docs/cross_layer.md §5):
 * <ul>
 *   <li>ADVANCE.ctrl records are turned into bridge control frames on the BR serial lines: a
 *       {@code channel_blacklist} record (only with {@code apply_blacklist=true}) becomes "#HBH" (new TSCH hopping
 *       sequence, switch at least {@code hop_lead_ms} ahead) and a {@code raw_phase} record becomes "#HBS" (HaLow
 *       beacon interval and delay to the next uplink target instant of the BR's STA). The latest state is cached
 *       and re-sent when a BR asks for it with "#HB?".</li>
 *   <li>"#HBJ" telemetry frames from a BR ({@code tsch_hopping}, {@code br_status}) become CTRL messages to the
 *       broker, stamped with the virtual time of the frame and sent before READY of their window.</li>
 * </ul>
 */
@ClassDescription("HaLow lockstep bridge")
@PluginType(PluginType.PType.SIM_CONTROL_PLUGIN)
public class LockstepBridgePlugin implements Plugin {
  private static final Logger logger = LoggerFactory.getLogger(LockstepBridgePlugin.class);

  private final Simulation sim;
  private String broker = "tcp://127.0.0.1:5555";
  private String name = "cooja";
  private String prefix = "fd00::/64";
  private String brMoteIds = "1";
  private String eventsLog = "";
  private int recvTimeoutMs = 30000;
  private boolean ctrl;
  private boolean applyBlacklist;
  private int hopLeadMs = 3000;

  private ZContext ctx;
  private ZMQ.Socket sock;
  private BufferedWriter events;
  private SimEventCentral.LogOutputListener logListener;

  /** One border router: its mote, serial line, SLIP decoder and the IPv6 prefix it serves. */
  private static final class Br {
    final int moteId;
    final String prefix;
    final byte[] prefixBytes;
    final int prefixLen;
    SerialPort serial;
    Slip slip;

    Br(int moteId, String prefix) {
      this.moteId = moteId;
      this.prefix = prefix;
      String[] parts = prefix.split("/");
      try {
        this.prefixBytes = InetAddress.getByName(parts[0]).getAddress();
      } catch (IOException e) {
        throw new IllegalArgumentException("invalid prefix: " + prefix, e);
      }
      this.prefixLen = parts.length > 1 ? Integer.parseInt(parts[1]) : 64;
      if (prefixBytes.length != 16 || prefixLen < 0 || prefixLen > 128) {
        throw new IllegalArgumentException("invalid IPv6 prefix: " + prefix);
      }
    }

    boolean matches(byte[] addr, int off) {
      for (int bit = 0; bit < prefixLen; bit++) {
        int mask = 0x80 >> (bit & 7);
        if ((addr[off + (bit >> 3)] & mask) != (prefixBytes[bit >> 3] & mask)) return false;
      }
      return true;
    }
  }

  private final List<Br> brs = new ArrayList<>();

  private record Pending(long tUs, byte[] data) {}

  private final List<Pending> outbox = new ArrayList<>();

  /** Phase 3C: BR telemetry waiting for the next READY, and the cached control state. */
  private record CtrlOut(long tUs, String kind, String dataJson, int brId) {}

  private final List<CtrlOut> ctrlOutbox = new ArrayList<>();
  private int hopVersion, phaseVersion;
  private byte[] hopSeq;
  private Map<String, Object> phase;
  private long ctrlTx, ctrlRx, ctrlFrames, ctrlErrors;
  private boolean helloSent;
  private long windows, sent, injected, prefixReplies, textFrames, configFrames, deferred, unroutable;

  private final TimeEvent barrier = new TimeEvent() {
    @Override
    public void execute(long t) {
      onBarrier(t);
    }

    @Override
    public String toString() {
      return "LOCKSTEP BARRIER";
    }
  };

  public LockstepBridgePlugin(Simulation simulation, Cooja gui) {
    this.sim = simulation;
  }

  // ------------------------------------------------------------------ Plugin
  @Override
  public JInternalFrame getCooja() {
    return null;
  }

  @Override
  public boolean setConfigXML(Collection<Element> configXML, boolean visAvailable) {
    for (var e : configXML) {
      String v = e.getTextTrim();
      switch (e.getName()) {
        case "broker" -> broker = v;
        case "name" -> name = v;
        case "prefix" -> prefix = v;
        case "br_mote_id" -> brMoteIds = v;
        case "events_log" -> eventsLog = v;
        case "recv_timeout_ms" -> recvTimeoutMs = Integer.parseInt(v);
        case "ctrl" -> ctrl = Boolean.parseBoolean(v);
        case "apply_blacklist" -> applyBlacklist = Boolean.parseBoolean(v);
        case "hop_lead_ms" -> hopLeadMs = Integer.parseInt(v);
        default -> logger.warn("Unknown configuration key: {}", e.getName());
      }
    }
    return true;
  }

  @Override
  public Collection<Element> getConfigXML() {
    var l = new ArrayList<Element>();
    l.add(new Element("broker").setText(broker));
    l.add(new Element("name").setText(name));
    l.add(new Element("prefix").setText(prefix));
    l.add(new Element("br_mote_id").setText(brMoteIds));
    l.add(new Element("events_log").setText(eventsLog));
    l.add(new Element("recv_timeout_ms").setText(String.valueOf(recvTimeoutMs)));
    if (ctrl) {
      l.add(new Element("ctrl").setText("true"));
      l.add(new Element("apply_blacklist").setText(String.valueOf(applyBlacklist)));
      l.add(new Element("hop_lead_ms").setText(String.valueOf(hopLeadMs)));
    }
    return l;
  }

  @Override
  public void startPlugin() {
    String[] ids = brMoteIds.split(",");
    String[] prefixes = prefix.split(",");
    if (ids.length != prefixes.length) {
      throw new IllegalArgumentException("br_mote_id and prefix lists differ in length: " + brMoteIds + " / " + prefix);
    }
    for (int i = 0; i < ids.length; i++) {
      var b = new Br(Integer.parseInt(ids[i].trim()), prefixes[i].trim());
      Mote m = sim.getMoteWithID(b.moteId);
      if (m == null || !(m.getInterfaces().getLog() instanceof SerialPort sp)) {
        throw new IllegalStateException("BR mote " + b.moteId + " not found or has no serial port");
      }
      b.serial = sp;
      b.slip = new Slip(f -> onFrame(b, f));
      sp.getSerialDataTriggers().addTrigger(this, (op, x) -> b.slip.feed(x));
      brs.add(b);
    }

    if (!eventsLog.isEmpty()) {
      try {
        events = Files.newBufferedWriter(Path.of(eventsLog), StandardCharsets.UTF_8);
      } catch (IOException e) {
        throw new IllegalStateException("failed to open events_log: " + eventsLog, e);
      }
      logListener = ev -> line("COOJA t_us=" + ev.getTime() + " id=" + ev.getMote().getID() + " " + ev.getMessage());
      sim.getEventCentral().addLogOutputListener(logListener);
    }

    ctx = new ZContext();
    sock = ctx.createSocket(SocketType.DEALER);
    sock.setLinger(0);
    sock.setReceiveTimeOut(recvTimeoutMs);
    sock.connect(broker);
    logger.info("Lockstep: broker={} name={} prefix={} br={} ctrl={} apply_blacklist={}", broker, name, prefix,
            brMoteIds, ctrl, applyBlacklist);
    // First barrier at t=0 (must be scheduled on the simulation thread): HELLO + first ADVANCE
    sim.invokeSimulationThread(() -> sim.scheduleEvent(barrier, sim.getSimulationTime()));
  }

  @Override
  public void closePlugin() {
    for (var b : brs) {
      if (b.serial != null) b.serial.getSerialDataTriggers().deleteTriggers(this);
    }
    if (logListener != null) sim.getEventCentral().removeLogOutputListener(logListener);
    closeEvents();
    if (ctx != null) ctx.close();
    ctx = null;
  }

  // ------------------------------------------------------------------ BR → broker
  private void onFrame(Br br, byte[] f) {
    long now = sim.getSimulationTime();
    switch (Slip.classify(f)) {
      case PREFIX_REQUEST -> {
        // Role of tunslip6; answered immediately on the host side (link delay L applies only to IPv6 packets)
        br.serial.writeArray(Slip.prefixReply(br.prefixBytes));
        prefixReplies++;
        line("BRIDGE t_us=" + now + " PREFIX_REPLY prefix=" + br.prefix + brTag(br));
      }
      case IPV6 -> {
        outbox.add(new Pending(now, f));
        line("BRIDGE t_us=" + now + " TX " + describe(f) + brTag(br));
      }
      case BRIDGE_CTRL -> onCtrlFrame(br, f, now);
      case CONFIG -> configFrames++;
      case DEBUG, TEXT -> textFrames++;
    }
  }

  // ------------------------------------------------------------------ Phase 3C control frames
  private void onCtrlFrame(Br br, byte[] f, long now) {
    ctrlFrames++;
    if (!ctrl) return;
    try {
      switch ((char) f[3]) {
        case '?' -> {
          line("BRIDGE t_us=" + now + " CTRL_REQUEST br=" + br.moteId);
          if (hopSeq != null) br.serial.writeArray(hopFrame());
          if (phase != null) writePhase(br, now);
        }
        case 'J' -> {
          Object o = MiniJson.parse(new String(f, 4, f.length - 4, StandardCharsets.UTF_8));
          @SuppressWarnings("unchecked")
          String kind = MiniJson.str((Map<String, Object>) o, "kind");
          ctrlOutbox.add(new CtrlOut(now, kind, MiniJson.write(MiniJson.obj(o, "data")), br.moteId));
        }
        default -> {
          ctrlErrors++;
          line("BRIDGE t_us=" + now + " CTRL_ERROR unknown frame type " + (f[3] & 0xFF) + brTag(br));
        }
      }
    } catch (IllegalArgumentException e) {
      ctrlErrors++;
      line("BRIDGE t_us=" + now + " CTRL_ERROR " + e.getMessage() + brTag(br));
    }
  }

  /** ADVANCE.ctrl record for this client, applied at the window start t. */
  @SuppressWarnings("unchecked")
  private void onCtrlRecord(Map<String, Object> r, long t) {
    ctrlRx++;
    String kind = MiniJson.str(r, "kind");
    Map<String, Object> data = MiniJson.obj(r, "data");
    switch (kind) {
      case "channel_blacklist" -> {
        List<Object> seq = MiniJson.list(data, "radio_hopping_sequence");
        if (!applyBlacklist || seq.isEmpty() || seq.size() > 16) {
          line("BRIDGE t_us=" + t + " CTRL_RX kind=" + kind + " applied=0");
          return;
        }
        hopSeq = new byte[seq.size()];
        for (int k = 0; k < hopSeq.length; k++) hopSeq[k] = (byte) (long) (Long) seq.get(k);
        hopVersion++;
        for (var b : brs) b.serial.writeArray(hopFrame());
        line("BRIDGE t_us=" + t + " CTRL_APPLY kind=" + kind + " version=" + hopVersion + " sequence="
                + MiniJson.write(seq) + " lead_ms=" + hopLeadMs);
      }
      case "raw_phase" -> {
        phase = data;
        phaseVersion++;
        for (var b : brs) writePhase(b, t);
        line("BRIDGE t_us=" + t + " CTRL_APPLY kind=" + kind + " version=" + phaseVersion + " data="
                + MiniJson.write(data));
      }
      default -> line("BRIDGE t_us=" + t + " CTRL_RX kind=" + kind);
    }
  }

  private byte[] hopFrame() {
    byte[] p = new byte[5 + hopSeq.length];
    p[0] = (byte) (hopVersion >> 8);
    p[1] = (byte) hopVersion;
    p[2] = (byte) (hopLeadMs >> 8);
    p[3] = (byte) hopLeadMs;
    p[4] = (byte) hopSeq.length;
    System.arraycopy(hopSeq, 0, p, 5, hopSeq.length);
    return Slip.ctrlFrame('H', p);
  }

  /** "#HBS": beacon interval and delay from now to the next target instant of this BR's STA. */
  private void writePhase(Br br, long now) {
    long beacon = MiniJson.num(phase, "beacon_us");
    long tbtt = MiniJson.num(phase, "tbtt_us");
    for (Object o : MiniJson.list(phase, "targets")) {
      List<?> tg = (List<?>) o;
      if ((Long) tg.get(0) != br.moteId) continue;
      long delay = Math.floorMod(tbtt + (Long) tg.get(1) - now, beacon);
      byte[] p = new byte[10];
      p[0] = (byte) (phaseVersion >> 8);
      p[1] = (byte) phaseVersion;
      for (int k = 0; k < 4; k++) {
        p[2 + k] = (byte) (beacon >> (24 - 8 * k));
        p[6 + k] = (byte) (delay >> (24 - 8 * k));
      }
      br.serial.writeArray(Slip.ctrlFrame('S', p));
      line("BRIDGE t_us=" + now + " CTRL_PHASE br=" + br.moteId + " beacon_us=" + beacon + " delay_us=" + delay);
    }
  }

  // ------------------------------------------------------------------ broker → BR
  private final class InjectEvent extends TimeEvent {
    private final Br br;
    private final byte[] data;

    InjectEvent(Br br, byte[] data) {
      this.br = br;
      this.data = data;
    }

    @Override
    public void execute(long t) {
      br.serial.writeArray(Slip.encode(data));
      injected++;
      line("BRIDGE t_us=" + t + " INJECT " + describe(data) + brTag(br));
    }
  }

  /** BR serving the IPv6 destination of {@code pkt} (longest prefix match), or null. */
  private Br routeTo(byte[] pkt) {
    if (pkt.length < 40) return null;
    Br best = null;
    for (var b : brs) {
      if (b.matches(pkt, 24) && (best == null || b.prefixLen > best.prefixLen)) best = b;
    }
    return best;
  }

  private String brTag(Br br) {
    return brs.size() > 1 ? " br=" + br.moteId : "";
  }

  // ------------------------------------------------------------------ barrier
  private void onBarrier(long t) {
    try {
      if (!helloSent) {
        var pl = new StringBuilder();
        for (var b : brs) {
          if (pl.length() > 0) pl.append(',');
          pl.append(MiniJson.quote(b.prefix));
        }
        send("{\"body\":{" + (ctrl ? "\"caps\":[\"ctrl\"]," : "") + "\"name\":" + MiniJson.quote(name)
                + ",\"prefixes\":[" + pl + "],\"proto\":2},\"type\":\"HELLO\"}");
        helloSent = true;
      } else {
        // Produced within [T, t); packets produced at exact time t (before the barrier) are deferred to the next window
        var sb = new StringBuilder();
        var keep = new ArrayList<Pending>();
        for (var p : outbox) {
          if (p.tUs() >= t) {
            keep.add(p);
            deferred++;
            continue;
          }
          if (sb.length() > 0) sb.append(',');
          sb.append("{\"data_hex\":\"").append(MiniJson.hex(p.data())).append("\",\"t_tx_us\":").append(p.tUs()).append('}');
          sent++;
        }
        outbox.clear();
        outbox.addAll(keep);
        // Phase 3C: BR telemetry of this window as CTRL messages, before READY (same deferral rule as packets)
        var keepCtrl = new ArrayList<CtrlOut>();
        for (var c : ctrlOutbox) {
          if (c.tUs() >= t) {
            keepCtrl.add(c);
            continue;
          }
          send("{\"body\":{\"data\":" + c.dataJson() + ",\"dst\":\"broker\",\"kind\":" + MiniJson.quote(c.kind())
                  + ",\"name\":" + MiniJson.quote(name) + ",\"t_us\":" + c.tUs() + "},\"type\":\"CTRL\"}");
          ctrlTx++;
          line("BRIDGE t_us=" + c.tUs() + " CTRL_TX kind=" + c.kind() + " br=" + c.brId() + " data=" + c.dataJson());
        }
        ctrlOutbox.clear();
        ctrlOutbox.addAll(keepCtrl);
        send("{\"body\":{\"name\":" + MiniJson.quote(name) + ",\"pkts\":[" + sb + "],\"t_us\":" + t
                + "},\"type\":\"READY\"}");
        windows++;
      }

      byte[] raw = sock.recv(); // simulation thread blocks here (barrier)
      if (raw == null) {
        fail(t, "broker did not respond within " + recvTimeoutMs + " ms");
        return;
      }
      Object msg = MiniJson.parse(new String(raw, StandardCharsets.UTF_8));
      @SuppressWarnings("unchecked")
      String type = MiniJson.str((Map<String, Object>) msg, "type");
      Map<String, Object> body = MiniJson.obj(msg, "body");
      if (type.equals("BYE")) {
        line("BRIDGE t_us=" + t + " SUMMARY windows=" + windows + " sent=" + sent + " injected=" + injected
                + " prefix_replies=" + prefixReplies + " text_frames=" + textFrames + " config_frames=" + configFrames
                + " deferred=" + deferred + " slip_overflow=" + slipOverflow()
                + (brs.size() > 1 ? " brs=" + brs.size() + " unroutable=" + unroutable : "")
                + (ctrl ? " ctrl_tx=" + ctrlTx + " ctrl_rx=" + ctrlRx + " ctrl_frames=" + ctrlFrames
                        + " ctrl_errors=" + ctrlErrors : "")
                + " bye=\"" + body.get("reason") + "\"");
        closeEvents();
        sim.stopSimulation((Integer) null);
        return;
      }
      if (!type.equals("ADVANCE")) {
        fail(t, "unexpected message: " + type);
        return;
      }
      long until = MiniJson.num(body, "until_us");
      if (until <= t) {
        fail(t, "ADVANCE until=" + until + " <= t=" + t);
        return;
      }
      for (Object o : MiniJson.list(body, "pkts")) {
        @SuppressWarnings("unchecked")
        var pk = (Map<String, Object>) o;
        long trx = MiniJson.num(pk, "t_rx_us");
        if (trx < t || trx >= until) {
          fail(t, "delivery t_rx=" + trx + " outside window [" + t + "," + until + ")");
          return;
        }
        byte[] data = MiniJson.unhex(MiniJson.str(pk, "data_hex"));
        Br dst = routeTo(data);
        if (dst == null) {
          unroutable++;
          line("BRIDGE t_us=" + t + " UNROUTABLE t_rx=" + trx + " " + describe(data));
          continue;
        }
        sim.scheduleEvent(new InjectEvent(dst, data), trx);
      }
      for (Object o : MiniJson.list(body, "ctrl")) {
        @SuppressWarnings("unchecked")
        var r = (Map<String, Object>) o;
        onCtrlRecord(r, t);
      }
      sim.scheduleEvent(barrier, until);
    } catch (RuntimeException e) {
      fail(t, "protocol error: " + e.getMessage());
    }
  }

  private void fail(long t, String why) {
    logger.error("Lockstep: {}", why);
    line("BRIDGE t_us=" + t + " ERROR " + why);
    try {
      send("{\"body\":{\"reason\":" + MiniJson.quote("cooja: " + why) + "},\"type\":\"BYE\"}");
    } catch (RuntimeException ignored) {
      // best effort during shutdown
    }
    closeEvents();
    sim.stopSimulation(1);
  }

  // ------------------------------------------------------------------ helpers
  private void send(String s) {
    if (!sock.send(s.getBytes(StandardCharsets.UTF_8))) {
      throw new IllegalStateException("zmq send failed");
    }
  }

  private long slipOverflow() {
    long n = 0;
    for (var b : brs) n += b.slip.overflow;
    return n;
  }

  private void line(String s) {
    if (events == null) return;
    try {
      events.write(s);
      events.write('\n');
    } catch (IOException e) {
      logger.error("failed to write events_log", e);
    }
  }

  private void closeEvents() {
    if (events == null) return;
    try {
      events.close();
    } catch (IOException ignored) {
      // ignore
    }
    events = null;
  }

  /** Short summary of IPv6 + (if present) UDP + Contiki telemetry (magic node len seq ...). */
  static String describe(byte[] f) {
    var sb = new StringBuilder("len=").append(f.length);
    try {
      byte[] src = new byte[16], dst = new byte[16];
      System.arraycopy(f, 8, src, 0, 16);
      System.arraycopy(f, 24, dst, 0, 16);
      sb.append(" src=").append(InetAddress.getByAddress(src).getHostAddress())
        .append(" dst=").append(InetAddress.getByAddress(dst).getHostAddress());
      if ((f[6] & 0xFF) == 17 && f.length >= 48 + 12 && f[48] == 'H' && f[49] == 'L' && f[50] == 'W' && f[51] == '1') {
        int node = ((f[52] & 0xFF) << 8) | (f[53] & 0xFF);
        long seq = ((long) (f[56] & 0xFF) << 24) | ((f[57] & 0xFF) << 16) | ((f[58] & 0xFF) << 8) | (f[59] & 0xFF);
        sb.append(" node=").append(node).append(" seq=").append(seq);
      } else {
        sb.append(" nh=").append(f[6] & 0xFF);
      }
    } catch (IOException e) {
      sb.append(" bad_addr");
    }
    return sb.toString();
  }
}
