# Faz 2 Tasarımı: ZeroMQ Lockstep Sanal Saat Senkronizasyonu

Durum: **tasarım** (Faz 1B üzerine). Kritik iddialar kaynakta ayrıca doğrulandı (§9).

## 1. Neden

Faz 1B real-time eşlemede (bkz. `architecture.md` §7.3) Cooja 62 s'de **−2.0 s** geride kaldı (iki duraksama,
toplam 2.3 s) ve aynı anda ns-3 `RealtimeSimulatorImpl` **342 ms** gecikti. Ölçülen uçtan uca gecikme bu yüzden
host artefaktı içerebiliyor. Lockstep'te iki simülatör de **yalnızca sanal zamanda** ilerler; duvar saati,
CPU yükü ve WSL/JVM duraksamaları sonuçları etkilemez ve koşular tekrarlanabilir (deterministik) olur.

## 2. Mimari

```
              ┌──────────────────────── bridge/sync_broker.py (ZMQ ROUTER, tcp://127.0.0.1:5555) ──────────────────────┐
              │  T ← 0; döngü: ADVANCE{until=T+Δ, pkts=[önceki pencerede biriken, hedefe göre]} → iki istemci           │
              │                READY{t_us=until, pkts=[bu pencerede çıkan]} ← iki istemci;  T ← until                   │
              └───────────────▲──────────────────────────────────────────────────────────────▲─────────────────────────┘
                  ZMQ DEALER  │ (JeroMQ, saf Java)                                ZMQ DEALER  │ (libzmq / cppzmq)
┌─────────────────────────────┴───────────────────┐               ┌───────────────────────────┴──────────────────────────────┐
│ Cooja (--no-gui, speedlimit=null)               │               │ ns-3 halow_lockstep (DefaultSimulatorImpl)               │
│  LockstepPlugin (SIM_CONTROL_PLUGIN)            │               │  main(): while: recv ADVANCE → inject pkts →             │
│   · BarrierEvent(until) sim thread'i bloklar    │               │          Simulator::Stop(until−Now) ; Simulator::Run()   │
│   · BR seri çıkışı → SLIP deframe → PKT (IPv6)  │               │          → READY{t, pkts}                                │
│   · PKT → SLIP encode → BR ContikiRS232.writeByte│              │  Ghost STA: WifiNetDevice::Send(ipv6, apMac, 0x86DD)     │
│   · "?P" → "!P"+fd00::/64 (tunslip6'nın işi)    │               │             promisc rx (dst=STA MAC|grup) → PKT          │
│  TSCH+RPL BR + 3 tsch-udp-sender                │               │  AP: IPv6 echo (Faz 1B ile aynı)                         │
└─────────────────────────────────────────────────┘               └──────────────────────────────────────────────────────────┘
```

Faz 1B'deki **tunslip6, tun0, tap-ns3, TapBridge ve kernel yönlendirmesi kalkar**; IPv6 paketleri broker
üzerinden `PKT` olarak taşınır. Host IP yığını yolda olmadığı için ND/NDP proxy ve ağ ad alanı gerekmez
(`run_all.sh --lockstep` yine `unshare` ile çalıştırılabilir ama CAP_NET_ADMIN gerekmez).

## 3. Zaman Semantiği

- Birim: **µs**, ortak orijin: her iki simülasyonun t=0'ı (Cooja `getSimulationTime()`, ns-3 `Now().GetMicroSeconds()`).
- Pencere: **yarı açık [T, T+Δ)**. Gerekçe: her iki tarafta bariyer/Stop olayı `until` anına *önceden* planlanır;
  Cooja `EventQueue` (zaman, ekleme sırası) ve ns-3 `Scheduler` (ts, uid) aynı ts'de FIFO olduğundan, pencere
  sırasında `until` anına sonradan planlanan olaylar bir sonraki pencerede çalışır. İki tarafta da aynı kural → tutarlı.
- **Bağlantı gecikmesi L (lookahead):** Cooja BR seri hattı ↔ ns-3 STA arasındaki "kablo" sabit gecikme
  L ile modellenir (varsayılan **L = 1 ms**, `--link-delay-us`). Pakette çıkış zamanı `t_tx` taşınır; alıcı
  `t_rx = t_tx + L` anına planlar.
