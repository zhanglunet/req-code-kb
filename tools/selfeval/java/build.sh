#!/bin/sh
# Makes the recorder: build.sh <output.jar>. Needs JDK 21 to 23.
set -e
here=$(cd "$(dirname "$0")" && pwd); tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
javac -nowarn -d "$tmp" --add-exports java.base/jdk.internal.org.objectweb.asm=ALL-UNNAMED "$here"/EvAgent.java "$here"/evrun/Ev.java
printf 'Premain-Class: EvAgent\nCan-Redefine-Classes: true\n' > "$tmp/manifest"
jar cfm "$1" "$tmp/manifest" -C "$tmp" .
