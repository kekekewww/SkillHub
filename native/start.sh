#!/bin/bash
set -eu
cd "$(dirname "$0")"
source env.sh
umask 077
for kind in "${@:-both}"; do
    case "$kind" in
      both) bash start.sh embed decide ;;
      embed|decide)
        test -s "$HOME/.config/skillhub-local/$kind.token"
        test -s models.lock.json
        if [ -e "cache/$kind.pid" ] && pid=$(cat "cache/$kind.pid") && [[ "$pid" =~ ^[0-9]+$ ]] && ps -p "$pid" -o command= | grep -Fq "$PWD/worker.py $kind"; then echo "$kind running"; continue; fi
        perl -MPOSIX -e 'fork and wait,exit;setsid;fork and exit;exec @ARGV' nohup "$PWD/$kind/.venv/bin/python" "$PWD/worker.py" "$kind" >>"cache/$kind.worker.log" 2>&1 </dev/null
        echo "$kind starting"
        ;;
      *) exit 2 ;;
    esac
done
