#!/usr/bin/env bash
# Phase 2.3: Build the Cooja lockstep plugin (without touching the Cooja build, javac against cooja.jar).
# Since cooja.jar is compiled with Java 25, use the JDK 25 toolchain downloaded by Gradle for Cooja.
# Output: contiki-side/cooja-lockstep/lib/{lockstep.jar, jeromq-0.6.0.jar, jnacl-1.0.0.jar}
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
COOJA="$ROOT/third_party/contiki-ng/tools/cooja"
P="$ROOT/contiki-side/cooja-lockstep"
JDK="${JDK25:-$(dirname "$(dirname "$(find "$HOME/.gradle/jdks" -maxdepth 3 -path '*25*' -name javac -type f | head -1)")")}"
[ -x "$JDK/bin/javac" ] || { echo "JDK 25 not found (specify via JDK25=...)" >&2; exit 1; }
[ -f "$COOJA/build/libs/cooja.jar" ] || { echo "cooja.jar missing: build Cooja first" >&2; exit 1; }
"$ROOT/scripts/fetch_deps.sh"
CP="$COOJA/build/libs/cooja.jar:$COOJA/build/libs/lib/*:$ROOT/third_party/jeromq/*"
rm -rf "$P/build" && mkdir -p "$P/build/classes" "$P/lib"
"$JDK/bin/javac" --release 21 -Xlint:all -Werror -encoding UTF-8 -cp "$CP" -d "$P/build/classes" "$P"/src/halowbridge/*.java
"$JDK/bin/jar" --create --file "$P/lib/lockstep.jar" -C "$P/build/classes" .
cp "$ROOT"/third_party/jeromq/*.jar "$P/lib/"
"$JDK/bin/java" -cp "$P/lib/lockstep.jar" "$P/test/LockstepSelfTest.java"
echo "BUILD_OK jdk=$("$JDK/bin/javac" -version 2>&1) jar=$P/lib/lockstep.jar"
