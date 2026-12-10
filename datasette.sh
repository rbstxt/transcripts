#!/bin/sh
# Datasette で同じ索引を表として開く（読み取り専用）
cd "$(dirname "$0")"
exec datasette data/transcripts.db -p 8001 -o -m datasette-metadata.json \
  --setting sql_time_limit_ms 15000 --setting facet_time_limit_ms 3000 --setting default_page_size 50 "$@"
