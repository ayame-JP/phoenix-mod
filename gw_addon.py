"""
Phoenix Gateway MITM addon (phase2) — メッセージロガー / anti-delete / edit-log

- reverse モードの upstream を実IPへ差し替え（/etc/hosts の 127.0.0.1 ループを断つ、SNIは維持）
- Gateway WebSocket(zstd-stream) を復号し、
    MESSAGE_CREATE → id→本文をキャッシュ
    MESSAGE_UPDATE → キャッシュと比較して「編集前→後」を記録
    MESSAGE_DELETE → キャッシュから本文を復元（anti-delete）
  復元した削除/編集は /tmp/phoenix-deleted.log に、全フローは /tmp/phoenix-gw-events.log に出力。
zstd は Python3.14+ 標準 compression.zstd を優先、無ければ zstandard。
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
DELETED_PATH = os.path.join(LOGDIR, "messagelog.txt")  # 永続（再起動でも消えない）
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


def _open(path):
    try:
        return open(path, "a", buffering=1)
    except Exception:  # noqa: BLE001
        return None


_EVENTS = _open(EVENTS_PATH)
_DELLOG = _open(DELETED_PATH)
_streams: dict[str, object] = {}
_cache: "OrderedDict[str, dict]" = OrderedDict()  # msg_id -> {author, content, ch}


def _emit(line: str) -> None:
    msg = f"[{time.strftime('%H:%M:%S')}] {line}"
    log.warning(msg)
    if _EVENTS is not None:
        try:
            _EVENTS.write(msg + "\n")
            _EVENTS.flush()
        except Exception:  # noqa: BLE001
            pass


def _dellog(line: str) -> None:
    if _DELLOG is not None:
        try:
            _DELLOG.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}\n")
            _DELLOG.flush()
        except Exception:  # noqa: BLE001
            pass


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


class GwMod:
    def __init__(self) -> None:
        self.count = 0
        _emit(f"=== logger loaded (zstd={_decmode or 'OFF'}, cache={len(_cache)}) ===")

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
            return  # C->S（identify/heartbeat等）はロガーでは無視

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
            mid = d.get("id")
            author = (d.get("author") or {}).get("username")
            _cache_put(mid, author, d.get("content"), d.get("channel_id"))

        elif t == "MESSAGE_UPDATE":
            mid = d.get("id")
            new = d.get("content")
            prev = _cache.get(mid) or {}
            old = prev.get("content")
            author = (d.get("author") or {}).get("username") or prev.get("author")
            if old is not None and new is not None and old != new:
                line = f"EDIT   ch={d.get('channel_id')} id={mid} {author}: {old!r} -> {new!r}"
                _emit("[GW] " + line)
                _dellog(line)
            if new is not None:
                _cache_put(mid, author, new, d.get("channel_id"))

        elif t == "MESSAGE_DELETE":
            mid = d.get("id")
            c = _cache.get(mid)
            if c:
                line = f"DELETE ch={d.get('channel_id')} id={mid} {c.get('author')}: {c.get('content')!r}"
            else:
                line = f"DELETE ch={d.get('channel_id')} id={mid} (本文不明=キャッシュ前)"
            _emit("[GW] " + line)
            _dellog(line)

        elif t == "MESSAGE_DELETE_BULK":
            for mid in (d.get("ids") or []):
                c = _cache.get(mid)
                body = f"{c.get('author')}: {c.get('content')!r}" if c else "(本文不明)"
                line = f"DELETE-bulk ch={d.get('channel_id')} id={mid} {body}"
                _emit("[GW] " + line)
                _dellog(line)


addons = [GwMod()]
