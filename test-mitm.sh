#!/bin/zsh
# Phoenix(PTB) を MITM 経由で起動し、discord REST を可視化する一発テスト。
#   前提: mitmproxy CA を login keychain に信頼追加済み（済んでる）
#   使い方: zsh test-mitm.sh [ネットワークサービス名=Wi-Fi] [待ち秒=15]
#   終了時（Ctrl-C含む）に system proxy を必ず OFF に戻す。
DIR="$(cd "$(dirname "$0")" && pwd)"
SVC="${1:-Wi-Fi}"
WAIT="${2:-15}"
LOG=/tmp/phoenix-mitm.log

# 1. proxy 起動（無ければ）
if ! pgrep -f "mitmdump -s .*addon.py" >/dev/null; then
  ( cd "$DIR" && mitmdump -s addon.py --listen-host 127.0.0.1 --listen-port 8080 \
      --set stream_large_bodies=3m >"$LOG" 2>&1 & )
  sleep 2
  echo "[test-mitm] proxy started"
fi
MARK=$(wc -l < "$LOG" 2>/dev/null || echo 0)

# 2. system proxy ON（終了時に必ず OFF）
cleanup() {
  networksetup -setsecurewebproxystate "$SVC" off 2>/dev/null
  networksetup -setwebproxystate "$SVC" off 2>/dev/null
  echo "[test-mitm] system proxy OFF (restored)"
}
trap cleanup EXIT INT TERM
networksetup -setsecurewebproxy "$SVC" 127.0.0.1 8080
networksetup -setwebproxy "$SVC" 127.0.0.1 8080
echo "[test-mitm] system proxy ON ($SVC -> 127.0.0.1:8080)"

# 3. Phoenix(PTB) 再起動 → 4. 待って 5. 表示（cleanup は trap で自動）
"$DIR/launch-phoenix-ptb.sh"
sleep "$WAIT"
echo "=== captured discord flows ==="
tail -n +$((MARK+1)) "$LOG" 2>/dev/null | grep -aiE 'decrypted OK|REWROTE|discord\.com/api|ptb\.discord\.com/api' | head -80
