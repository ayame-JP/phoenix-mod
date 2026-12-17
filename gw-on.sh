#!/bin/zsh
# Phoenix Gateway(WebSocket) を透過インターセプトする。要 sudo。
#   使い方:  sudo zsh ~/tools/phoenix-mod/gw-on.sh
#   停止:    Ctrl-C  →  /etc/hosts を自動復元・DNSフラッシュ・mitm停止（trap）
#   仕組み:  /etc/hosts で gateway.discord.gg -> 127.0.0.1、mitmproxy reverse が 443 で受けて実IPへ中継。
DIR="$(cd "$(dirname "$0")" && pwd)"
HOSTS=/etc/hosts
BAK="/tmp/hosts.phoenix-gw.bak"
GW_HOST="gateway.discord.gg"

[ "$(id -u)" -eq 0 ] || { echo "sudo で実行して: sudo zsh $0"; exit 1; }

# hosts 編集前に実IPを解決
GW_IP=$(dig +short "$GW_HOST" | grep -E '^[0-9]+\.' | head -1)
[ -z "$GW_IP" ] && { echo "gateway IP 解決失敗"; exit 1; }
echo "[gw] real gateway IP = $GW_IP"

cleanup() {
  echo "\n[gw] 復元中..."
  [ -f "$BAK" ] && cp "$BAK" "$HOSTS" && rm -f "$BAK"
  dscacheutil -flushcache 2>/dev/null
  killall -HUP mDNSResponder 2>/dev/null
  echo "[gw] /etc/hosts 復元・DNSフラッシュ完了"
}
trap cleanup EXIT INT TERM

# /etc/hosts バックアップ＆リダイレクト
cp "$HOSTS" "$BAK"
grep -q "[[:space:]]$GW_HOST\$" "$HOSTS" || echo "127.0.0.1 $GW_HOST" >> "$HOSTS"
dscacheutil -flushcache 2>/dev/null
killall -HUP mDNSResponder 2>/dev/null
echo "[gw] /etc/hosts: $GW_HOST -> 127.0.0.1 を追加"

# CA は実行ユーザのもの（信頼済み）を使う
USER_HOME=$(eval echo "~${SUDO_USER:-$USER}")
echo "[gw] mitmdump 起動 (listen 127.0.0.1:443, confdir=$USER_HOME/.mitmproxy)"
echo "[gw] === 準備OK。別途 Phoenix(PTB) を再起動すると Gateway がここを通る。止める時は Ctrl-C ==="
: > /tmp/phoenix-gw.log; chmod 666 /tmp/phoenix-gw.log 2>/dev/null
echo "[gw] ログは /tmp/phoenix-gw.log にも出力（Claudeが読む用）"
GW_IP="$GW_IP" mitmdump --mode reverse:https://$GW_HOST \
  --listen-host 127.0.0.1 --listen-port 443 \
  --set confdir="$USER_HOME/.mitmproxy" --set keep_host_header=true \
  -s "$DIR/gw_addon.py" 2>&1 | tee -a /tmp/phoenix-gw.log