- **Kesinlik koşulu: Δ ≤ L.** t_tx ∈ [T, T+Δ) ⇒ t_rx = t_tx + L ≥ T + Δ, yani paket alıcıya ulaştığında
  (bir sonraki pencerenin başı) teslim anı henüz geçmemiştir → sıfır nedensellik hatası (muhafazakâr PDES).
  Δ > L seçilirse `t_rx < T+Δ` olabilir; o durumda alıcı `max(t_rx, T+Δ)` anına planlar ve broker
  `late_us` istatistiği tutar (hata ≤ Δ − L).
- Varsayılan **Δ = L = 1000 µs** → 60 s için 60 000 tur. **Ölçüm (Faz 2.1, `logs/broker-bench.log`):** broker + iki
  Python sahte istemci *aynı süreçte* (GIL paylaşımlı 3 thread, ipc) → **243 µs/tur, 60 s sanal = 14.6 s duvar**;
  bu üst sınırdır (gerçek istemciler ayrı süreç: Java/C++). Sonuçlar duvar saatinden bağımsızdır, yalnız koşu süresi
  etkilenir. Gerekirse Δ=L büyütülür veya olay-güdümlü atlama (§7) kullanılır.

## 4. Protokol v2 (`bridge/protocol.py` genişletmesi)

Tek çerçeveli UTF-8 JSON (hata ayıklanabilirlik); paket baytı `hex`. (Performans gerekirse v3: ZMQ multipart, ham bayt.)

| Mesaj | Yön | Gövde |
|---|---|---|
| `HELLO` | istemci→broker | `{name, proto:2, prefixes:["fd00::/64"]}` — istemcinin sahip olduğu IPv6 önekleri |
| `ADVANCE` | broker→istemci | `{until_us, pkts:[{t_tx_us, t_rx_us, src, dst, data_hex}]}` — bu istemciye yönelen paketler |
| `READY` | istemci→broker | `{name, t_us, pkts:[{t_tx_us, data_hex}], next_event_us?}` |
| `BYE` | iki yön | `{reason}` |

