"""
Phoenix Gateway MITM addon (phase2)
  - message logger / anti-delete / edit-log
  - hidden-channel reveal
  - VC activity monitor

reverse モードの upstream を実IPへ差し替え（/etc/hosts の 127.0.0.1 ループを断つ、SNIは維持）。
Gateway WebSocket(zstd-stream) を復号して:
  MESSAGE_CREATE → id→本文をキャッシュ
  MESSAGE_UPDATE → 編集前→後を記録
  MESSAGE_DELETE → キャッシュから本文を復元（anti-delete）
  GUILD_CREATE   → @everyone が VIEW 不可の「隠しチャンネル」を抽出（※ヒューリスティック）
  VOICE_STATE_UPDATE → VC の出入りを記録
出力は ~/phoenix-mod-logs/ 配下（永続）。zstd は Python3.14+ 標準 compression.zstd 優先。
"""
import json
import logging
import os
import time
from collections import OrderedDict

log = logging.getLogger("phoenix-gw")

GW_HOST = "gateway.discord.gg"
GW_IP = os.environ.get("GW_IP", "")
EVENTS_PATH = "/tmp/phoenix-gw-events.log"
LOGDIR = os.path.expanduser("~/phoenix-mod-logs")
os.makedirs(LOGDIR, exist_ok=True)
DELETED_PATH = os.path.join(LOGDIR, "messagelog.txt")       # 削除/編集（永続）
HIDDEN_PATH = os.path.join(LOGDIR, "hidden-channels.txt")   # 隠しチャンネル
VC_PATH = os.path.join(LOGDIR, "vc-activity.txt")           # VC出入り
VIEW_CHANNEL = 1 << 10
CACHE_MAX = 8000

_decmode = None
try:
    from compression import zstd as _czstd  # Python 3.14+ 標準
    _decmode = "stdlib"
except Exception:  # noqa: BLE001
    try:
        import zstandard as _zstandard
        _decmode = "zstandard"
    except Exception:  # noqa: BLE001
        _decmode = None
HAVE_ZSTD = _decmode is not None


class _StdlibStream:
    def __init__(self) -> None:
        self.d = _czstd.ZstdDecompressor()

    def decompress(self, data: bytes) -> bytes:
        out = self.d.decompress(data)
        while getattr(self.d, "eof", False) and getattr(self.d, "unused_data", b""):
            rest = self.d.unused_data
            self.d = _czstd.ZstdDecompressor()
            out += self.d.decompress(rest)
        return out


def _new_decompressor():
    if _decmode == "stdlib":
        return _StdlibStream()
    if _decmode == "zstandard":
        return _zstandard.ZstdDecompressor().decompressobj()
    return None


_streams: dict[str, object] = {}
_cache: "OrderedDict[str, dict]" = OrderedDict()  # msg_id -> {author, content, ch}
_guild_names: dict[str, str] = {}
_chan_names: dict[str, str] = {}
_seen_guilds: set[str] = set()

CHAN_TYPES = {0: "text", 2: "voice", 4: "category", 5: "news", 13: "stage", 15: "forum"}


def _append(path: str, line: str) -> None:
    try:
        with open(path, "a") as f:
            f.write(line + "\n")
    except Exception:  # noqa: BLE001
        pass


def _emit(line: str) -> None:
    msg = f"[{time.strftime('%H:%M:%S')}] {line}"
    log.warning(msg)
    _append(EVENTS_PATH, msg)


def _tslog(path: str, line: str) -> None:
    _append(path, f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}")


def _cache_put(mid, author, content, ch) -> None:
    if not mid:
        return
    _cache[mid] = {"author": author, "content": content, "ch": ch}
    _cache.move_to_end(mid)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)


def server_connect(data) -> None:
    try:
        host = (data.server.sni or (data.server.address[0] if data.server.address else "") or "")
        if GW_IP and "discord.gg" in host:
            port = data.server.address[1] if data.server.address else 443
            data.server.address = (GW_IP, port)
            data.server.sni = GW_HOST
    except Exception as e:  # noqa: BLE001
        _emit(f"server_connect override 失敗: {e}")


