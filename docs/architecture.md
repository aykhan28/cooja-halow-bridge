# Mimari: Cooja (TSCH+RPL) ↔ ns-3 (802.11ah) Eş-Simülasyon Köprüsü

## 1. Hedef

Contiki-NG düğümlerinden oluşan bir IEEE 802.15.4e TSCH + RPL ağı (Cooja'da) ile bir IEEE 802.11ah (Wi-Fi HaLow) ağını (ns-3-802.11ah'ta) tek bir uçtan uca IPv6 yolunda birleştirmek ve bu yolda **paket kaybı, gecikme ve iki simülatör arasındaki saat kaymasını** ölçmek.

```
 Cooja (Contiki-NG)                       Linux host (WSL2)                        ns-3-802.11ah
┌─────────────────────┐   serial socket  ┌───────────────────────┐  TAP (L2)   ┌─────────────────────────┐
│ TSCH/RPL düğümleri  │ ───────────────▶ │ tunslip6 → tun0       │             │ TapBridge ⇄ ghost node  │
│ rpl-border-router ──┼─ SLIP (TCP:60001)│  ip route / fwd       │ ◀─────────▶ │ S1G AP ⇄ STA'lar        │
└─────────────────────┘                  │ bridge/ (ZMQ sync,    │   tap-ns3   │ RAW / TWT konfigürasyonu│
        ▲                                │  tap_router)          │             └─────────────────────────┘
        │ ZMQ (lockstep, Faz 2)          └───────────────────────┘                        ▲
        └─────────────────────────────── sync_broker ─────────────────────────────────────┘
```

## 2. MVP: RealTime + TapBridge (Faz 1)

En az kodla çalışan ilk sürüm; iki simülatör de **duvar saatine** kilitlenir.

| Bileşen | Seçim | Not |
|---|---|---|
| Cooja hızı | Simülasyon hızı %100 (real-time) | `Simulation → speed limit 100%` veya `.csc` içinde ayar |
| Cooja ↔ host | `rpl-border-router` + Serial Socket (Server) + `tunslip6` | host'ta `tun0`, prefix ör. `fd00::/64` |
| ns-3 zamanlayıcı | `RealtimeSimulatorImpl` (`SimulatorImplementationType=ns3::RealtimeSimulatorImpl`, `HardLimit` ile) | `ChecksumEnabled=true` zorunlu |
| ns-3 ↔ host | `TapBridge` **UseLocal** (STA `SupportsSendFrom()=false`) | host `tap-ns3` MAC = STA MAC `02:00:00:00:00:01` (AID=1), `fd01::2/64` |
| Yönlendirme | Ad alanı içinde IPv6 forwarding + statik rotalar (`fd00::/64`→`tun0`, `fd01::/64`→`tap-ns3`); NDP proxy opsiyonel (`--ndp-proxy`), yönlendirmeli tasarımda gerekmez | `bridge/tap_router.py` |
| İzolasyon | `unshare -r -n -p -f -m --mount-proc --kill-child` (kullanıcı+ağ+PID ad alanı) | sudo gerekmez; host ağına dokunulmaz; çıkışta tüm süreç/arayüzler çekirdekçe temizlenir |
| 802.11ah | S1G AP + STA'lar, RAW grupları, (destekleniyorsa) TWT | `ns3-side/` altında senaryo + konfig |

**Sınırlamalar:** Real-time modda her iki simülatör de hesaplama yüküne bağlı olarak geride kalabilir (Cooja'da çok düğüm, ns-3'te çok STA). Bu durumda ölçülen gecikme simülasyon değil host artefaktı içerir. Bu yüzden MVP'de:
- ns-3 `HardLimit` aşımları ve Cooja hız düşüşleri loglanır,
- `analysis/` betikleri Cooja sanal saati, ns-3 sim saati ve host monoton saati arasındaki ofseti ölçer (clock drift).

## 3. ZeroMQ Lockstep Senkronizasyonu (Faz 2)

Real-time bağımlılığını kaldırmak için iki simülatör **sanal zamanda adım adım** ilerletilir.

### Protokol (bridge/protocol.py)
- Taşıma: ZeroMQ `ROUTER` (broker, `bridge/sync_broker.py`) ↔ `DEALER` (her simülatörde bir istemci).
- Mesajlar JSON: `HELLO{name}`, `READY{name, t_us}`, `ADVANCE{until_us}`, `PKT{src, dst, t_us, len, id}`, `BYE`.
- Zaman birimi: mikrosaniye (Cooja `sim.getSimulationTime()` µs; ns-3 `Simulator::Now().GetMicroSeconds()`).

