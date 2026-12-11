# ns3-side

ns-3-802.11ah tarafı. Kaynak: `../third_party/ns-3-802.11ah`.

Planlanan içerik:
- `scratch/halow_tap_bridge.cc` (MEVCUT, Faz 1B) — aşağıya bkz.
- ~~`scratch/halow-tapbridge.cc`~~ — S1G AP + STA'lar, `TapBridge` (ConfigureLocal/UseLocal, `tap-ns3`), `RealtimeSimulatorImpl` + `ChecksumEnabled`
- `config/raw-*.txt` — RAW grup / slot konfigürasyonları
- `config/twt-*.json` — TWT parametreleri (fork destekliyorsa)
- `patches/` — modern GCC ile derleme yamaları (gerekirse)

## Derleme (Python 3.12 + GCC 13)

```bash
cd third_party/ns-3-802.11ah && git checkout $(cat ../../ns3-side/patches/BASE_COMMIT) \
  && git apply ../../ns3-side/patches/0001-py3-gcc13-build-fixes.patch && cd ../..
scripts/waf.sh configure --enable-examples --enable-tests   # CXXFLAGS_EXTRA varsayılanı: -Wno-error -Werror=return-type
scripts/waf.sh build > logs/build-ns3.log 2>&1
```

- `pyshim/`: waf 1.8.19 için `imp` ve `open(...,'rU')` uyumluluğu; `scripts/waf.sh` waflib'deki `raise StopIteration`'ı (PEP 479) düzeltir.
- `patches/0001-...`: 5 build betiği Python 3'e (fissix/2to3), `file()`→`open()`, md5 `.encode()`; C++: `delete`→`delete[]` (tcp-client, TCPFirmwareServer), `return-type` (s1g-raw-control, SimpleTCPClient), `SetReference` varsayılan frekans, `TcpSocketBase::m_state` protected, `tcp-variants-comparison` içinden kaldırılmış Tahoe/Reno.
  802.11ah IPv6 düzeltmeleri (Faz 1B): `ap-wifi-mac.cc` ForwardDown, grup adresleri (IPv6 multicast) için sınırsız AID aramasında sonsuz döngüye giriyordu → `IsGroup()` + sınır kontrollü arama; `edca-txop-n.cc` `m_sleepList.find()->second` end() okuması (UB) → koruma.

## Faz 1B senaryosu: `scratch/halow_tap_bridge.cc`

`scripts/waf.sh` her çağrıda `ns3-side/scratch/*.cc` dosyalarını ns-3 `scratch/` altına kopyalar.
Önemli çatal davranışları (koşu sırasında bulundu):
- **AID = STA MAC'in son 13 biti** (`ApWifiMac::SendAssocResp`). `--staMac` RAW grubundaki AID ile eşleşmeli (varsayılan `02:00:00:00:00:01` → AID 1).
- TapBridge `UseLocal`: host tap MAC'i = STA MAC (aksi halde MAC değişip AID tablosu bozulur).
- `Ipv6Interface` Mac48 için link-local'i arayüze eklemiyor → senaryo elle ekler (yoksa ND başarısız + assert).
- TIM ile uyuyan STA, AP'nin multicast NS'ini kaçırır → AP default route next-hop = host tap link-local, ve bu komşu için PERMANENT ND kaydı (`--staticNeighbor=1`).