Kurallar:
1. Broker paketleri **IPv6 hedef adresinin** önekine göre (HELLO'daki `prefixes`, iç içe önekte en uzun eşleşme; aynı önek iki istemcide → hata) yönlendirir; IPv6 başlığını
   kendisi ayrıştırır (src/dst log için). Eşleşmeyen hedef → `drop_noroute` sayacı.
2. Paketler yalnızca pencere sınırında, `t_rx`'i içeren pencerenin `ADVANCE`'ında teslim edilir (anlık `PKT` iletimi kaldırıldı; L > Δ ise paket broker'da bekler) →
   teslim sırası deterministik: (t_rx_us, gönderen adı, gönderen içi sıra).
3. `READY.t_us ≠ until_us` → protokol hatası, koşu durur (sessiz kayma yok).
4. Broker her pencere için `logs/run-*/lockstep.csv`'ye `T, wall_ns, n_pkts_c2n, n_pkts_n2c, late_us` yazar
   (sanal/duvar oranı ve darboğaz analizi).

Geriye dönük: mevcut `tests/test_sync_broker.py` v1 davranışını test ediyor; v2'de `PKT` anlık iletim testi,
"ADVANCE içinde toplu teslim" testiyle değiştirilir.

## 5. Cooja İstemcisi: `contiki-side/cooja-lockstep/` (Java eklentisi)

**Seçim:** ScriptRunner JS yerine **derlenmiş Java eklentisi** (test edilebilir, JS motoru/parse dönüşümleri ve
varsayılan 20 dk TIMEOUT'tan bağımsız). Headless'ta en az bir `SIM_CONTROL_PLUGIN` zorunlu olduğundan eklenti bu tipte.

- `LockstepPlugin implements Plugin` — `@PluginType(SIM_CONTROL_PLUGIN)`, kurucu `(Simulation, Cooja)`; ayarlar
  `.csc` `<plugin_config>`: `broker`, `br_mote_id`, `prefix`, `link_delay_us`.
- **Başlangıç:** `startPlugin()` içinde `sim.invokeSimulationThread(() -> sim.scheduleEvent(barrier, 0))`;
  ZMQ `HELLO` gönder, ilk `ADVANCE`'i bekle. `--no-gui`, `setSpeedLimit(null)` yapar; lockstep'te zaten istenen budur
  (Faz 1B'deki `sim.setSpeedLimit(1.0)` satırı lockstep `.csc`'sinde **olmayacak**).
- **BarrierEvent extends TimeEvent** — `execute(t)` (sim thread):
  1. bu pencerede biriken giden paketlerle `READY{t_us=t}` gönder;
  2. **blokla**: `ADVANCE` bekle (`recv` zaman aşımı 30 s → hata/`stopSimulation`);
  3. gelen her paket için `t_rx` anına `InjectEvent` planla (Δ ≤ L ise hep ≥ t);
  4. `sim.scheduleEvent(this, until)`; `BYE` gelirse `sim.stopSimulation()` (headless'ta QUIT = temiz bitiş).
  Sim thread'i bloklamak güvenli: Cooja tek sim thread kullanır, `delayEvent` ve `LogScriptEngine.stepScript`
  aynı yöntemi kullanıyor (`Simulation.java:150-183`, `LogScriptEngine.java:135-154`).
  **Dikkat:** blokluyken `invokeSimulationThread` kuyruğu işlenmez → tüm enjeksiyonlar bariyer/InjectEvent içinde.
- **BR → broker:** `ContikiRS232` (`mote.getInterfaces().getLog()` → `SerialPort`) üzerinde
  `getSerialDataTriggers().addTrigger(...)` her baytta sim thread'de çağrılır. SLIP deframe (END=0xC0,
  ESC=0xDB, ESC_END=0xDC, ESC_ESC=0xDD). Çerçeve sınıflandırma (tunslip6 ile aynı):
  - ilk bayt `0x6_` → IPv6 → `pending.add({t_tx_us: now, data})`;
  - `?P` → prefix isteği: hemen `!P` + 8 bayt prefix (`fd00::`) SLIP olarak geri yaz (tunslip6'nın görevi;
    `tunslip6.c:239-262`, `slip-bridge.c:74-87`). **Bu yanıt gelmeden BR TSCH'yi başlatmaz.**
  - aksi → BR log metni → Cooja log'una.
- **broker → BR:** `InjectEvent.execute`: SLIP encode + `serialPort.writeByte(b)` döngüsü.
  `writeString` **kullanılmaz** (UTF-8 dönüşümü 0x80+ baytlarını bozar); `ContikiRS232` 16 KiB üstünü sessizce
  düşürür (MTU 1280 için sorun değil).
- **Derleme:** `cooja.jar`'a karşı `javac` + JeroMQ (`org.zeromq:jeromq`, saf Java, JNI yok). JAR'lar
  `contiki-side/cooja-lockstep/build/` altında; Cooja'ya `--config=<user.properties>` ile
  `DEFAULT_PROJECTDIRS` / `cooja.config` (`PLUGINS=+…LockstepPlugin`, `JARFILES=+ lockstep.jar jeromq.jar`)
  üzerinden yüklenir (`.csc` `<project>` etiketi tek başına eklenti yüklemez). Bağımlılık indirme ağ ad alanı
  **dışında** bir kez yapılır (`scripts/fetch_deps.sh`), koşu çevrimdışıdır. Gradle Java 25 toolchain'i ve
  `-Werror` kullanılıyor → eklenti ayrı küçük bir Gradle/`javac` projesi, Cooja build'ine dokunulmaz.

## 6. ns-3 İstemcisi: `ns3-side/scratch/halow_lockstep_bridge.cc`

**Seçim:** `DefaultSimulatorImpl` + `main()` içinde **Stop/Run döngüsü** (çekirdek değişikliği yok, tek thread,
I/O olay callback'i dışında):

```
HELLO; loop { ADVANCE ← recv;  for p in pkts: Simulator::Schedule(t_rx − Now, InjectUplink, p);
              Simulator::Stop(MicroSeconds(until) − Now()); Simulator::Run();   // Now() == until
              READY{t_us=Now, pkts=drain(outbox)} }  BYE → Simulator::Destroy
```
- `Run()` her turda yeniden girilebilir (`m_stop` sıfırlanır, `default-simulator-impl.cc:198`); Stop olayı kuyruğu
  boş bırakmadığından boş pencerelerde de `Now()` `until`'e ilerler. Kalıcı bitiş için ayrı `shutdown` bayrağı.
- Alternatifler (değerlendirildi): (a) tek `Run()` + `BarrierEvent` callback içinde bloklayan recv — eşdeğer
  ama I/O olay içinde; (b) scratch içinde özel `LockstepSimulatorImpl` (18 saf sanal metod, ~300 satır kopya kod)
  — yalnızca olay-güdümlü atlama için `PeekNext()` gerekirse (§7); (c) `RealtimeSimulatorImpl` + özel
  Synchronizer — çekirdek yaması gerektirir, **reddedildi**.
- **Paket taşıma (TapBridge kalkar):**
  - *Uplink (Cooja→AP):* ghost STA'da `WifiNetDevice::Send(pkt, apMac, 0x86DD)` (`wifi-net-device.cc:276`);
    STA `SupportsSendFrom()=false` olduğundan `Send`. STA MAC = `02:00:00:00:00:01` (AID=1, RAW grubu) aynen korunur.
  - *Downlink (AP→Cooja):* STA `SetPromiscReceiveCallback` (`wifi-net-device.cc:386`); `packetType`
    `PACKET_HOST` veya grup (ND multicast) ve `protocol == 0x86DD` olan çerçeveler → `outbox.push({Now, bytes})`.
  - AP tarafı Faz 1B ile aynı: link-local elle, default route = STA MAC'ten türetilen link-local, PERMANENT ND kaydı.
    Faz 1B'de AP'nin ND sorularını host kernel'i (tap) yanıtlıyordu; lockstep'te ghost STA'nın arkasında IP yığını
    yok → AP'nin next-hop'u için PERMANENT kayıt artık **zorunlu**. Ters yönde ghost STA, Cooja'dan gelen IPv6
    paketini ND yapmadan doğrudan `apMac`'e gönderir. AP'nin multicast ND'si ghost tarafından broker'a iletilmez (filtre).
- **ZMQ bağlama:** ~~sistemde `libzmq3-dev` yok~~ → Faz 2.0'da kuruldu (4.3.5, `zmq.h` + `zmq.hpp`); seçenek 2 geçerli. Tarihî seçenekler:
  1. **Önerilen:** libzmq'yu kaynak koddan `third_party/libzmq` altına CMake ile derle (sudo yok), cppzmq tek başlık;
     `scripts/waf.sh` `CXXFLAGS_EXTRA += -I…/include`, `LINKFLAGS_EXTRA += -L…/lib -lzmq -Wl,-rpath,…`.
     (`wscript:721-743` scratch alt-`wscript`'lerini okumadığından bağlama `*_EXTRA` ile yapılır.)
  2. Kullanıcı `sudo apt install libzmq3-dev` çalıştırırsa doğrudan sistem kütüphanesi.
  3. Yedek: ns-3 tarafı ZMQ yerine düz TCP + satır-JSON; broker'a küçük bir TCP↔ZMQ adaptörü. (Yalnızca 1 ve 2 olmazsa.)

## 7. Performans: Olay-Güdümlü Atlama (Faz 2.3, opsiyonel)

`READY.next_event_us` = istemcinin kuyruğundaki bir sonraki olay zamanı (ns-3: özel `LockstepSimulatorImpl`
`PeekNext()`; Cooja: `EventQueue`'da peek yok → küçük yama `peekNextTime()` veya atlanır). Broker
`until = min(next_c, next_n, T+Δmax)` ve uçuşta paket yoksa Δ'yı büyütebilir. **Ancak** TSCH 10 ms slotları ve
Cooja mote'larının sürekli zamanlayıcıları yüzünden kazanç sınırlı; önce sabit Δ ile ölç, sonra karar ver.

## 8. Uygulama Planı (kilometre taşları)

| # | İş | Çıktı / kabul ölçütü |
|---|---|---|
| 2.0 ✅ | Bağımlılıklar: sistem `libzmq3-dev` 4.3.5 (+`zmq.hpp`); `waf.sh` `LINKFLAGS_EXTRA=-Wl,--no-as-needed -lzmq` (yalın `-lzmq` `--as-needed` ile düşüyor); `scratch/zmq_smoke.cc` ✓. `scripts/fetch_deps.sh`: JeroMQ 0.6.0 + jnacl 1.0.0 (SHA-1 doğrulamalı) → `third_party/jeromq/`; `JeromqSmoke.java` DEALER ↔ pyzmq ROUTER ✓ | libzmq kaynak derlemesi gereksiz kaldı |
| 2.1 ✅ | `bridge/protocol.py` v2 + `sync_broker.py` (soketsiz `LockstepCore` + ZMQ `run()`; toplu teslim, en uzun önek yönlendirme, t_rx'i içeren pencerede teslim, `late_us`, `--trace` JSONL / `--csv`) | `tests/test_sync_broker.py` 12 test ✓ (çift yönlü echo RTT = 2L+proc tam; aynı seed → iz bayt-bayt aynı) |
| 2.2a ✅ | `bridge/fake_client.py` (ayrık olaylı sahte simülatör: source / echo) | 2.1 testlerinde kullanılıyor |
| 2.2b ✅ | ns-3 `halow_lockstep_bridge.cc` (DefaultSimulatorImpl + Stop/Run, ZMQ C API DEALER, gömülü mini JSON; hayalet STA `Send` + promisc `RegisterProtocolHandler`) + `scripts/run_lockstep_fake.sh` | 10 s sanal / ~2.9 s duvar: 10 000 pencere, `now_mismatch=0`, `late=0`; uplink 84/84 (assoc @1.509 s öncesi 6 paket `MacTxDrop`), echo 67/84 (downlink kaybı Faz 1B ile aynı oranda, ~%80), RTT med 62 / p95 114 ms. İki koşu: teslim izi, istemci günlüğü, ns-3 olay günlüğü bayt-bayt aynı |
| 2.3 ✅ (tasarımda 2.2c) | Cooja `halowbridge.LockstepBridgePlugin` (`contiki-side/cooja-lockstep/`, JeroMQ, `scripts/build_cooja_lockstep.sh`) + `contiki-side/scenarios/mvp_lockstep.csc` | `?P/!P` el sıkışması tunslip6'sız ✓; sahte ns-3 echo ile 60 s: 17/17 SLIP→broker, 17/17 echo enjekte, `late=0`, Cooja enjeksiyon kayması 0 µs |
| 2.4a ✅ | `scripts/run_lockstep.sh [sim_s] [run_dir]` (`NS3=real|fake`, `SEED`, `DELTA_US`, `LINK_US`) + `analysis/analyze_lockstep.py [--compare]` | 60 s sanal ≈ 22–23 s duvar (≈2.7× gerçek zamandan hızlı), ağ ad alanı/sudo gerekmez |
| 2.4b ✅ | Kabul (seed=1 ×2, seed=2) | uplink PDR 17/17, echo 14/17 (kayıplar halow_downlink), RTT med 106 / p95 212 ms; **saat kayması 0.0 ms** (31 enjeksiyonda planlanan t_rx − gerçekleşen = 0 µs, 3 tarafta 60 000 pencere, bitiş 60 000 000 µs); **seed=1 iki koşu: teslim izi, Cooja olayları, ns-3 olayları, sanal csv bayt-bayt aynı**; seed=2 dördü de farklı |
| 2.5 | Δ taraması (1/5/10 ms), Faz 1B ile çoklu-seed karşılaştırma, pcap beacon yaması | açık |

## 9. Doğrulanan Kaynak Noktaları ve Riskler

Doğrulandı (dar okuma): SLIP prefix el sıkışması `tunslip6.c:239-262` (`?P` → `!P` + 8 bayt) ve
`slip-bridge.c:74-87` (`!P` → `set_prefix_64`). Tarama bulguları:
Cooja ana döngü `Simulation.java:200-281`, `EventQueue` peek yok; ns-3 `DefaultSimulatorImpl::Run` yeniden giriş.

| Risk | Azaltma |
|---|---|
| Bloklu bariyer sırasında Cooja kapanış kancası recv'i uyandırmaz | recv zaman aşımı + `closePlugin()`'de soket kapatma |
| BR seri hattına log metni ile SLIP çerçeveleri karışık gelir | tunslip6 ile aynı sınıflandırma; birim testi (kayıtlı bayt akışı) |
| ns-3 `Ptr<Packet>`'i başka thread'den oluşturmak tehlikeli | tüm I/O ve enjeksiyon ana thread'de (Stop/Run döngüsü bunu garanti eder) |
| Ghost STA ND'ye cevap veremez | AP'de PERMANENT ND kaydı (Faz 1B'den), Cooja yönünde apMac sabit |
| 60 000 tur/60 s ZMQ ek yükü | önce ölç; gerekirse Δ büyüt (L ile birlikte) veya §7 atlama |
| Cooja Java 25 toolchain / `-Werror` | eklenti ayrı derlenir, Cooja build'ine dokunulmaz |
| libzmq derleme sudo'suz | CMake ile `third_party/libzmq`; olmazsa TCP+JSON yedeği (§6) |

### Faz 2.2b bulguları

- **Checksum:** senaryo `ChecksumEnabled=true`; IPv6'da UDP checksum zorunlu olduğundan sahte istemci artık geçerli
  checksum üretir (scapy ile çapraz doğrulandı). Gerçek Cooja paketleri zaten geçerli checksum taşır.
- **Association öncesi trafik:** `StaWifiMac::Enqueue` association yoksa paketi `NotifyTxDrop` ile düşürür
  (`sta_tx_drop` sayacı). Gerçek Cooja'da RPL/TSCH oturma süresi (> 1.5 s) bunu doğal olarak örter.
- **Yarı açık pencere:** tam `until` anında yakalanan paket (Stop olayından önce planlanmış aynı-zaman olayı)
  bir sonraki READY'de `t_tx=until` ile gönderilir; broker `t_tx ∈ [T, until)` kuralı korunur.
- **pcap determinizmi:** olay/teslim izleri bayt-bayt aynı, fakat pcap'te yalnız **S1G beacon** çerçevelerinin
  (frame control `0x1c`) birkaç baytı koşudan koşuya değişiyor (işaretçi benzeri değerler) → fork'un beacon
  serileştirmesinde başlatılmamış alan. IPv6 veri çerçeveleri ve zaman damgaları aynı. Davranışı etkilemez;
  Faz 2.4 determinizm ölçütü pcap yerine olay/teslim izleri üzerinden yapılır (veya beacon yaması ayrı iş).

### Faz 2.3–2.4 bulguları

- **Eklenti yükleme:** Cooja `--config=<koşu>/cooja.user.properties` (`DEFAULT_PROJECTDIRS=contiki-side/cooja-lockstep`)
  → proje `cooja.config` (`PLUGINS`, `JARFILES` = `lib/lockstep.jar` + JeroMQ + jnacl). `cooja.jar` Java 25 (class 69)
  olduğundan eklenti Gradle'ın Cooja için indirdiği JDK 25 ile derlenir; Cooja build'ine dokunulmaz.
- **Taşıma:** JeroMQ `ipc://` libzmq ile birlikte çalışmadığından gerçek koşular `tcp://127.0.0.1:<PORT>` kullanır.
- **Seri yazma:** `ContikiRS232.writeArray` baytları `invokeSimulationThread` ile aynı sanal anda planlar; komut kuyruğu
  ana döngüde her olaydan önce işlendiğinden enjeksiyon deterministiktir ve bariyerin bloklamasıyla çakışmaz.
- **Ağ katılımı:** TSCH/RPL katılımı ~20 s sürüyor (uygulamalar ilk gönderimi ~20.6 s'de yapar); 10 s'lik izole test
  yalnızca el sıkışma/pencere mekaniğini doğrular, paket akışı 60 s koşuda görülür.
- **Segmentler (seed=1):** TSCH uplink med 22 ms; köprü+HaLow uplink sabit 4.24 ms (L=1 ms + boş kanalda RAW slot
  içi iletim); HaLow downlink+köprü 10–110 ms (AP uyuyan STA için bir sonraki beacon/TIM'e kadar tamponlar);
  TSCH downlink med 28 ms. Downlink kaybı Faz 1B ile aynı karakterde (fork RAW/TIM davranışı).