### Algoritma (sabit pencere, muhafazakâr)
1. Broker her iki istemciden `HELLO` bekler.
2. Pencere `Δ` (varsayılan 1 ms; TSCH slot uzunluğu 10 ms'den küçük, 802.11ah RAW slot çözünürlüğüyle uyumlu seçilmeli) ile `ADVANCE{until = T + Δ}` yayınlanır.
3. Her simülatör `until` anına kadar olayları işler, durur ve `READY{t_us = until}` gönderir.
4. İki `READY` de gelince `T ← T + Δ` ve 2. adıma dönülür.
5. Pencere içinde sınırı geçen paketler bir sonraki pencerenin başında karşı tarafa enjekte edilir → **ek gecikme ≤ Δ** (lookahead hatası); analizde bu sınır raporlanır.

### Entegrasyon noktaları
- **Cooja:** Contiki-NG Cooja'ya bir ScriptRunner betiği veya küçük bir Java eklentisi; her pencere sonunda simülasyonu duraklatıp broker'a `READY` gönderir.
- **ns-3:** `DefaultSimulatorImpl` ile her `Δ`'da tekrarlayan bir olay, ZMQ `ADVANCE` gelene kadar bloklar. TapBridge real-time zorunluluğu nedeniyle Faz 2'de paketler TAP yerine ZMQ `PKT` mesajlarıyla ve `FdNetDevice`/özel `NetDevice` üzerinden taşınır.

## 4. Ölçüm ve Doğrulama

| Metrik | Kaynak | Betik |
|---|---|---|
| PDR, kayıp | Cooja log (gönderim/alım seq), ns-3 trace, tshark | `analysis/` |
| Uçtan uca gecikme | Paket id eşlemesi, her iki tarafta zaman damgası | `analysis/` |
| Saat kayması | Cooja sanal saati vs ns-3 sim saati vs host monoton saati | `analysis/` |


## 5. Riskler

- `ns-3-802.11ah` eski bir ns-3 tabanlıdır (waf, eski C++); GCC 13 ile derleme yamaları gerekebilir.
- WSL2'de `/dev/net/tun` mevcut, ancak TapBridge `tap-creator` için root/capability gerekir.
- Real-time modda yüksek düğüm sayısı ölçümleri bozar → Faz 2 lockstep.

## 6. Fazlar

- **Faz 0:** Ortam kontrolü, klasör iskeleti, bu doküman.
- **Faz 1A:** `third_party/` klonlama + Python 3.12/GCC 13 derleme yamaları. ✅
- **Faz 1B:** RealTime + TapBridge MVP, TSCH UDP → 802.11ah RAW → AP echo uçtan uca. ✅ (bkz. §7)
- **Faz 2:** ZeroMQ lockstep, Cooja ve ns-3 istemcileri (tasarım: [lockstep_design.md](lockstep_design.md)).
- **Faz 3:** RAW/TWT parametre taraması, analiz ve raporlama.

## 7. Faz 1B: Uygulama ve Ölçüm Bulguları

### 7.1 Koşu mimarisi (`scripts/run_all.sh [süre]`)

```
unshare (user+net+pid ns, uid 0 ↦ kullanıcı)
 ├─ tap_router setup-tap   tap-ns3 (MAC=STA MAC, fd01::2/64), forwarding=1
 ├─ Cooja --no-gui         mvp_1br_3tsch.csc; ScriptRunner: sim.setSpeedLimit(1.0), her satıra wall_ms
 │    └─ SerialSocketServer :60001 (BR, mote 1)
 ├─ tunslip6 -a 127.0.0.1 -p 60001 -t tun0 fd00::1/64  → tap_router routes
 ├─ tshark -i tun0 -i tap-ns3 → mvp.pcap (pcapng)
 └─ halow_tap_bridge (RealtimeSimulatorImpl, TapBridge UseLocal, simTime=süre+5 → doğal bitiş, pcap flush)
```
Çıktılar `logs/run-<ts>/`; analiz: `analysis/analyze_mvp.py [--run-dir ...]`.

### 7.2 Uçtan uca sonuçlar (60 s, 3 TSCH düğümü, 5 s periyot, 1 MHz S1G, tek RAW grubu 96.4 ms)

| Metrik | run-165142 | run-171919 |
|---|---|---|
| Uplink PDR (TSCH → 802.11ah → AP `ECHO_RX`) | **25/25 (1.00)** | 25/25 (1.00) |
| Uçtan uca echo PDR | **21/25 (0.84)** | 19/25 (0.76) |
| RTT (düğüm saati) ort / p95 / maks | 274 / 722 / 943 ms | 172 / 263 / 350 ms |
| 802.11ah segmenti (tap-ns3 istek → yanıt) ort / maks | **63 / 109 ms** | 66 / 115 ms |
| Host yönlendirme tun0 → tap-ns3 ort | 1.4 ms (ilk paket ND: 35 ms) | — |
| Kayıp yeri | 2× 802.11ah downlink, 2× TSCH downlink | 5× 802.11ah downlink, 1× TSCH downlink |

Zayıf halka **802.11ah downlink**: AP yanıtı STA'nın TIM/RAW uyanıklık penceresine denk gelmediğinde 7 MAC denemesiyle düşüyor (AP pcap'inde yanıtların ~yarısı retry).

