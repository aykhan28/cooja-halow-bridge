#!/usr/bin/env bash
# third_party/ns-3-802.11ah içindeki eski waf'ı (1.8.19) Python 3.12+ ile çalıştırır.
# ns3-side/pyshim: kaldırılmış `imp` modülü için shim. Kullanım: scripts/waf.sh configure ...
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/third_party/ns-3-802.11ah"
# waf kendi waflib'ini .waf3-*/ altına açar; ilk çalıştırmada aç, sonra PEP 479 düzeltmesini uygula
ls -d .waf3-*/waflib >/dev/null 2>&1 || python3 -W ignore::SyntaxWarning ./waf --version >/dev/null 2>&1 || true
# PEP 479 (Py3.7+): generator içinde `raise StopIteration` -> `return`
sed -i 's/^\(\s*\)raise StopIteration$/\1return/' .waf3-*/waflib/Node.py
# Proje senaryolarını ns-3 scratch/ altına eşitle (kaynak gerçeği ns3-side/scratch/)
for f in "$ROOT"/ns3-side/scratch/*.cc; do [ -e "$f" ] && install -m644 "$f" scratch/; done
# GCC 13: -Werror ile hataya dönen yeni uyarıları kapat; gerçek UB olan return-type hata kalır (configure sırasında okunur)
export CXXFLAGS_EXTRA="${CXXFLAGS_EXTRA:--Wno-error -Werror=return-type}"
# Faz 2 lockstep: sistem libzmq (libzmq3-dev). waf LINKFLAGS'ı nesnelerden ÖNCE koyar ve Ubuntu ld
# varsayılan --as-needed olduğundan yalın -lzmq düşürülür ("undefined reference to zmq_*") -> --no-as-needed.
export LINKFLAGS_EXTRA="${LINKFLAGS_EXTRA:--Wl,--no-as-needed -lzmq}"
PYTHONHASHSEED=0 PYTHONPATH="$ROOT/ns3-side/pyshim${PYTHONPATH:+:$PYTHONPATH}" exec python3 -W ignore::SyntaxWarning ./waf "$@"
