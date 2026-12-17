#!/bin/zsh
# PTB(Phoenix) を一旦終了し、ローカルMITMプロキシ経由で再起動する。
# メインの stable(classic + Equicord mod) には一切触らない。
PROXY="http://127.0.0.1:8080"
APP=$(ls -d "$HOME/Library/Application Support/discordptb/"phoenix-*/"Discord PTB.app" 2>/dev/null | sort -V | tail -1)
if [ -z "$APP" ]; then
  echo "Phoenix PTB app が見つからない"
  exit 1
fi
BIN="$APP/Contents/MacOS/Discord PTB"

echo "quitting Discord PTB ..."
osascript -e 'tell application "Discord PTB" to quit' 2>/dev/null
sleep 2
pkill -f "discordptb/phoenix-.*/Discord PTB.app/Contents/MacOS" 2>/dev/null
sleep 1

echo "launching via $PROXY :"
echo "  $BIN"
HTTPS_PROXY="$PROXY" HTTP_PROXY="$PROXY" ALL_PROXY="$PROXY" NO_PROXY="127.0.0.1,localhost" \
  "$BIN" >/tmp/phoenix-ptb-proxy.log 2>&1 &
echo "launched (pid $!).  log: /tmp/phoenix-ptb-proxy.log"