### 7.3 Saat kayması

- İlk rapordaki **Cooja `−56 ms/s`** değeri pcap tabanlı vekil ölçümdü (Cooja TX sim zamanı vs `tun0` varış zamanı; TSCH gecikmesini içerir) ve doğrusal eğim olarak yorumlanmıştı.
- Doğrudan ölçüm (ScriptRunner satırlarına `wall_ms` eklendi, run-171919): 62.6 s'de toplam **−1987 ms**; bunun **2296 ms'i iki duraksamadan** (t≈30.6 s: 460 ms, t≈32.6 s: 1836 ms). Duraksamalar hariç sürekli eğim **+4.9 ms/s** (hız sınırlayıcı geride kalınca yetişmeye çalışıyor). Yani kayma sürekli değil, **basamaklı**.
- ns-3 `RealtimeSimulatorImpl` (BestEffort): run-165142'de ≤1.9 ms; run-171919'da Cooja duraksamasıyla **aynı anda 342 ms** geride kaldı → host düzeyinde (WSL/JVM) takılma iki simülatörü birlikte etkiliyor.
- Sonuç: real-time eşlemede ölçülen gecikme, simülasyon değil host artefaktı içerebilir → **Faz 2 lockstep** gerekçesi.

### 7.4 ns-3-802.11ah çatalında bulunan ve çözülen engeller

| Sorun | Çözüm |
|---|---|
| `ApWifiMac::ForwardDown`: IPv6 multicast için sınırsız AID araması → t=0'da sonsuz döngü | kaynak yaması: `IsGroup()` + sınır kontrolü |
| `EdcaTxopN`: `m_sleepList.find()->second` end() okuması (UB) | kaynak yaması |
| AID = STA MAC son 13 biti; RAW grubu dışı AID → STA hiç iletmez | `staMac=…:01` (AID 1) |
| Mac48 arayüzde link-local adres listeye eklenmiyor → ND başarısız + assert | senaryo link-local'i elle ekler |
| TIM ile uyuyan STA AP multicast NS'ini kaçırır → echo ND'de takılır | AP default route = host link-local + PERMANENT ND kaydı |
| TapBridge `tap-creator` `execlp` ile PATH'te aranır | `run_all.sh` PATH'e `build/src/tap-bridge` ekler |

## 8. Faz 2: Lockstep Eş-Simülasyon Bulguları

Ayrıntılar: `docs/lockstep_design.md` (§8 tablo ve bulgu bölümleri).

| | Faz 1B (RealTime + TapBridge) | Faz 2 (ZeroMQ lockstep) |
|---|---|---|
| Zaman | iki bağımsız gerçek zaman saati | broker pencereleri Δ = L = 1 ms, sanal |
| Saat kayması | −1987 ms / 62.6 s (2.3 s takılma) | **0.0 ms** (yapı gereği; ölçüldü) |
| Tekrarlanabilirlik | yok | aynı seed → bayt-bayt aynı izler |
| Ayrıcalık | `unshare` + tun/tap | yok (yalnız yerel TCP) |
| 60 s koşu süresi | ≥ 60 s (gerçek zamana bağlı) | ≈ 22 s (ölçülen) |
| Uplink / echo (60 s) | 25/25, 19–21/25 | 17/17, 14/17 (seed=1) |

Çalıştırma: `scripts/build_cooja_lockstep.sh` (bir kez), `scripts/waf.sh build`, sonra
`scripts/run_lockstep.sh 60` ve `analysis/analyze_lockstep.py <run_dir> --compare <run_dir2>`.
