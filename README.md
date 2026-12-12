# cooja-halow-bridge

Contiki-NG/Cooja (IEEE 802.15.4e TSCH + RPL) ile ns-3-802.11ah (Wi-Fi HaLow) arasında bir eş-simülasyon köprüsü. Uçtan uca IPv6 trafiğinde paket kaybını, gecikmeyi ve iki simülatör arasındaki saat kaymasını ölçmek için kullanılır.

Mimari: [docs/architecture.md](docs/architecture.md). Faz 1'de RealTime + TapBridge MVP, Faz 2'de ZeroMQ lockstep.

## Dizinler

| Dizin | İçerik |
|---|---|
| `third_party/` | `contiki-ng`, `ns-3-802.11ah` (proje içine sıfırdan klonlanır, git'e eklenmez) |
| `bridge/` | ZeroMQ zaman senkronizasyonu (`sync_broker.py`, `protocol.py`) ve TAP/tunslip6 yönlendirme (`tap_router.py`) |
| `contiki-side/` | Border router yamaları, uygulamalar, TSCH+RPL `.csc` |
| `ns3-side/` | 802.11ah + TapBridge senaryosu, RAW/TWT konfigürasyonu |
| `scripts/` | `check_env.sh`, `run_all.sh`, `collect_logs.sh` |
| `analysis/` | Saat kayması, gecikme, PDR doğrulama |
| `logs/` | Tüm çalıştırma ve derleme çıktıları (git'e eklenmez) |

## Hızlı başlangıç

```bash
scripts/check_env.sh                 # eksik araçları listeler
python3 -m pip install pyzmq         # bridge için
python3 -m bridge.tap_router         # host yönlendirme planı (kuru çalıştırma)
```

Faz 2 lockstep (sanal zaman, sudo/tap gerekmez):

```bash
scripts/fetch_deps.sh                # JeroMQ (bir kez, ağ gerekir)
scripts/build_cooja_lockstep.sh      # Cooja eklentisi
scripts/waf.sh build                 # ns-3 (halow_lockstep_bridge)
scripts/run_lockstep.sh 60 logs/run-a                     # broker + Cooja + ns-3, 60 s sanal
SEED=1 scripts/run_lockstep.sh 60 logs/run-b
.venv/bin/python analysis/analyze_lockstep.py logs/run-a --compare logs/run-b --pretty
```

## İzolasyon

Sistemde kurulu başka Contiki-NG/ns-3 kopyaları kullanılmaz. Tüm yollar `third_party/` altını gösterir.
