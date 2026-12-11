/*
 * cooja-halow-bridge — Faz 1B MVP
 *
 * 1 adet 802.11ah AP + 1 adet 802.11ah STA, tek RAW grubu, RealtimeSimulatorImpl.
 * STA'nın WifiNetDevice'ı TapBridge (UseLocal) ile host'taki önceden yaratılmış
 * `tap-ns3` arayüzüne bağlanır: host'tan tap'e giren IPv6 paketleri STA'dan 802.11ah
 * üzerinden AP'ye gider. AP'de IPv6 UDP echo yanıtlayıcı vardır.
 *
 *   Host (tap-ns3, fd01::2 + fe80::ff:fe00:1, MAC=staMac) ==TapBridge== STA ~~802.11ah RAW~~ AP (fd01::1, UDP echo)
 *
 * UseLocal modu ns-3 cihaz MAC'ini tap'in MAC'iyle değiştirir; AP'nin AID tablosu bozulmasın
 * diye STA MAC'i baştan `--staMac` ile sabitlenir ve host tap'i aynı MAC ile yaratılır.
 * AID = MAC'in son 13 biti olduğundan staMac, RAW grubundaki AID ile uyumlu olmalıdır (varsayılan AID=1).
 *
 * Log satırları (stdout, logs/ns3.log):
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

/* ---- IPv6 UDP echo (UdpEchoServer yalnızca-IPv6 düğümde Ipv4 arayüzüne erişip çöküyor) ---- */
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
      /* Telemetri biçimi (contiki-side/apps/tsch-udp-sender, big-endian): magic(4) node(2) len(2) seq(4) tx_us(8) asn(4) */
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
  /* yalnızca veri boyutundaki çerçeveler (beacon/ack gürültüsünü azaltmak için > 80 bayt) */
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
  std::string hostAddr = "auto";  // auto: staMac'ten türetilen host tap link-local (fe80::..)
  std::string tracePrefix = "logs/ns3";
  uint32_t channelWidth = 1;   // MHz: 1 veya 2
  uint16_t echoPort = 9000;
  double simTime = 90.0;
  double distance = 10.0;
  uint32_t beaconUs = 102400;
  bool useTap = true;
  bool realtime = true;
  bool staticNeighbor = true;

  CommandLine cmd;
  cmd.AddValue ("tapName", "Host'ta önceden yaratılmış TAP arayüzü", tapName);
  cmd.AddValue ("staMac", "STA MAC (host tap ile aynı olmalı)", staMac);
  cmd.AddValue ("apAddr", "AP IPv6 adresi (/64)", apAddr);
  cmd.AddValue ("hostAddr", "AP default route next-hop (auto = host tap link-local, staMac EUI-64)", hostAddr);
  cmd.AddValue ("tracePrefix", "pcap/ascii iz dosyası öneki", tracePrefix);
  cmd.AddValue ("channelWidth", "S1G kanal genişliği MHz (1|2)", channelWidth);
  cmd.AddValue ("echoPort", "AP UDP echo portu", echoPort);
  cmd.AddValue ("simTime", "Simülasyon süresi (s)", simTime);
  cmd.AddValue ("distance", "AP-STA mesafesi (m)", distance);
  cmd.AddValue ("beaconUs", "Beacon aralığı (us)", beaconUs);
  cmd.AddValue ("useTap", "STA cihazını TapBridge ile host tap'e bağla", useTap);
  cmd.AddValue ("realtime", "RealtimeSimulatorImpl kullan (hata ayıklama için kapatılabilir)", realtime);
  cmd.AddValue ("staticNeighbor", "AP'de next-hop için kalıcı ND kaydı (uyuyan STA multicast NS kaçırır)", staticNeighbor);
  cmd.Parse (argc, argv);

  NS_ABORT_MSG_IF (channelWidth != 1 && channelWidth != 2, "channelWidth 1 veya 2 olmalı");

  if (realtime)
    GlobalValue::Bind ("SimulatorImplementationType", StringValue ("ns3::RealtimeSimulatorImpl"));
  GlobalValue::Bind ("ChecksumEnabled", BooleanValue (true));

  NodeContainer staNode, apNode;
  staNode.Create (1);
  apNode.Create (1);

  /* ---- Kanal / PHY (scratch/test/s1g-test-tim-raw.cc ile aynı model) ---- */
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

  /* ---- RAW: tek RPS, tek RAW grubu, AID 1..1, tek slot ≈ beacon aralığı ---- */
  RPSVector rpsList;
  RPS *rps = new RPS;
  RPS::RawAssignment raw;
  raw.SetRawControl (0);
  raw.SetSlotCrossBoundary (1);
  raw.SetSlotFormat (1);                       // SetSlotDurationCount/SetSlotNum'dan önce
  // slot süresi = 500 + 120*count us; beacon iletimi (~2.2 ms) ve AP'nin RAW başlangıç ofseti (5.6 ms)
  // için pay bırak, aksi halde slot bir sonraki beacon ile çakışır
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

  /* UseLocal MAC değişimi AID tablosunu bozmasın: STA MAC'i host tap ile aynı yap.
   * DİKKAT: bu çatalda AP, AID'yi MAC'in son 13 bitinden türetir (ap-wifi-mac.cc SendAssocResp):
   * 02:00:00:00:00:01 -> AID=1, yani yukarıdaki RAW grubu [1..1] ile eşleşmeli. */
  staDev.Get (0)->SetAddress (Mac48Address (staMac.c_str ()));

  MobilityHelper mob;
  Ptr<ListPositionAllocator> pos = CreateObject<ListPositionAllocator> ();
  pos->Add (Vector (0, 0, 0));        // AP
  pos->Add (Vector (distance, 0, 0)); // STA
  mob.SetPositionAllocator (pos);
  mob.SetMobilityModel ("ns3::ConstantPositionMobilityModel");
  mob.Install (apNode);
  mob.Install (staNode);

  /* ---- AP: yalnızca IPv6 yığın + statik adres + default route -> host tap ---- */
  InternetStackHelper stack;
  stack.SetIpv4StackInstall (false);
  stack.Install (apNode);
  Ptr<Ipv6> ip6 = apNode.Get (0)->GetObject<Ipv6> ();
  uint32_t ifIdx = ip6->AddInterface (apDev.Get (0));
  ip6->AddAddress (ifIdx, Ipv6InterfaceAddress (Ipv6Address (apAddr.c_str ()), Ipv6Prefix (64)));
  /* Bu çatalda Ipv6Interface::DoSetup Mac48Address için link-local'i arayüze EKLEMİYOR
   * (yalnızca m_linkLocalAddress'e yazıyor); yoksa ND, global next-hop'u çözemez ve link-local
   * hedefli NA geldiğinde "No link-local address found" assert'i ile ns-3 çöker. */
  ip6->AddAddress (ifIdx, Ipv6InterfaceAddress (Ipv6Address::MakeAutoconfiguredLinkLocalAddress (
                            Mac48Address::ConvertFrom (apDev.Get (0)->GetAddress ())), Ipv6Prefix (64)));
  ip6->SetUp (ifIdx);
  Ipv6StaticRoutingHelper rh;
  /* Next-hop link-local olmalı: host AP ile link-local'den konuşur (NS/NUD), AP bu komşuyu zaten öğrenir.
   * Global next-hop (fd01::2) multicast NS gerektirir; TIM ile uyuyan STA bunu kaçırabilir. */
  Ipv6Address nextHop = hostAddr == "auto"
      ? Ipv6Address::MakeAutoconfiguredLinkLocalAddress (Mac48Address (staMac.c_str ()))
      : Ipv6Address (hostAddr.c_str ());
  rh.GetStaticRouting (ip6)->SetDefaultRoute (nextHop, ifIdx);

  /* Statik (PERMANENT) komşu kaydı: next-hop -> STA/tap MAC. AP'nin multicast NS'i TIM ile uyuyan
   * STA tarafından çoğunlukla kaçırılıyor ve echo yanıtları ND'de takılı kalıyordu. */
  if (staticNeighbor)
    {
      Ptr<NdiscCache> nd = apNode.Get (0)->GetObject<Ipv6L3Protocol> ()->GetInterface (ifIdx)->GetNdiscCache ();
      NS_ABORT_MSG_IF (!nd, "AP NdiscCache yok");
      NdiscCache::Entry *e = nd->Lookup (nextHop);
      if (!e)
        e = nd->Add (nextHop);
      e->SetMacAddress (Mac48Address (staMac.c_str ()));
      e->MarkPermanent ();
    }

  Ptr<Socket> echo = Socket::CreateSocket (apNode.Get (0), UdpSocketFactory::GetTypeId ());
  echo->Bind (Inet6SocketAddress (Ipv6Address::GetAny (), echoPort));
  echo->SetRecvCallback (MakeCallback (&EchoRecv));

  /* ---- STA: TapBridge UseLocal (STA SupportsSendFrom()=false, UseBridge kullanılamaz) ---- */
  if (useTap)
    {
      TapBridgeHelper tap;
      tap.SetAttribute ("Mode", StringValue ("UseLocal"));
      tap.SetAttribute ("DeviceName", StringValue (tapName));
      tap.Install (staNode.Get (0), staDev.Get (0));
    }

  /* ---- İzler ---- */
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
