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
 *
 * Phase 3A: 1..N ghost STAs (AID k = lower 13 bits of MAC 02:00:00:00:HH:LL, k = 1..N), contiguous RAW groups,
 * configurable beacon interval / DTIM period / RAW slot duration, and per-STA MAC/PHY statistics in JSON.
 * --subnets lists the Cooja-side IPv6 subnets and the STA serving each ("fd00::/64@1,fd00:0:0:1::/64@2"):
 * a packet from the broker is injected by the STA serving its source address, and the AP routes each subnet
 * to that STA's link-local address. With one STA every packet uses STA 1 (Phase 2 behaviour).
 *
 * Phase 3B: --ctrl=1 enables the cross-layer control channel (docs/cross_layer.md): HELLO announces
 * caps:["ctrl"], the first window sends a "halow_config" CTRL record to the broker, and every window that
 * contained HaLow transmissions sends a "halow_tx" CTRL record with the PHY TX intervals [start_us, dur_us, node]
 * (node 0 = AP, k = STA k) that started in it. Received ADVANCE.ctrl records are logged as CTRL_RX events.
 * Without --ctrl the client's messages and logs are identical to Phase 3A.
 *
 * Phase 3C: --beaconCtrl=1 (with --ctrl=1) also reports the AP's beacon timing for the broker's HaLow phase
 * aligner. The TBTT is the time of the AP MAC's S1gBeaconBroadcasted trace (strictly periodic); the beacon airtime
 * is the duration of the AP PHY transmission that starts within 2 ms of it. A "beacon_phase" CTRL record
 * {tbtt_us, airtime_us} is sent for the first beacon and whenever the beacon phase (TBTT modulo the beacon
 * interval) changes; airtime_us is omitted when no matching transmission was seen.
 *
 *   ./build/scratch/halow_lockstep_bridge --broker=tcp://127.0.0.1:5555 --name=ns3 --prefix=fd01::/64 \
 *       --numStas=2 --subnets=fd00::/64@1,fd00:0:0:1::/64@2 --statsJson=ns3_stats.json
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
#include "ns3/yans-wifi-phy.h"
#include "ns3/wifi-phy-state-helper.h"
#include "ns3/pointer.h"

#include <zmq.h>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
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

/* ------------------------------------------------------------------ ghost STAs */
struct OutPkt { int64_t t_us; std::string hex; };

enum { PHY_IDLE, PHY_CCA_BUSY, PHY_TX, PHY_RX, PHY_SWITCHING, PHY_SLEEP, PHY_STATES };
static const char *const kPhyStateName[PHY_STATES] = {"idle", "cca_busy", "tx", "rx", "switching", "sleep"};

struct StaState
{
  Ptr<WifiNetDevice> dev;
  Mac48Address mac;
  uint16_t aid;
  uint32_t rawGroup;
  std::string subnets;
  uint64_t injected, captured, ignored, txDrop, dataFailed, finalDataFailed, apDataFailed, apFinalDataFailed, sleeps;
  int64_t assocUs;
  int64_t phyUs[PHY_STATES];
  int64_t phyCoveredUs;  // end of the latest interval reported by the PHY state logger
  StaState () : aid (0), rawGroup (0), injected (0), captured (0), ignored (0), txDrop (0), dataFailed (0),
                finalDataFailed (0), apDataFailed (0), apFinalDataFailed (0), sleeps (0), assocUs (-1), phyCoveredUs (0)
  {
    for (int i = 0; i < PHY_STATES; ++i) phyUs[i] = 0;
  }
};

struct Subnet { uint8_t net[16]; uint32_t len; size_t sta; std::string text; };

static std::vector<StaState> g_stas;
static std::vector<Subnet> g_subnets;
static Mac48Address g_apMac;
static std::vector<OutPkt> g_outbox;
static uint64_t g_unrouted = 0;

/* Phase 3B cross-layer telemetry: HaLow PHY TX intervals reported to the broker's coexistence model */
struct TxInterval { int64_t start; int64_t dur; uint32_t node; };
static bool g_ctrl = false;
static std::vector<TxInterval> g_halowTx;

static void
RecordHalowTx (uint32_t node, Time start, Time duration)
{
  if (g_ctrl)
    g_halowTx.push_back ({start.GetMicroSeconds (), duration.GetMicroSeconds (), node});
}

/* Phase 3C beacon telemetry */
struct BeaconTx { int64_t start; int64_t dur; };
static bool g_beaconCtrl = false;
static std::vector<BeaconTx> g_beacons;   /* {tbtt, airtime or -1} not reported yet */
static const int64_t kBeaconMatchUs = 2000;

static void
OnApBeacon (S1gBeaconHeader beacon, RPS::RawAssignment raw)
{
  g_beacons.push_back ({Simulator::Now ().GetMicroSeconds (), -1});
}

