#!/usr/bin/env bash
# Faz 2.0 bağımlılıkları: Cooja lockstep eklentisi için saf Java ZeroMQ (JeroMQ) + jnacl (CURVE; JeroMQ
# derleme bağımlılığı). Maven Central'dan indirir, .sha1 ile doğrular, third_party/jeromq/ altına koyar.
# Ağ ad alanı DIŞINDA bir kez çalıştırılır; koşular çevrimdışıdır. İdempotent.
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
    echo "ok (önbellekte) $(basename "$a")"; continue
  fi
  curl -fsS -o "$f.part" "$MAVEN/$a"
  got=$(sha1sum "$f.part" | cut -c1-40)
  [ "$got" = "$want" ] || { rm -f "$f.part"; echo "SHA1 UYUŞMAZLIĞI: $a ($got != $want)"; exit 1; }
  mv "$f.part" "$f"
  echo "indirildi $(basename "$a") sha1=$got"
done
