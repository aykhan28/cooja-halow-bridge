#!/usr/bin/env bash
# Phase 2.0 dependencies: pure Java ZeroMQ (JeroMQ) for the Cooja lockstep plugin + jnacl (CURVE; JeroMQ
# build dependency). Downloads from Maven Central, verifies via .sha1, and stores under third_party/jeromq/.
# Run once OUTSIDE the network namespace; simulation runs are offline. Idempotent.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DEST="$ROOT/third_party/jeromq"
MAVEN="https://repo1.maven.org/maven2"
ARTIFACTS=(
  "org/zeromq/jeromq/0.6.0/jeromq-0.6.0.jar"
  "eu/neilalexander/jnacl/1.0.0/jnacl-1.0.0.jar"
)
mkdir -p "$DEST"
for a in "${ARTIFACTS[@]}"; do
  f="$DEST/$(basename "$a")"
  want=$(curl -fsS "$MAVEN/$a.sha1" | cut -c1-40)
  if [ -f "$f" ] && [ "$(sha1sum "$f" | cut -c1-40)" = "$want" ]; then
    echo "ok (cached) $(basename "$a")"; continue
  fi
  curl -fsS -o "$f.part" "$MAVEN/$a"
  got=$(sha1sum "$f.part" | cut -c1-40)
  [ "$got" = "$want" ] || { rm -f "$f.part"; echo "SHA1 MISMATCH: $a ($got != $want)"; exit 1; }
  mv "$f.part" "$f"
  echo "downloaded $(basename "$a") sha1=$got"
done