static void
OnApPhyState (Time start, Time duration, WifiPhy::State state)
{
  if (state == WifiPhy::TX)
    {
      RecordHalowTx (0, start, duration);
      if (g_beaconCtrl && !g_beacons.empty () && g_beacons.back ().dur < 0
          && start.GetMicroSeconds () - g_beacons.back ().start < kBeaconMatchUs)
        g_beacons.back ().dur = duration.GetMicroSeconds ();
    }
}

/* Single STA: Phase 2 log format unchanged; several STAs: events carry " sta=<k>" */
static std::string
StaTag (size_t k)
{
  return g_stas.size () > 1 ? " sta=" + std::to_string (k + 1) : std::string ();
}

static Mac48Address
StaMacForAid (uint16_t aid)
{
  char b[18];
  std::snprintf (b, sizeof (b), "02:00:00:00:%02x:%02x", (aid >> 8) & 0xff, aid & 0xff);
  return Mac48Address (b);
}

static bool
PrefixMatch (const uint8_t *addr, const Subnet &n)
{
  for (uint32_t bit = 0; bit < n.len; ++bit)
    {
      uint8_t m = 0x80 >> (bit & 7);
      if ((addr[bit >> 3] & m) != (n.net[bit >> 3] & m))
        return false;
    }
  return true;
}

/* STA index for an IPv6 packet from the broker: the subnet containing its source address (longest match) */
static int
StaForPacket (const std::vector<uint8_t> &b)
{
  if (g_stas.size () == 1)
    return 0;
  if (b.size () < 40)
    return -1;
  int best = -1;
  uint32_t bestLen = 0;
  for (size_t i = 0; i < g_subnets.size (); ++i)
    if (PrefixMatch (&b[8], g_subnets[i]) && (best < 0 || g_subnets[i].len > bestLen))
      {
        best = (int) g_subnets[i].sta;
        bestLen = g_subnets[i].len;
      }
  return best;
}

static void
Inject (std::vector<uint8_t> bytes)
{
  int k = StaForPacket (bytes);
  if (k < 0)
    {
      ++g_unrouted;
      Ev ("INJECT_UNROUTED") << " len=" << bytes.size () << std::endl;
      return;
    }
  Ptr<Packet> p = Create<Packet> (&bytes[0], bytes.size ());
  g_stas[k].dev->Send (p, g_apMac, 0x86DD);
  ++g_stas[k].injected;
  Ev ("INJECT") << " len=" << bytes.size () << StaTag (k) << std::endl;
}

static size_t
StaIndexOf (Ptr<NetDevice> dev)
{
  for (size_t k = 0; k < g_stas.size (); ++k)
    if (PeekPointer (g_stas[k].dev) == PeekPointer (dev))
      return k;
  NS_FATAL_ERROR ("unknown STA device");
  return 0;
}

static void
StaRx (Ptr<NetDevice> dev, Ptr<const Packet> p, uint16_t proto, const Address &from, const Address &to,
       NetDevice::PacketType type)
{
  size_t k = StaIndexOf (dev);
  /* unicast IPv6 addressed to STA only: AP's multicast ND/RA does not cross the bridge (design §6) */
  if (proto != 0x86DD || type != NetDevice::PACKET_HOST)
    {
      ++g_stas[k].ignored;
      return;
    }
  uint32_t n = p->GetSize ();
  std::vector<uint8_t> buf (n);
  p->CopyData (&buf[0], n);
  OutPkt o;
  o.t_us = Simulator::Now ().GetMicroSeconds ();
  o.hex = ToHex (&buf[0], n);
  g_outbox.push_back (o);
  ++g_stas[k].captured;
  Ev ("CAPTURE") << " len=" << n << StaTag (k) << std::endl;
}

static void
OnAssoc (size_t k, Mac48Address bssid)
{
  if (g_stas[k].assocUs < 0)
    g_stas[k].assocUs = Simulator::Now ().GetMicroSeconds ();
  Ev ("STA_ASSOC") << " bssid=" << bssid << StaTag (k) << std::endl;
}

static void
OnDeAssoc (size_t k, Mac48Address bssid)
{
  Ev ("STA_DEASSOC") << " bssid=" << bssid << StaTag (k) << std::endl;
}

static void
OnStaTxDrop (size_t k, Ptr<const Packet> p)
{
  ++g_stas[k].txDrop;
  Ev ("STA_TX_DROP") << " size=" << p->GetSize () << StaTag (k) << std::endl;
}

/* MAC retransmissions: each failed data attempt (no ACK) is one retry; final failure = packet dropped */
static void OnStaDataFailed (size_t k, Mac48Address) { ++g_stas[k].dataFailed; }
static void OnStaFinalDataFailed (size_t k, Mac48Address) { ++g_stas[k].finalDataFailed; }

