/*
 * Phase 2.2b — ns-3 802.11ah lockstep client (docs/lockstep_design.md §6).
 *
 * Same HaLow cell as halow_tap_bridge.cc in Phase 1B (1 AP + 1 STA, RAW, IPv6 UDP echo on AP), except:
 *   - NO RealtimeSimulatorImpl + TapBridge: default discrete-event simulator, independent of wall-clock time.
 *   - STA is a "ghost STA" (no IP stack): IPv6 packets from the broker are injected into the RAW link
 *     at time t_rx via WifiNetDevice::Send(pkt, apMac, 0x86DD); unicast IPv6 frames arriving at the STA
 *     are captured via a promiscuous protocol handler and returned to the broker in READY.
 *   - Time: for each ADVANCE{until}, Simulator::Stop(until-Now) + Simulator::Run() -> Now()==until.
 *     Half-open window [T, until): a packet captured at exact time until is sent in the NEXT READY.
 *
 *   ./build/scratch/halow_lockstep_bridge --broker=tcp://127.0.0.1:5555 --name=ns3 --prefix=fd01::/64
 */
#include "ns3/core-module.h"
#include "ns3/network-module.h"
#include "ns3/internet-module.h"
#include "ns3/mobility-module.h"
#include "ns3/wifi-module.h"
#include "ns3/rps.h"
#include "ns3/ndisc-cache.h"
#include "ns3/ipv6-l3-protocol.h"
#include "ns3/ipv6-interface.h"

#include <zmq.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <string>
#include <utility>
#include <vector>

using namespace ns3;

NS_LOG_COMPONENT_DEFINE ("HalowLockstepBridge");

/* ------------------------------------------------------------------ mini JSON (for broker v2 messages) */
struct Json
{
  enum Type { NUL, BOOL, NUM, STR, ARR, OBJ } type;
  int64_t num;
  std::string str;
  std::vector<Json> arr;
  std::vector<std::pair<std::string, Json> > obj;
  Json () : type (NUL), num (0) {}
  const Json *Get (const char *k) const
  {
    for (size_t i = 0; i < obj.size (); ++i)
      if (obj[i].first == k)
        return &obj[i].second;
    return 0;
  }
};

class JsonParser
{
public:
  explicit JsonParser (const std::string &s) : m_s (s), m_i (0) {}
  Json Parse ()
  {
    Json v = Value ();
    Ws ();
    NS_ABORT_MSG_IF (m_i != m_s.size (), "JSON: trailing data");
    return v;
  }

private:
  const std::string &m_s;
  size_t m_i;
  void Ws () { while (m_i < m_s.size () && std::strchr (" \t\r\n", m_s[m_i])) ++m_i; }
  char Peek () { Ws (); NS_ABORT_MSG_IF (m_i >= m_s.size (), "JSON: unexpected end"); return m_s[m_i]; }
  void Expect (char c) { NS_ABORT_MSG_IF (Peek () != c, "JSON: expected '" << c << "' @" << m_i); ++m_i; }
  bool Lit (const char *w)
  {
    size_t n = std::strlen (w);
    if (m_s.compare (m_i, n, w) != 0) return false;
    m_i += n;
    return true;
  }
  std::string Str ()
  {
    Expect ('"');
    std::string out;
    while (true)
      {
        NS_ABORT_MSG_IF (m_i >= m_s.size (), "JSON: unterminated string");
        char c = m_s[m_i++];
        if (c == '"') return out;
        if (c != '\\') { out += c; continue; }
        char e = m_s[m_i++];
        switch (e)
          {
          case 'n': out += '\n'; break;
          case 't': out += '\t'; break;
          case 'r': out += '\r'; break;
          case 'b': out += '\b'; break;
          case 'f': out += '\f'; break;
          case 'u':
            {
              unsigned cp = std::strtoul (m_s.substr (m_i, 4).c_str (), 0, 16);
              m_i += 4;
              if (cp < 0x80) out += (char) cp;
              else if (cp < 0x800) { out += (char) (0xC0 | (cp >> 6)); out += (char) (0x80 | (cp & 0x3F)); }
              else { out += (char) (0xE0 | (cp >> 12)); out += (char) (0x80 | ((cp >> 6) & 0x3F));
                     out += (char) (0x80 | (cp & 0x3F)); }  // surrogate pairs only appear in log text; not combined
              break;
            }
          default: out += e;  // \" \\ \/
          }
      }
  }
  Json Value ()
  {
    Json v;
    char c = Peek ();
    if (c == '{')
      {
        ++m_i;
        v.type = Json::OBJ;
        if (Peek () == '}') { ++m_i; return v; }
        while (true)
          {
            std::string k = Str ();
            Expect (':');
            v.obj.push_back (std::make_pair (k, Value ()));
            if (Peek () == ',') { ++m_i; continue; }
            Expect ('}');
            return v;
          }
      }
    if (c == '[')
      {
        ++m_i;
        v.type = Json::ARR;
        if (Peek () == ']') { ++m_i; return v; }
        while (true)
          {
            v.arr.push_back (Value ());
            if (Peek () == ',') { ++m_i; continue; }
            Expect (']');
            return v;
          }
      }
    if (c == '"') { v.type = Json::STR; v.str = Str (); return v; }
    if (Lit ("true")) { v.type = Json::BOOL; v.num = 1; return v; }
    if (Lit ("false")) { v.type = Json::BOOL; return v; }
    if (Lit ("null")) return v;
    const char *b = m_s.c_str () + m_i;
    char *e = 0;
    v.num = std::strtoll (b, &e, 10);
    NS_ABORT_MSG_IF (e == b || *e == '.' || *e == 'e' || *e == 'E', "JSON: expected integer @" << m_i);
    v.type = Json::NUM;
    m_i += e - b;
    return v;
  }
};

