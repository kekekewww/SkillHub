#!/bin/bash
set -eu
cd "$(dirname "$0")"
for kind in "${@:-both}"; do
    case "$kind" in
      both) bash stop.sh embed decide ;;
      embed|decide)
        if [ -e "cache/$kind.pid" ] && pid=$(cat "cache/$kind.pid") && [[ "$pid" =~ ^[0-9]+$ ]] && ps -p "$pid" -o command= | grep -Fq "$PWD/worker.py $kind"; then
          kill -TERM "$pid"
          for i in {1..50}; do kill -0 "$pid" 2>/dev/null || break; sleep .1; done
        fi ;;
      *) exit 2 ;;
    esac
done