static void
OnApDataFailed (bool final, Mac48Address dst)
{
  for (size_t k = 0; k < g_stas.size (); ++k)
    if (g_stas[k].mac == dst)
      {
        if (final) ++g_stas[k].apFinalDataFailed;
        else ++g_stas[k].apDataFailed;
      }
}

static void
OnPhyState (size_t k, Time start, Time duration, WifiPhy::State state)
{
  int i = (int) state;
  if (i < 0 || i >= PHY_STATES)
    return;
  g_stas[k].phyUs[i] += duration.GetMicroSeconds ();
  if (state == WifiPhy::TX)
    RecordHalowTx ((uint32_t) k + 1, start, duration);
  if (i == PHY_SLEEP)
    ++g_stas[k].sleeps;
  int64_t end = (start + duration).GetMicroSeconds ();
  if (end > g_stas[k].phyCoveredUs)
    g_stas[k].phyCoveredUs = end;
}

static Ptr<WifiPhyStateHelper>
PhyStateOf (Ptr<WifiNetDevice> dev)
{
  Ptr<YansWifiPhy> phy = DynamicCast<YansWifiPhy> (dev->GetPhy ());
  NS_ABORT_MSG_IF (!phy, "STA PHY is not a YansWifiPhy");
  PointerValue v;
  phy->GetAttribute ("State", v);
  return v.Get<WifiPhyStateHelper> ();
}

/* Account the interval since the last logged PHY state change to the current state (open at the end of the run) */
static void
ClosePhyAccounting (size_t k)
{
  Ptr<WifiPhyStateHelper> st = PhyStateOf (g_stas[k].dev);
  int64_t now = Simulator::Now ().GetMicroSeconds ();
  if (now <= g_stas[k].phyCoveredUs)
    return;
  int i = (int) st->GetState ();
  if (i >= 0 && i < PHY_STATES)
    g_stas[k].phyUs[i] += now - g_stas[k].phyCoveredUs;
  g_stas[k].phyCoveredUs = now;
}

static void
WriteStatsJson (const std::string &path, const std::string &config)
{
  std::ofstream f (path.c_str ());
  NS_ABORT_MSG_IF (!f, "cannot write " << path);
  int64_t now = Simulator::Now ().GetMicroSeconds ();
  f << "{\"t_us\":" << now << ",\"config\":" << config << ",\"unrouted_injections\":" << g_unrouted << ",\"stas\":[";
  for (size_t k = 0; k < g_stas.size (); ++k)
    {
      const StaState &s = g_stas[k];
      int64_t awake = 0;
      for (int i = 0; i < PHY_STATES; ++i)
        if (i != PHY_SLEEP) awake += s.phyUs[i];
      int64_t observed = awake + s.phyUs[PHY_SLEEP];
      std::ostringstream mac;
      mac << s.mac;
      f << (k ? "," : "") << "{\"sta\":" << k + 1 << ",\"mac\":\"" << mac.str () << "\",\"aid\":" << s.aid
        << ",\"raw_group\":" << s.rawGroup << ",\"subnets\":\"" << JsonEscape (s.subnets) << "\""
        << ",\"assoc_us\":" << s.assocUs << ",\"tx_pkts\":" << s.injected << ",\"rx_pkts\":" << s.captured
        << ",\"ignored_rx\":" << s.ignored << ",\"mac_tx_drop\":" << s.txDrop
        << ",\"uplink_retries\":" << s.dataFailed << ",\"uplink_final_failures\":" << s.finalDataFailed
        << ",\"downlink_retries\":" << s.apDataFailed << ",\"downlink_final_failures\":" << s.apFinalDataFailed
        << ",\"sleep_periods\":" << s.sleeps << ",\"phy_us\":{";
      for (int i = 0; i < PHY_STATES; ++i)
        f << (i ? "," : "") << "\"" << kPhyStateName[i] << "\":" << s.phyUs[i];
      f << "},\"sleep_us\":" << s.phyUs[PHY_SLEEP] << ",\"awake_us\":" << awake << ",\"observed_us\":" << observed
        << ",\"sleep_ratio\":" << std::setprecision (6) << std::fixed
        << (observed > 0 ? (double) s.phyUs[PHY_SLEEP] / observed : 0.0) << "}";
    }
  f << "]}" << std::endl;
}

