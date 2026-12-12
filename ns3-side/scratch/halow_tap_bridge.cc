/*
 * cooja-halow-bridge — Phase 1B MVP
 *
 * 1x 802.11ah AP + 1x 802.11ah STA, single RAW group, RealtimeSimulatorImpl.
 * The STA's WifiNetDevice connects via TapBridge (UseLocal) to a pre-created
 * `tap-ns3` interface on the host: IPv6 packets entering the tap from the host travel from the STA over 802.11ah
 * to the AP. The AP hosts an IPv6 UDP echo responder.
 *
 *   Host (tap-ns3, fd01::2 + fe80::ff:fe00:1, MAC=staMac) ==TapBridge== STA ~~802.11ah RAW~~ AP (fd01::1, UDP echo)
 *
 * UseLocal mode replaces the ns-3 device MAC with the tap's MAC; to avoid corrupting the AP's AID table,
 * the STA MAC is pinned upfront via `--staMac` and the host tap is created with the same MAC.
 * Since AID = lower 13 bits of the MAC, staMac must match the AID in the RAW group (default AID=1).
 *
 * Log lines (stdout, logs/ns3.log):
 *   NS3 t=<sim_s> wall_us=<epoch_us> EVENT key=value ...
 */
#include "ns3/core-module.h"
#include "ns3/network-module.h"
#include "ns3/internet-module.h"
#include "ns3/mobility-module.h"
#include "ns3/wifi-module.h"
#include "ns3/tap-bridge-module.h"
#include "ns3/rps.h"
#include "ns3/ndisc-cache.h"
#include "ns3/ipv6-l3-protocol.h"
#include "ns3/ipv6-interface.h"

#include <sys/time.h>
#include <iostream>
#include <iomanip>

using namespace ns3;

NS_LOG_COMPONENT_DEFINE ("HalowTapBridge");

static uint64_t
WallUs ()
{
  struct timeval tv;
  gettimeofday (&tv, 0);
  return (uint64_t) tv.tv_sec * 1000000ULL + tv.tv_usec;
}

static std::ostream &
Ev (const char *event)
{
  return std::cout << "NS3 t=" << std::fixed << std::setprecision (6)
                   << Simulator::Now ().GetSeconds () << " wall_us=" << WallUs ()
                   << " " << event;
}

/* ---- IPv6 UDP echo (UdpEchoServer accesses the Ipv4 interface on an IPv6-only node and crashes) ---- */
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
      /* Telemetry format (contiki-side/apps/tsch-udp-sender, big-endian): magic(4) node(2) len(2) seq(4) tx_us(8) asn(4) */
      uint32_t magic = (buf[0] << 24) | (buf[1] << 16) | (buf[2] << 8) | buf[3];
      uint16_t node = (buf[4] << 8) | buf[5];
      uint32_t seq = (buf[8] << 24) | (buf[9] << 16) | (buf[10] << 8) | buf[11];
      Inet6SocketAddress src = Inet6SocketAddress::ConvertFrom (from);
      Ev ("ECHO_RX") << " src=" << src.GetIpv6 () << " sport=" << src.GetPort () << " len=" << len
                     << " magic=0x" << std::hex << magic << std::dec << " node=" << node
                     << " seq=" << seq << std::endl;
      sock->SendTo (p, 0, from);
      Ev ("ECHO_TX") << " dst=" << src.GetIpv6 () << " node=" << node << " seq=" << seq << std::endl;
    }
}

static void
OnAssoc (std::string ctx, Mac48Address bssid)
{
  Ev ("STA_ASSOC") << " bssid=" << bssid << std::endl;
}

static void
OnDeAssoc (std::string ctx, Mac48Address bssid)
{
  Ev ("STA_DEASSOC") << " bssid=" << bssid << std::endl;
}

static void
OnPhyTxBegin (std::string role, Ptr<const Packet> p)
{
  /* data-sized frames only (> 80 bytes to reduce beacon/ack noise) */
  if (p->GetSize () > 80)
    Ev ("PHY_TX") << " role=" << role << " size=" << p->GetSize () << std::endl;
}

static void
OnPhyRxEnd (std::string role, Ptr<const Packet> p)
{
  if (p->GetSize () > 80)
    Ev ("PHY_RX") << " role=" << role << " size=" << p->GetSize () << std::endl;
}