static const Json &
Req (const Json &o, const char *k, Json::Type t)
{
  const Json *v = o.Get (k);
  NS_ABORT_MSG_IF (!v || v->type != t, "protocol: field '" << k << "' missing/wrong type");
  return *v;
}

static std::string
JsonEscape (const std::string &s)
{
  std::string o;
  for (size_t i = 0; i < s.size (); ++i)
    {
      if (s[i] == '"' || s[i] == '\\') o += '\\';
      o += s[i];
    }
  return o;
}

static std::string
ToHex (const uint8_t *b, uint32_t n)
{
  static const char *d = "0123456789abcdef";
  std::string o (n * 2, '0');
  for (uint32_t i = 0; i < n; ++i) { o[2 * i] = d[b[i] >> 4]; o[2 * i + 1] = d[b[i] & 15]; }
  return o;
}

static std::vector<uint8_t>
FromHex (const std::string &h)
{
  NS_ABORT_MSG_IF (h.size () % 2, "data_hex has odd length");
  std::vector<uint8_t> o (h.size () / 2);
  for (size_t i = 0; i < o.size (); ++i)
    o[i] = (uint8_t) std::strtoul (h.substr (2 * i, 2).c_str (), 0, 16);
  return o;
}

/* ------------------------------------------------------------------ logging (virtual time only: deterministic) */
static std::ostream &
Ev (const char *event)
{
  return std::cout << "NS3 t=" << std::fixed << std::setprecision (6) << Simulator::Now ().GetSeconds ()
                   << " " << event;
}

/* ------------------------------------------------------------------ ghost STA */
struct OutPkt { int64_t t_us; std::string hex; };

static Ptr<WifiNetDevice> g_sta;
static Mac48Address g_apMac;
static std::vector<OutPkt> g_outbox;
static uint64_t g_injected = 0, g_captured = 0, g_ignored = 0, g_txDrop = 0;
static int64_t g_assocUs = -1;

static void
Inject (std::vector<uint8_t> bytes)
{
  Ptr<Packet> p = Create<Packet> (&bytes[0], bytes.size ());
  g_sta->Send (p, g_apMac, 0x86DD);
  ++g_injected;
  Ev ("INJECT") << " len=" << bytes.size () << std::endl;
}

static void
StaRx (Ptr<NetDevice> dev, Ptr<const Packet> p, uint16_t proto, const Address &from, const Address &to,
       NetDevice::PacketType type)
{
  /* unicast IPv6 addressed to STA only: AP's multicast ND/RA does not cross the bridge (design §6) */
  if (proto != 0x86DD || type != NetDevice::PACKET_HOST)
    {
      ++g_ignored;
      return;
    }
  uint32_t n = p->GetSize ();
  std::vector<uint8_t> buf (n);
  p->CopyData (&buf[0], n);
  OutPkt o;
  o.t_us = Simulator::Now ().GetMicroSeconds ();
  o.hex = ToHex (&buf[0], n);
  g_outbox.push_back (o);
  ++g_captured;
  Ev ("CAPTURE") << " len=" << n << std::endl;
}

