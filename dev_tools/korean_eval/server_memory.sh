#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Memory of the running FastAPI server and its chat workers, in MB (Linux).
#
# "pss" divides a page that several processes share among them, so the total
# is what the server and its workers take together. "private" is what one
# process holds alone: for a worker, what one more of them costs.
#
# The total moves with whatever else on the machine has the same Python
# libraries loaded, so compare two runs only under the same conditions.
#
# Usage (repo root, server running):
#   dev_tools/korean_eval/server_memory.sh [server pid]

set -uo pipefail

server="${1:-$(pgrep -f 'python[0-9.]* -m auto_ontology\.server' | head -1)}"
if [ -z "$server" ] || [ ! -r "/proc/$server/smaps_rollup" ]; then
  echo "No running server found (python -m auto_ontology.server); pass its pid." >&2
  exit 1
fi

children=$(pgrep -P "$server" || true)
grandchildren=""
for child in $children; do
  grandchildren="$grandchildren $(pgrep -P "$child" || true)"
done

total=0
count=0
for pid in $server $children $grandchildren; do
  [ -r "/proc/$pid/smaps_rollup" ] || continue
  command=$(tr '\0' ' ' < "/proc/$pid/cmdline")
  parent=$(awk '{print $4}' "/proc/$pid/stat")
  case "$command" in
    *resource_tracker*) kind="tracker" ;;
    *spawn_main*) kind="worker" ;;
    *forkserver*) if [ "$parent" = "$server" ]; then kind="fork-server"; else kind="worker"; fi ;;
    *) if [ "$pid" = "$server" ]; then kind="server"; else kind="other"; fi ;;
  esac
  read -r pss private < <(awk '
    /^Pss:/ {pss = $2}
    /^Private_Clean:|^Private_Dirty:/ {private += $2}
    END {printf "%d %d\n", pss / 1024, private / 1024}' "/proc/$pid/smaps_rollup")
  printf '%-8s %-12s pss %5d MB   private %5d MB\n' "$pid" "$kind" "$pss" "$private"
  total=$((total + pss))
  count=$((count + 1))
done
echo "total pss ${total} MB over ${count} processes"