def _on_guild(d: dict) -> None:
    gid = str(d.get("id") or "")
    gname = d.get("name") or gid
    _guild_names[gid] = gname
    for c in (d.get("channels") or []):
        _chan_names[str(c.get("id"))] = c.get("name")
    # VC スナップショット（接続時点の在室）
    for vs in (d.get("voice_states") or []):
        cid = str(vs.get("channel_id") or "")
        if cid:
            _tslog(VC_PATH, f"[snapshot] {gname} / #{_chan_names.get(cid, cid)}: user {vs.get('user_id')}")
    # 隠しチャンネル抽出（1 guild 1 回）
    if gid in _seen_guilds:
        return
    _seen_guilds.add(gid)
    hidden = []
    for c in (d.get("channels") or []):
        for ow in (c.get("permission_overwrites") or []):
            try:
                if str(ow.get("id")) == gid and (int(ow.get("deny", "0")) & VIEW_CHANNEL):
                    hidden.append(c)
                    break
            except Exception:  # noqa: BLE001
                pass
    if hidden:
        _tslog(HIDDEN_PATH, f"=== {gname} ({gid}) — 隠しチャンネル {len(hidden)}件（@everyone VIEW拒否, ヒューリスティック）===")
        for c in hidden:
            ty = CHAN_TYPES.get(c.get("type"), c.get("type"))
            topic = (c.get("topic") or "")[:80]
            _tslog(HIDDEN_PATH, f"   #{c.get('name')} [{ty}]" + (f"  topic={topic!r}" if topic else ""))
        _emit(f"[GW] hidden channels: {gname} -> {len(hidden)}件 ({HIDDEN_PATH})")


def _on_voice(d: dict) -> None:
    uid = d.get("user_id")
    cid = str(d.get("channel_id") or "")
    g = _guild_names.get(str(d.get("guild_id") or ""), "?")
    if cid:
        _tslog(VC_PATH, f"{g} / #{_chan_names.get(cid, cid)} <- user {uid} (join/move)")
    else:
        _tslog(VC_PATH, f"{g} <- user {uid} (left VC)")


class GwMod:
    def __init__(self) -> None:
        self.count = 0
        _emit(f"=== logger+reveal loaded (zstd={_decmode or 'OFF'}, cache={len(_cache)}) ===")

    def websocket_start(self, flow) -> None:
        _emit(f"[GW] websocket START {flow.request.pretty_url}")

    def websocket_end(self, flow) -> None:
        _streams.pop(flow.id, None)
        _emit(f"[GW] websocket END (計{self.count}フレーム)")

    def websocket_message(self, flow) -> None:
        m = flow.websocket.messages[-1]
        self.count += 1
        raw = bytes(m.content) if isinstance(m.content, (bytes, bytearray)) else str(m.content).encode()

        if m.from_client:
            return

        if not HAVE_ZSTD:
            return
        try:
            dobj = _streams.get(flow.id)
            if dobj is None:
                dobj = _new_decompressor()
                _streams[flow.id] = dobj
            text = dobj.decompress(raw)
        except Exception as e:  # noqa: BLE001
            _emit(f"[GW] zstd decode失敗: {e}")
            return
        if not text:
            return
        try:
            obj = json.loads(text)
        except Exception:  # noqa: BLE001
            return

        t = obj.get("t")
        d = obj.get("d") or {}

        if t == "MESSAGE_CREATE":
            _cache_put(d.get("id"), (d.get("author") or {}).get("username"), d.get("content"), d.get("channel_id"))

        elif t == "MESSAGE_UPDATE":
            mid = d.get("id")
            new = d.get("content")
            prev = _cache.get(mid) or {}
            old = prev.get("content")
            author = (d.get("author") or {}).get("username") or prev.get("author")
            if old is not None and new is not None and old != new:
                line = f"EDIT   ch={d.get('channel_id')} id={mid} {author}: {old!r} -> {new!r}"
                _emit("[GW] " + line)
                _tslog(DELETED_PATH, line)
            if new is not None:
                _cache_put(mid, author, new, d.get("channel_id"))

        elif t == "MESSAGE_DELETE":
            mid = d.get("id")
            c = _cache.get(mid)
            line = (f"DELETE ch={d.get('channel_id')} id={mid} {c.get('author')}: {c.get('content')!r}"
                    if c else f"DELETE ch={d.get('channel_id')} id={mid} (本文不明=キャッシュ前)")
            _emit("[GW] " + line)
            _tslog(DELETED_PATH, line)

        elif t == "MESSAGE_DELETE_BULK":
            for mid in (d.get("ids") or []):
                c = _cache.get(mid)
                body = f"{c.get('author')}: {c.get('content')!r}" if c else "(本文不明)"
                line = f"DELETE-bulk ch={d.get('channel_id')} id={mid} {body}"
                _emit("[GW] " + line)
                _tslog(DELETED_PATH, line)

        elif t == "GUILD_CREATE":
            _on_guild(d)

        elif t == "VOICE_STATE_UPDATE":
            _on_voice(d)


addons = [GwMod()]