static void
OnAssoc (std::string ctx, Mac48Address bssid)
{
  if (g_assocUs < 0)
    g_assocUs = Simulator::Now ().GetMicroSeconds ();
  Ev ("STA_ASSOC") << " bssid=" << bssid << std::endl;
}

static void
OnDeAssoc (std::string ctx, Mac48Address bssid)
{
  Ev ("STA_DEASSOC") << " bssid=" << bssid << std::endl;
}

static void
OnStaTxDrop (Ptr<const Packet> p)
{
  ++g_txDrop;
  Ev ("STA_TX_DROP") << " size=" << p->GetSize () << std::endl;
}

/* ------------------------------------------------------------------ AP IPv6 UDP echo (same as Phase 1B) */
static void
EchoRecv (Ptr<Socket> sock)
{
  Address from;
  Ptr<Packet> p;
  while ((p = sock->RecvFrom (from)))
    {
      uint32_t len = p->GetSize ();
      uint8_t buf[64] = {0};
      p->CopyData (buf, std::min<uint32_t> (len, sizeof (buf)));
      /* Telemetry (contiki-side/apps/tsch-udp-sender, big-endian): magic(4) node(2) len(2) seq(4) tx_us(8) asn(4) */
      uint16_t node = (buf[4] << 8) | buf[5];
      uint32_t seq = ((uint32_t) buf[8] << 24) | (buf[9] << 16) | (buf[10] << 8) | buf[11];
      Inet6SocketAddress src = Inet6SocketAddress::ConvertFrom (from);
      Ev ("ECHO_RX") << " src=" << src.GetIpv6 () << " len=" << len << " node=" << node << " seq=" << seq
                     << std::endl;
      sock->SendTo (p, 0, from);
      Ev ("ECHO_TX") << " dst=" << src.GetIpv6 () << " node=" << node << " seq=" << seq << std::endl;
    }
}

/* ------------------------------------------------------------------ ZMQ */
static void
ZSend (void *sock, const std::string &s)
{
  NS_ABORT_MSG_IF (zmq_send (sock, s.data (), s.size (), 0) < 0, "zmq_send: " << zmq_strerror (zmq_errno ()));
}

static bool
ZRecv (void *sock, std::string &out)
{
  zmq_msg_t m;
  zmq_msg_init (&m);
  int n = zmq_msg_recv (&m, sock, 0);
  if (n < 0)
    {
      zmq_msg_close (&m);
      return false;
    }
  out.assign ((const char *) zmq_msg_data (&m), n);
  zmq_msg_close (&m);
  return true;
}