int
main (int argc, char *argv[])
{
  std::string tapName = "tap-ns3";
  std::string staMac = "02:00:00:00:00:01";
  std::string apAddr = "fd01::1";
  std::string hostAddr = "auto";  // auto: host tap link-local (fe80::..) derived from staMac
  std::string tracePrefix = "logs/ns3";
  uint32_t channelWidth = 1;   // MHz: 1 or 2
  uint16_t echoPort = 9000;
  double simTime = 90.0;
  double distance = 10.0;
  uint32_t beaconUs = 102400;
  bool useTap = true;
  bool realtime = true;
  bool staticNeighbor = true;

  CommandLine cmd;
  cmd.AddValue ("tapName", "Pre-created TAP interface on the host", tapName);
  cmd.AddValue ("staMac", "STA MAC (must match the host tap)", staMac);
  cmd.AddValue ("apAddr", "AP IPv6 address (/64)", apAddr);
  cmd.AddValue ("hostAddr", "AP default route next-hop (auto = host tap link-local, staMac EUI-64)", hostAddr);
  cmd.AddValue ("tracePrefix", "pcap/ascii trace file prefix", tracePrefix);
  cmd.AddValue ("channelWidth", "S1G channel width in MHz (1|2)", channelWidth);
  cmd.AddValue ("echoPort", "AP UDP echo port", echoPort);
  cmd.AddValue ("simTime", "Simulation duration (s)", simTime);
  cmd.AddValue ("distance", "AP-STA distance (m)", distance);
  cmd.AddValue ("beaconUs", "Beacon interval (us)", beaconUs);
  cmd.AddValue ("useTap", "Attach the STA device to the host tap via TapBridge", useTap);
  cmd.AddValue ("realtime", "Use RealtimeSimulatorImpl (can be disabled for debugging)", realtime);
  cmd.AddValue ("staticNeighbor", "Permanent ND entry on the AP for next-hop (sleeping STA misses multicast NS)", staticNeighbor);
  cmd.Parse (argc, argv);

  NS_ABORT_MSG_IF (channelWidth != 1 && channelWidth != 2, "channelWidth must be 1 or 2");

  if (realtime)
    GlobalValue::Bind ("SimulatorImplementationType", StringValue ("ns3::RealtimeSimulatorImpl"));
  GlobalValue::Bind ("ChecksumEnabled", BooleanValue (true));

  NodeContainer staNode, apNode;
  staNode.Create (1);
  apNode.Create (1);

  /* ---- Channel / PHY (same model as scratch/test/s1g-test-tim-raw.cc) ---- */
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

  /* ---- RAW: single RPS, single RAW group, AID 1..1, single slot ≈ beacon interval ---- */
  RPSVector rpsList;
  RPS *rps = new RPS;
  RPS::RawAssignment raw;
  raw.SetRawControl (0);
  raw.SetSlotCrossBoundary (1);
  raw.SetSlotFormat (1);                       // must precede SetSlotDurationCount/SetSlotNum
  // slot duration = 500 + 120*count us; leave margin for beacon transmission (~2.2 ms) and AP's RAW start offset (5.6 ms),
  // otherwise the slot overlaps with the next beacon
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

  /* Prevent UseLocal MAC replacement from corrupting the AID table: set STA MAC equal to the host tap.
   * NOTE: in this fork, the AP derives AID from the lower 13 bits of the MAC (ap-wifi-mac.cc SendAssocResp):
   * 02:00:00:00:00:01 -> AID=1, so it must match the RAW group [1..1] above. */
  staDev.Get (0)->SetAddress (Mac48Address (staMac.c_str ()));

  MobilityHelper mob;
  Ptr<ListPositionAllocator> pos = CreateObject<ListPositionAllocator> ();
  pos->Add (Vector (0, 0, 0));        // AP
  pos->Add (Vector (distance, 0, 0)); // STA
  mob.SetPositionAllocator (pos);
  mob.SetMobilityModel ("ns3::ConstantPositionMobilityModel");
  mob.Install (apNode);
  mob.Install (staNode);

  /* ---- AP: IPv6-only stack + static address + default route -> host tap ---- */
  InternetStackHelper stack;
  stack.SetIpv4StackInstall (false);
  stack.Install (apNode);
  Ptr<Ipv6> ip6 = apNode.Get (0)->GetObject<Ipv6> ();
  uint32_t ifIdx = ip6->AddInterface (apDev.Get (0));
  ip6->AddAddress (ifIdx, Ipv6InterfaceAddress (Ipv6Address (apAddr.c_str ()), Ipv6Prefix (64)));
  /* In this fork, Ipv6Interface::DoSetup does NOT add the link-local address to the interface for Mac48Address
   * (it only writes to m_linkLocalAddress); otherwise ND cannot resolve the global next-hop and ns-3 crashes
   * with a "No link-local address found" assertion when a link-local-targeted NA arrives. */
  ip6->AddAddress (ifIdx, Ipv6InterfaceAddress (Ipv6Address::MakeAutoconfiguredLinkLocalAddress (
                            Mac48Address::ConvertFrom (apDev.Get (0)->GetAddress ())), Ipv6Prefix (64)));
  ip6->SetUp (ifIdx);
  Ipv6StaticRoutingHelper rh;
  /* Next-hop must be link-local: the host talks to the AP via link-local (NS/NUD), so the AP already learns this neighbor.
   * A global next-hop (fd01::2) requires multicast NS, which a STA sleeping with TIM may miss. */
  Ipv6Address nextHop = hostAddr == "auto"
      ? Ipv6Address::MakeAutoconfiguredLinkLocalAddress (Mac48Address (staMac.c_str ()))
      : Ipv6Address (hostAddr.c_str ());
  rh.GetStaticRouting (ip6)->SetDefaultRoute (nextHop, ifIdx);

  /* Static (PERMANENT) neighbor entry: next-hop -> STA/tap MAC. Multicast NS from the AP was frequently missed
   * by the STA sleeping with TIM, causing echo replies to stall in ND. */
  if (staticNeighbor)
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

  /* ---- STA: TapBridge UseLocal (STA SupportsSendFrom()=false, UseBridge cannot be used) ---- */
  if (useTap)
    {
      TapBridgeHelper tap;
      tap.SetAttribute ("Mode", StringValue ("UseLocal"));
      tap.SetAttribute ("DeviceName", StringValue (tapName));
      tap.Install (staNode.Get (0), staDev.Get (0));
    }

  /* ---- Traces ---- */
  phy.EnablePcap (tracePrefix + "-ap", apDev.Get (0), true);
  phy.EnablePcap (tracePrefix + "-sta", staDev.Get (0), true);
  AsciiTraceHelper ascii;
  phy.EnableAscii (ascii.CreateFileStream (tracePrefix + ".tr"), apDev);

  Config::Connect ("/NodeList/*/DeviceList/0/$ns3::WifiNetDevice/Mac/$ns3::RegularWifiMac/$ns3::StaWifiMac/Assoc",
                   MakeCallback (&OnAssoc));
  Config::Connect ("/NodeList/*/DeviceList/0/$ns3::WifiNetDevice/Mac/$ns3::RegularWifiMac/$ns3::StaWifiMac/DeAssoc",
                   MakeCallback (&OnDeAssoc));
  apDev.Get (0)->GetObject<WifiNetDevice> ()->GetPhy ()->TraceConnectWithoutContext (
      "PhyTxBegin", MakeBoundCallback (&OnPhyTxBegin, std::string ("ap")));
  apDev.Get (0)->GetObject<WifiNetDevice> ()->GetPhy ()->TraceConnectWithoutContext (
      "PhyRxEnd", MakeBoundCallback (&OnPhyRxEnd, std::string ("ap")));
  staDev.Get (0)->GetObject<WifiNetDevice> ()->GetPhy ()->TraceConnectWithoutContext (
      "PhyTxBegin", MakeBoundCallback (&OnPhyTxBegin, std::string ("sta")));

  Ev ("START") << " tap=" << tapName << " staMac=" << staMac << " apAddr=" << apAddr
               << " nextHop=" << nextHop << " bw=" << channelWidth << "MHz mode=" << mode
               << " beacon_us=" << beaconUs << " raw_slot_us=" << (500 + 120 * slotCount)
               << " echoPort=" << echoPort << " simTime=" << simTime << std::endl;

  Simulator::Stop (Seconds (simTime));
  Simulator::Run ();
  Ev ("STOP") << std::endl;
  Simulator::Destroy ();
  return 0;
}
