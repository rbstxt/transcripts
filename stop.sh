#!/bin/sh
# Stop only this viewer's server.py on 127.0.0.1:$TV_PORT (never anything else on that port)
PORT=${TV_PORT:-47321}
for pid in $(/usr/sbin/lsof -nP -tiTCP@127.0.0.1:$PORT -sTCP:LISTEN); do
  ps -p "$pid" -o command= | grep -q 'server.py' && kill "$pid" && echo "stopped $pid"
done