int
main (int argc, char *argv[])
{
  std::string broker = "tcp://127.0.0.1:5555";
  std::string name = "ns3";
  std::string prefix = "fd01::/64";
  std::string staMac = "02:00:00:00:00:01";
  std::string apAddr = "fd01::1";
  std::string tracePrefix = "";
  uint32_t channelWidth = 1;
  uint16_t echoPort = 9000;
  double distance = 50.0;
  uint32_t beaconUs = 102400;
  int recvTimeoutMs = 30000;

  CommandLine cmd;
  cmd.AddValue ("broker", "Broker ZMQ endpoint (DEALER connects)", broker);
  cmd.AddValue ("name", "HELLO client name", name);
  cmd.AddValue ("prefix", "IPv6 prefix of this client (broker routing)", prefix);
  cmd.AddValue ("staMac", "Ghost STA MAC (AID = lower 13 bits; RAW group [1..1])", staMac);
  cmd.AddValue ("apAddr", "AP IPv6 address (/64)", apAddr);
  cmd.AddValue ("tracePrefix", "pcap prefix if non-empty", tracePrefix);
  cmd.AddValue ("channelWidth", "S1G channel width in MHz (1|2)", channelWidth);
  cmd.AddValue ("echoPort", "AP UDP echo port", echoPort);
  cmd.AddValue ("distance", "AP-STA distance (m)", distance);
  cmd.AddValue ("beaconUs", "Beacon interval (us)", beaconUs);
  cmd.AddValue ("recvTimeoutMs", "broker response timeout (ms)", recvTimeoutMs);
  cmd.Parse (argc, argv);

  /* DefaultSimulatorImpl (default) — RealtimeSimulatorImpl is intentionally NOT used */
  GlobalValue::Bind ("ChecksumEnabled", BooleanValue (true));

  NodeContainer staNode, apNode;
  staNode.Create (1);
  apNode.Create (1);

  /* ---- Channel / PHY: identical to Phase 1B ---- */
  YansWifiChannelHelper chan;
  chan.AddPropagationLoss ("ns3::LogDistancePropagationLossModel", "Exponent", DoubleValue (3.76),
                           "ReferenceLoss", DoubleValue (8.0), "ReferenceDistance", DoubleValue (1.0));
  chan.SetPropagationDelay ("ns3::ConstantSpeedPropagationDelayModel");

  YansWifiPhyHelper phy = YansWifiPhyHelper::Default ();
  phy.SetErrorRateModel ("ns3::YansErrorRateModel");
  phy.SetChannel (chan.Create ());
  phy.Set ("ShortGuardEnabled", BooleanValue (false));
  phy.Set ("ChannelWidth", UintegerValue (channelWidth));
  phy.Set ("EnergyDetectionThreshold", DoubleValue (-110.0));
  phy.Set ("CcaMode1Threshold", DoubleValue (-113.0));
  phy.Set ("TxGain", DoubleValue (0.0));
  phy.Set ("RxGain", DoubleValue (0.0));
  phy.Set ("TxPowerLevels", UintegerValue (1));
  phy.Set ("TxPowerStart", DoubleValue (0.0));
  phy.Set ("TxPowerEnd", DoubleValue (0.0));
  phy.Set ("RxNoiseFigure", DoubleValue (6.8));
  phy.Set ("LdpcEnabled", BooleanValue (true));

  WifiHelper wifi = WifiHelper::Default ();
  wifi.SetStandard (WIFI_PHY_STANDARD_80211ah);
  std::string mode = channelWidth == 1 ? "OfdmRate300KbpsBW1MHz" : "OfdmRate650KbpsBW2MHz";
  wifi.SetRemoteStationManager ("ns3::ConstantRateWifiManager", "DataMode", StringValue (mode),
                                "ControlMode", StringValue (mode));

  /* ---- RAW: single RPS, single group AID 1..1, single slot (Phase 1B config) ---- */
  RPSVector rpsList;
  RPS *rps = new RPS;
  RPS::RawAssignment raw;
  raw.SetRawControl (0);
  raw.SetSlotCrossBoundary (1);
  raw.SetSlotFormat (1);
  uint16_t slotCount = (beaconUs - 500 - 6000) / 120;
  if (slotCount > 2047) slotCount = 2047;
  raw.SetSlotDurationCount (slotCount);
  raw.SetSlotNum (1);
  uint16_t page = 0, aidStart = 1, aidEnd = 1;
  raw.SetRawGroup ((aidEnd << 13) | (aidStart << 2) | page);
  rps->SetRawAssignment (raw);
  rpsList.rpsset.push_back (rps);

  pageSlice ps;
  ps.SetPageindex (0);
  ps.SetPagePeriod (1);
  ps.SetPageSliceLen (1);
  ps.SetPageSliceCount (0);
  ps.SetBlockOffset (0);
  ps.SetTIMOffset (0);
  TIM tim;
  tim.SetPageIndex (0);
  tim.SetDTIMPeriod (1);

  S1gWifiMacHelper mac = S1gWifiMacHelper::Default ();
  Ssid ssid ("halow-bridge");
  mac.SetType ("ns3::StaWifiMac", "Ssid", SsidValue (ssid), "ActiveProbing", BooleanValue (false));
  NetDeviceContainer staDev = wifi.Install (phy, mac, staNode);

  mac.SetType ("ns3::ApWifiMac", "Ssid", SsidValue (ssid),
               "BeaconInterval", TimeValue (MicroSeconds (beaconUs)),
               "NRawStations", UintegerValue (1),
               "RPSsetup", RPSVectorValue (rpsList),
               "PageSliceSet", pageSliceValue (ps),
               "TIMSet", TIMValue (tim));
  phy.Set ("TxGain", DoubleValue (3.0));
  phy.Set ("RxGain", DoubleValue (3.0));
  phy.Set ("TxPowerStart", DoubleValue (30.0));
  phy.Set ("TxPowerEnd", DoubleValue (30.0));
  NetDeviceContainer apDev = wifi.Install (phy, mac, apNode);

  /* In this fork, AID = lower 13 bits of MAC (ap-wifi-mac.cc SendAssocResp): 02:00:00:00:00:01 -> AID=1 = RAW [1..1] */
  staDev.Get (0)->SetAddress (Mac48Address (staMac.c_str ()));

  MobilityHelper mob;
  Ptr<ListPositionAllocator> pos = CreateObject<ListPositionAllocator> ();
  pos->Add (Vector (0, 0, 0));        // AP
  pos->Add (Vector (distance, 0, 0)); // STA
  mob.SetPositionAllocator (pos);
  mob.SetMobilityModel ("ns3::ConstantPositionMobilityModel");
  mob.Install (apNode);
  mob.Install (staNode);

  /* ---- AP: IPv6-only, manual link-local, default route -> ghost STA link-local, PERMANENT ND ---- */
  InternetStackHelper stack;
  stack.SetIpv4StackInstall (false);
  stack.Install (apNode);
  Ptr<Ipv6> ip6 = apNode.Get (0)->GetObject<Ipv6> ();
  uint32_t ifIdx = ip6->AddInterface (apDev.Get (0));
  ip6->AddAddress (ifIdx, Ipv6InterfaceAddress (Ipv6Address (apAddr.c_str ()), Ipv6Prefix (64)));
  /* Fork does not add link-local to interface for Mac48Address (Phase 1B finding) */
  ip6->AddAddress (ifIdx, Ipv6InterfaceAddress (Ipv6Address::MakeAutoconfiguredLinkLocalAddress (
                            Mac48Address::ConvertFrom (apDev.Get (0)->GetAddress ())), Ipv6Prefix (64)));
  ip6->SetUp (ifIdx);
  Ipv6Address nextHop = Ipv6Address::MakeAutoconfiguredLinkLocalAddress (Mac48Address (staMac.c_str ()));
  Ipv6StaticRoutingHelper rh;
  rh.GetStaticRouting (ip6)->SetDefaultRoute (nextHop, ifIdx);
  /* Ghost STA has no IP stack and cannot answer NS -> PERMANENT entry is REQUIRED in lockstep */
  {
    Ptr<NdiscCache> nd = apNode.Get (0)->GetObject<Ipv6L3Protocol> ()->GetInterface (ifIdx)->GetNdiscCache ();
    NS_ABORT_MSG_IF (!nd, "AP NdiscCache missing");
    NdiscCache::Entry *e = nd->Lookup (nextHop);
    if (!e)
      e = nd->Add (nextHop);
    e->SetMacAddress (Mac48Address (staMac.c_str ()));
    e->MarkPermanent ();
  }

  Ptr<Socket> echo = Socket::CreateSocket (apNode.Get (0), UdpSocketFactory::GetTypeId ());
  echo->Bind (Inet6SocketAddress (Ipv6Address::GetAny (), echoPort));
  echo->SetRecvCallback (MakeCallback (&EchoRecv));

  /* ---- Ghost STA ---- */
  g_sta = staDev.Get (0)->GetObject<WifiNetDevice> ();
  g_apMac = Mac48Address::ConvertFrom (apDev.Get (0)->GetAddress ());
  staNode.Get (0)->RegisterProtocolHandler (MakeCallback (&StaRx), 0x86DD, g_sta, true);
  g_sta->GetMac ()->TraceConnectWithoutContext ("MacTxDrop", MakeCallback (&OnStaTxDrop));
  Config::Connect ("/NodeList/*/DeviceList/0/$ns3::WifiNetDevice/Mac/$ns3::RegularWifiMac/$ns3::StaWifiMac/Assoc",
                   MakeCallback (&OnAssoc));
  Config::Connect ("/NodeList/*/DeviceList/0/$ns3::WifiNetDevice/Mac/$ns3::RegularWifiMac/$ns3::StaWifiMac/DeAssoc",
                   MakeCallback (&OnDeAssoc));

  if (!tracePrefix.empty ())
    {
      phy.EnablePcap (tracePrefix + "-ap", apDev.Get (0), true);
      phy.EnablePcap (tracePrefix + "-sta", staDev.Get (0), true);
    }

  /* ---- Lockstep loop ---- */
  void *ctx = zmq_ctx_new ();
  void *sock = zmq_socket (ctx, ZMQ_DEALER);
  int linger = 0;
  zmq_setsockopt (sock, ZMQ_LINGER, &linger, sizeof (linger));
  zmq_setsockopt (sock, ZMQ_RCVTIMEO, &recvTimeoutMs, sizeof (recvTimeoutMs));
  NS_ABORT_MSG_IF (zmq_connect (sock, broker.c_str ()) != 0, "zmq_connect " << broker);

  Ev ("START") << " broker=" << broker << " name=" << name << " prefix=" << prefix << " staMac=" << staMac
               << " apMac=" << g_apMac << " apAddr=" << apAddr << " nextHop=" << nextHop << " bw="
               << channelWidth << "MHz mode=" << mode << " beacon_us=" << beaconUs
               << " raw_slot_us=" << (500 + 120 * slotCount) << std::endl;

  ZSend (sock, "{\"body\":{\"name\":\"" + JsonEscape (name) + "\",\"prefixes\":[\"" + JsonEscape (prefix)
                   + "\"],\"proto\":2},\"type\":\"HELLO\"}");

  uint64_t windows = 0, delivered = 0, sent = 0, nowMismatch = 0;
  std::string endReason = "timeout";
  int rc = 0;
  std::string raw_;
  while (true)
    {
      if (!ZRecv (sock, raw_))
        {
          std::cerr << "broker did not respond within " << recvTimeoutMs << " ms" << std::endl;
          rc = 2;
          break;
        }
      Json m = JsonParser (raw_).Parse ();
      const std::string &type = Req (m, "type", Json::STR).str;
      const Json &body = Req (m, "body", Json::OBJ);
      if (type == "BYE")
        {
          const Json *r = body.Get ("reason");
          endReason = r && r->type == Json::STR ? r->str : "";
          break;
        }
      NS_ABORT_MSG_IF (type != "ADVANCE", "unexpected message: " << type);

      int64_t until = Req (body, "until_us", Json::NUM).num;
      int64_t now = Simulator::Now ().GetMicroSeconds ();
      NS_ABORT_MSG_IF (until <= now, "ADVANCE until=" << until << " <= Now=" << now);

      const Json *pk = body.Get ("pkts");
      if (pk && pk->type == Json::ARR)
        for (size_t i = 0; i < pk->arr.size (); ++i)
          {
            int64_t trx = Req (pk->arr[i], "t_rx_us", Json::NUM).num;
            NS_ABORT_MSG_IF (trx < now || trx >= until,
                             "delivery t_rx=" << trx << " outside window [" << now << "," << until << ")");
            Simulator::Schedule (MicroSeconds (trx) - Simulator::Now (), &Inject,
                                 FromHex (Req (pk->arr[i], "data_hex", Json::STR).str));
            ++delivered;
          }

      Simulator::Stop (MicroSeconds (until) - Simulator::Now ());
      Simulator::Run ();
      if (Simulator::Now () != MicroSeconds (until))
        ++nowMismatch;

      /* send packets produced within [T, until); those at exact time until remain for the next window */
      std::string pkts;
      std::vector<OutPkt> keep;
      for (size_t i = 0; i < g_outbox.size (); ++i)
        {
          if (g_outbox[i].t_us >= until)
            {
              keep.push_back (g_outbox[i]);
              continue;
            }
          if (!pkts.empty ()) pkts += ",";
          pkts += "{\"data_hex\":\"" + g_outbox[i].hex + "\",\"t_tx_us\":" + std::to_string (g_outbox[i].t_us) + "}";
          ++sent;
        }
      g_outbox.swap (keep);
      ZSend (sock, "{\"body\":{\"name\":\"" + JsonEscape (name) + "\",\"pkts\":[" + pkts + "],\"t_us\":"
                       + std::to_string (until) + "},\"type\":\"READY\"}");
      ++windows;
    }

  Ev ("SUMMARY") << " windows=" << windows << " delivered=" << delivered << " injected=" << g_injected
                 << " captured=" << g_captured << " sent=" << sent << " ignored_rx=" << g_ignored
                 << " sta_tx_drop=" << g_txDrop << " assoc_us=" << g_assocUs << " now_mismatch=" << nowMismatch
                 << " bye=\"" << endReason << "\"" << std::endl;
  zmq_close (sock);
  zmq_ctx_term (ctx);
  Simulator::Destroy ();
  return rc != 0 ? rc : (nowMismatch ? 3 : 0);
}
