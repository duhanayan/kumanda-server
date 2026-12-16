#!/bin/sh
# Turns an iOS crash/hang stack from the dashboard ("Runner + 123456" lines, MetricKit offsets into each
# binary's __TEXT segment) into function names, using the dSYMs of that exact build.
# Usage: scripts/symbolicate.sh <folder with *.dSYM of that version> < stack.txt
# dSYMs: Xcode Organizer → the archive → Show in Finder → Show Package Contents → dSYMs (keep every release's archive).
set -eu
dir=${1:?folder with .dSYM bundles}
while IFS= read -r line; do
  name=$(printf '%s' "$line" | sed -n 's/^\([^ ]*\) + \([0-9]*\)$/\1/p')
  off=$(printf '%s' "$line" | sed -n 's/^\([^ ]*\) + \([0-9]*\)$/\2/p')
  dwarf=""
  [ -n "$name" ] && dwarf=$(find "$dir" -path "*/Contents/Resources/DWARF/$name" -type f 2>/dev/null | head -1)
  if [ -z "$dwarf" ]; then
    printf '%s\n' "$line"
    continue
  fi
  base=$(otool -l "$dwarf" | awk '/segname __TEXT$/ {getline; print $2; exit}')
  addr=$(printf '0x%x' $((base + off)))
  printf '%s  %s\n' "$line" "$(xcrun atos -arch arm64 -o "$dwarf" -l "$base" "$addr")"
done