/* "fd00::/64@1,fd00:0:0:1::/64@2" -> subnets served by STA indices (1-based in the argument) */
static void
ParseSubnets (const std::string &spec, uint32_t numStas)
{
  std::stringstream ss (spec);
  std::string item;
  while (std::getline (ss, item, ','))
    {
      if (item.empty ()) continue;
      size_t at = item.find ('@'), slash = item.find ('/');
      NS_ABORT_MSG_IF (at == std::string::npos || slash == std::string::npos || slash > at,
                       "--subnets item must be <prefix>/<len>@<sta>: " << item);
      Subnet n;
      n.text = item.substr (0, at);
      Ipv6Address a (item.substr (0, slash).c_str ());
      a.GetBytes (n.net);
      n.len = std::atoi (item.substr (slash + 1, at - slash - 1).c_str ());
      long sta = std::atol (item.substr (at + 1).c_str ());
      NS_ABORT_MSG_IF (n.len > 128 || sta < 1 || sta > (long) numStas, "--subnets: bad item " << item);
      n.sta = (size_t) (sta - 1);
      g_subnets.push_back (n);
    }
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
  std::string apAddr = "fd01::1";
  std::string tracePrefix = "";
  std::string subnets = "";
  std::string statsJson = "";
  uint32_t channelWidth = 1;
  uint16_t echoPort = 9000;
  double distance = 50.0;
  uint32_t beaconUs = 102400;
  uint32_t numStas = 1;
  uint32_t dtimPeriod = 1;
  uint32_t rawGroups = 1;
  uint32_t rawSlotUs = 0;
  int recvTimeoutMs = 30000;
  bool ctrl = false;
  bool beaconCtrl = false;

  CommandLine cmd;
  cmd.AddValue ("broker", "Broker ZMQ endpoint (DEALER connects)", broker);
  cmd.AddValue ("name", "HELLO client name", name);
  cmd.AddValue ("prefix", "IPv6 prefix of this client (broker routing)", prefix);
  cmd.AddValue ("apAddr", "AP IPv6 address (/64)", apAddr);
  cmd.AddValue ("tracePrefix", "pcap prefix if non-empty", tracePrefix);
  cmd.AddValue ("channelWidth", "S1G channel width in MHz (1|2)", channelWidth);
  cmd.AddValue ("echoPort", "AP UDP echo port", echoPort);
  cmd.AddValue ("distance", "AP-STA distance (m); STAs are placed on a circle around the AP", distance);
  cmd.AddValue ("beaconUs", "Beacon interval (us)", beaconUs);
  cmd.AddValue ("numStas", "Number of ghost STAs (1..63); STA k has MAC 02:00:00:00:HH:LL with AID k", numStas);
  cmd.AddValue ("dtimPeriod", "DTIM period (beacons)", dtimPeriod);
  cmd.AddValue ("rawGroups", "Number of RAW groups; AIDs 1..numStas are split into contiguous groups", rawGroups);
  cmd.AddValue ("rawSlotUs", "RAW slot duration (us); 0 = fill the beacon interval", rawSlotUs);
  cmd.AddValue ("subnets", "Cooja-side subnets and serving STA: <prefix>/<len>@<sta>[,...]", subnets);
  cmd.AddValue ("statsJson", "Per-STA MAC/PHY statistics JSON written at the end if non-empty", statsJson);
  cmd.AddValue ("recvTimeoutMs", "broker response timeout (ms)", recvTimeoutMs);
  cmd.AddValue ("ctrl", "Enable the cross-layer CTRL channel (HaLow TX telemetry to the broker)", ctrl);
  cmd.AddValue ("beaconCtrl", "With --ctrl: report the AP beacon phase (beacon_phase CTRL records)", beaconCtrl);
  cmd.Parse (argc, argv);

  NS_ABORT_MSG_IF (numStas < 1 || numStas > 63, "--numStas must be 1..63 (one TIM block)");
  NS_ABORT_MSG_IF (rawGroups < 1 || rawGroups > numStas || rawGroups > 8, "--rawGroups must be 1..min(numStas, 8)");
  NS_ABORT_MSG_IF (dtimPeriod < 1 || dtimPeriod > 255, "--dtimPeriod must be 1..255");
  NS_ABORT_MSG_IF (channelWidth != 1 && channelWidth != 2, "--channelWidth must be 1 or 2");
  ParseSubnets (subnets, numStas);

  /* DefaultSimulatorImpl (default) — RealtimeSimulatorImpl is intentionally NOT used */
  GlobalValue::Bind ("ChecksumEnabled", BooleanValue (true));

  NodeContainer staNodes, apNode;
  staNodes.Create (numStas);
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

  /* ---- RAW: one RPS element, rawGroups contiguous AID groups, one slot per STA of a group (max 7 or 63).
   * Slot duration = 500 + 120 * count us. Format 1: count < 2048 and <= 7 slots; format 0: count < 256 and
   * <= 63 slots. Auto (rawSlotUs = 0) fills beaconUs - 6000 us, which reproduces the Phase 1B single-slot RAW. */
  std::vector<uint32_t> groupStart, groupEnd, groupSlots;
  uint32_t totalSlots = 0;
  for (uint32_t g = 0, aid = 1; g < rawGroups; ++g)
    {
      uint32_t size = numStas / rawGroups + (g < numStas % rawGroups ? 1 : 0);
      groupStart.push_back (aid);
      groupEnd.push_back (aid + size - 1);
      groupSlots.push_back (std::min<uint32_t> (size, 63));
      totalSlots += groupSlots.back ();
      aid += size;
    }
  bool needFormat0 = false;
  for (uint32_t g = 0; g < rawGroups; ++g)
    needFormat0 = needFormat0 || groupSlots[g] > 7;
  uint32_t slotCount;
  if (rawSlotUs == 0)
    {
      NS_ABORT_MSG_IF (beaconUs < 6000 + 620 * totalSlots, "beacon interval too short for " << totalSlots << " RAW slots");
      slotCount = ((beaconUs - 6000) / totalSlots - 500) / 120;
      slotCount = std::min<uint32_t> (slotCount, needFormat0 ? 255 : 2047);
    }
  else
    {
      NS_ABORT_MSG_IF (rawSlotUs < 620, "--rawSlotUs must be >= 620 (500 + 120 * count, count >= 1)");
      slotCount = (rawSlotUs - 500) / 120;
      NS_ABORT_MSG_IF (slotCount > (needFormat0 ? 255u : 2047u),
                       "--rawSlotUs too long for the RAW slot format (max " << (needFormat0 ? 255 : 2047) * 120 + 500
                       << " us" << (needFormat0 ? " with more than 7 slots per group" : "") << ")");
    }
  uint32_t slotUs = 500 + 120 * slotCount;
  NS_ABORT_MSG_IF ((uint64_t) slotUs * totalSlots + 6000 > beaconUs,
                   "RAW layout (" << totalSlots << " slots x " << slotUs << " us) does not fit in beacon interval "
                   << beaconUs << " us (6000 us reserved)");

  RPSVector rpsList;
  RPS *rps = new RPS;
  std::ostringstream rawDesc;
  for (uint32_t g = 0; g < rawGroups; ++g)
    {
      RPS::RawAssignment raw;
      raw.SetRawControl (0);
      raw.SetSlotCrossBoundary (1);
      raw.SetSlotFormat (needFormat0 ? 0 : 1);
      raw.SetSlotDurationCount (slotCount);
      raw.SetSlotNum (groupSlots[g]);
      uint32_t page = 0;
      raw.SetRawGroup ((groupEnd[g] << 13) | (groupStart[g] << 2) | page);
      rps->SetRawAssignment (raw);
      rawDesc << (g ? ";" : "") << groupStart[g] << "-" << groupEnd[g] << "x" << groupSlots[g];
    }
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
  tim.SetDTIMPeriod (dtimPeriod);

  S1gWifiMacHelper mac = S1gWifiMacHelper::Default ();
  Ssid ssid ("halow-bridge");
  mac.SetType ("ns3::StaWifiMac", "Ssid", SsidValue (ssid), "ActiveProbing", BooleanValue (false));
  NetDeviceContainer staDev = wifi.Install (phy, mac, staNodes);

  mac.SetType ("ns3::ApWifiMac", "Ssid", SsidValue (ssid),
               "BeaconInterval", TimeValue (MicroSeconds (beaconUs)),
               "NRawStations", UintegerValue (numStas),
               "RPSsetup", RPSVectorValue (rpsList),
               "PageSliceSet", pageSliceValue (ps),
               "TIMSet", TIMValue (tim));
  phy.Set ("TxGain", DoubleValue (3.0));
  phy.Set ("RxGain", DoubleValue (3.0));
  phy.Set ("TxPowerStart", DoubleValue (30.0));
  phy.Set ("TxPowerEnd", DoubleValue (30.0));
  NetDeviceContainer apDev = wifi.Install (phy, mac, apNode);

  /* In this fork, AID = lower 13 bits of MAC (ap-wifi-mac.cc SendAssocResp): STA k -> 02:00:00:00:HH:LL, AID k */
  g_stas.resize (numStas);
  for (uint32_t k = 0; k < numStas; ++k)
    {
      StaState &st = g_stas[k];
      st.aid = k + 1;
      st.mac = StaMacForAid (st.aid);
      staDev.Get (k)->SetAddress (st.mac);
      st.dev = staDev.Get (k)->GetObject<WifiNetDevice> ();
      for (uint32_t g = 0; g < rawGroups; ++g)
        if (groupStart[g] <= st.aid && st.aid <= groupEnd[g])
          st.rawGroup = g;
    }
  for (size_t i = 0; i < g_subnets.size (); ++i)
    {
      std::string &l = g_stas[g_subnets[i].sta].subnets;
      l += (l.empty () ? "" : ",") + g_subnets[i].text;
    }

  MobilityHelper mob;
  Ptr<ListPositionAllocator> pos = CreateObject<ListPositionAllocator> ();
  pos->Add (Vector (0, 0, 0));  // AP
  for (uint32_t k = 0; k < numStas; ++k)
    {
      double th = 2.0 * M_PI * k / numStas;  // STA 1 at (distance, 0) as in Phase 1B
      pos->Add (Vector (distance * std::cos (th), distance * std::sin (th), 0));
    }
  mob.SetPositionAllocator (pos);
  mob.SetMobilityModel ("ns3::ConstantPositionMobilityModel");
  mob.Install (apNode);
  mob.Install (staNodes);

  /* ---- AP: IPv6-only, manual link-local, routes -> ghost STA link-locals, PERMANENT ND ---- */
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
  /* Default route via the link-local address of the STA of the first subnet (STA 1 without --subnets), as in
   * Phase 2. Further subnets get network routes whose next hop is an on-link GLOBAL address of the serving STA
   * (EUI-64 in the AP prefix): for non-default routes this ns-3 version selects the source address from the
   * gateway, so a link-local gateway would make the AP answer from fe80::, which RPL does not forward. */
  size_t defSta = g_subnets.empty () ? 0 : g_subnets[0].sta;
  Ipv6Address nextHop = Ipv6Address::MakeAutoconfiguredLinkLocalAddress (g_stas[defSta].mac);
  Ipv6Address apNet = Ipv6Address (apAddr.c_str ()).CombinePrefix (Ipv6Prefix (64));
  Ipv6StaticRoutingHelper rh;
  rh.GetStaticRouting (ip6)->SetDefaultRoute (nextHop, ifIdx);
  for (size_t i = 0; i < g_subnets.size (); ++i)
    {
      if (g_subnets[i].sta == defSta) continue;
      Ipv6Address net (g_subnets[i].net);
      rh.GetStaticRouting (ip6)->AddNetworkRouteTo (
          net, Ipv6Prefix ((uint8_t) g_subnets[i].len),
          Ipv6Address::MakeAutoconfiguredAddress (g_stas[g_subnets[i].sta].mac, apNet), ifIdx);
    }
  /* Ghost STAs have no IP stack and cannot answer NS -> PERMANENT entries are REQUIRED in lockstep */
  {
    Ptr<NdiscCache> nd = apNode.Get (0)->GetObject<Ipv6L3Protocol> ()->GetInterface (ifIdx)->GetNdiscCache ();
    NS_ABORT_MSG_IF (!nd, "AP NdiscCache missing");
    for (uint32_t k = 0; k < numStas; ++k)
      {
        Ipv6Address hops[2] = {Ipv6Address::MakeAutoconfiguredLinkLocalAddress (g_stas[k].mac),
                               Ipv6Address::MakeAutoconfiguredAddress (g_stas[k].mac, apNet)};
        for (int h = 0; h < (numStas > 1 ? 2 : 1); ++h)
          {
            NdiscCache::Entry *e = nd->Lookup (hops[h]);
            if (!e)
              e = nd->Add (hops[h]);
            e->SetMacAddress (g_stas[k].mac);
            e->MarkPermanent ();
          }
      }
  }

  Ptr<Socket> echo = Socket::CreateSocket (apNode.Get (0), UdpSocketFactory::GetTypeId ());
  echo->Bind (Inet6SocketAddress (Ipv6Address::GetAny (), echoPort));
  echo->SetRecvCallback (MakeCallback (&EchoRecv));

  /* ---- Ghost STAs: capture, association, drops, retries, PHY states ---- */
  g_apMac = Mac48Address::ConvertFrom (apDev.Get (0)->GetAddress ());
  for (uint32_t k = 0; k < numStas; ++k)
    {
      Ptr<WifiNetDevice> d = g_stas[k].dev;
      staNodes.Get (k)->RegisterProtocolHandler (MakeCallback (&StaRx), 0x86DD, d, true);
      d->GetMac ()->TraceConnectWithoutContext ("MacTxDrop", MakeBoundCallback (&OnStaTxDrop, (size_t) k));
      d->GetMac ()->TraceConnectWithoutContext ("Assoc", MakeBoundCallback (&OnAssoc, (size_t) k));
      d->GetMac ()->TraceConnectWithoutContext ("DeAssoc", MakeBoundCallback (&OnDeAssoc, (size_t) k));
      d->GetRemoteStationManager ()->TraceConnectWithoutContext ("MacTxDataFailed",
                                                                  MakeBoundCallback (&OnStaDataFailed, (size_t) k));
      d->GetRemoteStationManager ()->TraceConnectWithoutContext ("MacTxFinalDataFailed",
                                                                  MakeBoundCallback (&OnStaFinalDataFailed, (size_t) k));
      PhyStateOf (d)->TraceConnectWithoutContext ("State", MakeBoundCallback (&OnPhyState, (size_t) k));
    }
  {
    Ptr<WifiRemoteStationManager> apm = apDev.Get (0)->GetObject<WifiNetDevice> ()->GetRemoteStationManager ();
    apm->TraceConnectWithoutContext ("MacTxDataFailed", MakeBoundCallback (&OnApDataFailed, false));
    apm->TraceConnectWithoutContext ("MacTxFinalDataFailed", MakeBoundCallback (&OnApDataFailed, true));
  }
  g_ctrl = ctrl;
  g_beaconCtrl = ctrl && beaconCtrl;
  if (ctrl)
    PhyStateOf (apDev.Get (0)->GetObject<WifiNetDevice> ())
        ->TraceConnectWithoutContext ("State", MakeCallback (&OnApPhyState));
  if (g_beaconCtrl)
    apDev.Get (0)->GetObject<WifiNetDevice> ()->GetMac ()
        ->TraceConnectWithoutContext ("S1gBeaconBroadcasted", MakeCallback (&OnApBeacon));

  if (!tracePrefix.empty ())
    {
      phy.EnablePcap (tracePrefix + "-ap", apDev.Get (0), true);
      if (numStas == 1)
        phy.EnablePcap (tracePrefix + "-sta", staDev.Get (0), true);
      else
        for (uint32_t k = 0; k < numStas; ++k)
          phy.EnablePcap (tracePrefix + "-sta" + std::to_string (k + 1), staDev.Get (k), true);
    }

  /* ---- Lockstep loop ---- */
  void *ctx = zmq_ctx_new ();
  void *sock = zmq_socket (ctx, ZMQ_DEALER);
  int linger = 0;
  zmq_setsockopt (sock, ZMQ_LINGER, &linger, sizeof (linger));
  zmq_setsockopt (sock, ZMQ_RCVTIMEO, &recvTimeoutMs, sizeof (recvTimeoutMs));
  NS_ABORT_MSG_IF (zmq_connect (sock, broker.c_str ()) != 0, "zmq_connect " << broker);

  std::ostringstream cfg;
  cfg << "{\"num_stas\":" << numStas << ",\"channel_mhz\":" << channelWidth << ",\"mode\":\"" << mode
      << "\",\"beacon_us\":" << beaconUs << ",\"dtim_period\":" << dtimPeriod << ",\"raw_groups\":" << rawGroups
      << ",\"raw_layout\":\"" << rawDesc.str () << "\",\"raw_slot_format\":" << (needFormat0 ? 0 : 1)
      << ",\"raw_slot_us\":" << slotUs << ",\"distance_m\":" << distance << "}";
  Ev ("START") << " broker=" << broker << " name=" << name << " prefix=" << prefix << " stas=" << numStas
               << " sta1Mac=" << g_stas[0].mac << " apMac=" << g_apMac << " apAddr=" << apAddr
               << " nextHop=" << nextHop << " subnets=" << (subnets.empty () ? "-" : subnets) << " bw="
               << channelWidth << "MHz mode=" << mode << " beacon_us=" << beaconUs << " dtim=" << dtimPeriod
               << " raw=" << rawDesc.str () << " raw_slot_us=" << slotUs << std::endl;

  ZSend (sock, "{\"body\":{\"name\":\"" + JsonEscape (name) + "\",\"prefixes\":[\"" + JsonEscape (prefix)
                   + "\"]," + (ctrl ? "\"caps\":[\"ctrl\"]," : "") + "\"proto\":2},\"type\":\"HELLO\"}");

  uint64_t windows = 0, delivered = 0, sent = 0, nowMismatch = 0, ctrlTx = 0, ctrlRx = 0, beaconsSeen = 0;
  int64_t lastBeaconPhase = -1;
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

      const Json *cl = body.Get ("ctrl");
      if (cl && cl->type == Json::ARR)
        for (size_t i = 0; i < cl->arr.size (); ++i)
          {
            const Json *kind = cl->arr[i].Get ("kind");
            const Json *src = cl->arr[i].Get ("src_client");
            Ev ("CTRL_RX") << " kind=" << (kind && kind->type == Json::STR ? kind->str : "?")
                           << " src=" << (src && src->type == Json::STR ? src->str : "?") << std::endl;
            ++ctrlRx;
          }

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
      if (ctrl)
        {
          /* CTRL records belong to window [now, until): t_us = window start; sent before READY */
          if (windows == 0)
            {
              std::ostringstream c;
              c << "{\"body\":{\"data\":{\"beacon_us\":" << beaconUs << ",\"channel_mhz\":" << channelWidth
                << ",\"dtim_period\":" << dtimPeriod << ",\"num_stas\":" << numStas << ",\"raw_groups\":"
                << rawGroups << ",\"raw_slot_us\":" << slotUs << "},\"dst\":\"broker\",\"kind\":\"halow_config\","
                << "\"name\":\"" << JsonEscape (name) << "\",\"t_us\":" << now << "},\"type\":\"CTRL\"}";
              ZSend (sock, c.str ());
              ++ctrlTx;
            }
          std::string iv;
          std::vector<TxInterval> later;
          for (size_t i = 0; i < g_halowTx.size (); ++i)
            {
              if (g_halowTx[i].start >= until)
                {
                  later.push_back (g_halowTx[i]);
                  continue;
                }
              if (!iv.empty ()) iv += ",";
              iv += "[" + std::to_string (g_halowTx[i].start) + "," + std::to_string (g_halowTx[i].dur) + ","
                    + std::to_string (g_halowTx[i].node) + "]";
            }
          g_halowTx.swap (later);
          /* beacon phase: a beacon is final once its airtime is known or the match window has passed */
          std::vector<BeaconTx> waiting;
          for (size_t i = 0; i < g_beacons.size (); ++i)
            {
              const BeaconTx &b = g_beacons[i];
              if (b.dur < 0 && b.start + kBeaconMatchUs > (int64_t) until)
                {
                  waiting.push_back (b);
                  continue;
                }
              int64_t ph = b.start % (int64_t) beaconUs;
              if (beaconsSeen++ == 0 || ph != lastBeaconPhase)
                {
                  std::string air = b.dur >= 0 ? "\"airtime_us\":" + std::to_string (b.dur) + "," : "";
                  ZSend (sock, "{\"body\":{\"data\":{" + air + "\"tbtt_us\":" + std::to_string (b.start)
                                   + "},\"dst\":\"broker\",\"kind\":\"beacon_phase\",\"name\":\"" + JsonEscape (name)
                                   + "\",\"t_us\":" + std::to_string (now) + "},\"type\":\"CTRL\"}");
                  ++ctrlTx;
                }
              lastBeaconPhase = ph;
            }
          g_beacons.swap (waiting);
          if (!iv.empty ())
            {
              ZSend (sock, "{\"body\":{\"data\":{\"intervals\":[" + iv + "]},\"dst\":\"broker\",\"kind\":"
                               "\"halow_tx\",\"name\":\"" + JsonEscape (name) + "\",\"t_us\":" + std::to_string (now)
                               + "},\"type\":\"CTRL\"}");
              ++ctrlTx;
            }
        }
      ZSend (sock, "{\"body\":{\"name\":\"" + JsonEscape (name) + "\",\"pkts\":[" + pkts + "],\"t_us\":"
                       + std::to_string (until) + "},\"type\":\"READY\"}");
      ++windows;
    }

  uint64_t injected = 0, captured = 0, ignored = 0, txDrop = 0;
  int64_t assocUs = -1;
  for (size_t k = 0; k < g_stas.size (); ++k)
    {
      injected += g_stas[k].injected;
      captured += g_stas[k].captured;
      ignored += g_stas[k].ignored;
      txDrop += g_stas[k].txDrop;
      if (g_stas[k].assocUs >= 0 && (assocUs < 0 || g_stas[k].assocUs > assocUs))
        assocUs = g_stas[k].assocUs;  // time by which every associated STA had associated
      ClosePhyAccounting (k);
    }
  Ev ("SUMMARY") << " windows=" << windows << " delivered=" << delivered << " injected=" << injected
                 << " captured=" << captured << " sent=" << sent << " ignored_rx=" << ignored
                 << " sta_tx_drop=" << txDrop << " assoc_us=" << assocUs << " now_mismatch=" << nowMismatch
                 << (g_stas.size () > 1 ? " stas=" + std::to_string (g_stas.size ()) + " unrouted="
                                          + std::to_string (g_unrouted) : std::string ())
                 << (ctrl ? " ctrl_tx=" + std::to_string (ctrlTx) + " ctrl_rx=" + std::to_string (ctrlRx)
                          : std::string ())
                 << " bye=\"" << endReason << "\"" << std::endl;
  if (!statsJson.empty ())
    WriteStatsJson (statsJson, cfg.str ());
  zmq_close (sock);
  zmq_ctx_term (ctx);
  Simulator::Destroy ();
  return rc != 0 ? rc : (nowMismatch ? 3 : 0);
}
