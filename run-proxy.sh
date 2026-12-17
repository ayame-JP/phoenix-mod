#!/bin/zsh
# ローカルMITMプロキシを 127.0.0.1:8080 で起動（addon.py を読む）
# 停止: Ctrl-C
cd "$(dirname "$0")" || exit 1
echo "mitmdump -> 127.0.0.1:8080  (addon.py)  / 停止は Ctrl-C"
exec mitmdump -s addon.py --listen-host 127.0.0.1 --listen-port 8080 \
  --set stream_large_bodies=3m
