#!/usr/bin/env bash
# Runs the legacy waf (1.8.19) inside third_party/ns-3-802.11ah under Python 3.12+.
# ns3-side/pyshim: shim for the removed `imp` module. Usage: scripts/waf.sh configure ...
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT/third_party/ns-3-802.11ah"
# waf unpacks its own waflib under .waf3-*/; unpack on first run, then apply the PEP 479 fix
ls -d .waf3-*/waflib >/dev/null 2>&1 || python3 -W ignore::SyntaxWarning ./waf --version >/dev/null 2>&1 || true
# PEP 479 (Py3.7+): replace `raise StopIteration` inside generators with `return`
sed -i 's/^\(\s*\)raise StopIteration$/\1return/' .waf3-*/waflib/Node.py
# Sync project scenarios into ns-3 scratch/ (source of truth is ns3-side/scratch/)
for f in "$ROOT"/ns3-side/scratch/*.cc; do [ -e "$f" ] && install -m644 "$f" scratch/; done
# GCC 13: disable new warnings promoted to errors by -Werror; keep return-type as error since it is real UB (read during configure)
export CXXFLAGS_EXTRA="${CXXFLAGS_EXTRA:--Wno-error -Werror=return-type}"
# Phase 2 lockstep: system libzmq (libzmq3-dev). waf places LINKFLAGS BEFORE objects and Ubuntu ld
# defaults to --as-needed, which drops plain -lzmq ("undefined reference to zmq_*") -> --no-as-needed.
export LINKFLAGS_EXTRA="${LINKFLAGS_EXTRA:--Wl,--no-as-needed -lzmq}"
PYTHONHASHSEED=0 PYTHONPATH="$ROOT/ns3-side/pyshim${PYTHONPATH:+:$PYTHONPATH}" exec python3 -W ignore::SyntaxWarning ./waf "$@"
