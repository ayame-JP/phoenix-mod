"""
Phoenix Gateway MITM addon — message logger (anti-delete / edit-log) + VC monitor.
  anti-delete は本文に加えて「添付(画像/ファイル)」も対象:
    MESSAGE_CREATE で添付URLをキャッシュ → MESSAGE_DELETE 時に ~/phoenix-mod-logs/deleted-media/ へ保存。

reverse モードの upstream を実IPへ差し替え（/etc/hosts の 127.0.0.1 ループを断つ、SNIは維持）。
出力は ~/phoenix-mod-logs/（永続）。zstd は Python3.14+ 標準 compression.zstd 優先。
"""
import json
import logging
import os
import threading
import time
import urllib.request
from collections import OrderedDict

log = logging.getLogger("phoenix-gw")

GW_HOST = "gateway.discord.gg"
GW_IP = os.environ.get("GW_IP", "")
EVENTS_PATH = "/tmp/phoenix-gw-events.log"
LOGDIR = os.path.expanduser("~/phoenix-mod-logs")
os.makedirs(LOGDIR, exist_ok=True)
MEDIA_DIR = os.path.join(LOGDIR, "deleted-media")
os.makedirs(MEDIA_DIR, exist_ok=True)
DELETED_PATH = os.path.join(LOGDIR, "messagelog.txt")  # 削除/編集（永続）
VC_PATH = os.path.join(LOGDIR, "vc-activity.txt")      # VC出入り（永続）
SESSIONS_PATH = os.path.join(LOGDIR, "sessions.txt")   # 自分のログイン中クライアント(desktop/mobile/web/console)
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
_cache: "OrderedDict[str, dict]" = OrderedDict()  # msg_id -> {author, content, ch, atts}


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


def _cache_put(mid, author, content, ch, atts=None) -> None:
    if not mid:
        return
    _cache[mid] = {"author": author, "content": content, "ch": ch, "atts": atts or []}
    _cache.move_to_end(mid)
    while len(_cache) > CACHE_MAX:
        _cache.popitem(last=False)


def _save_media(mid, atts) -> None:
    """削除メッセージの添付をローカル保存（別スレッド、プロキシを止めない）。"""
    def _dl():
        for a in atts:
            url = a.get("url") or a.get("proxy_url")
            fn = (a.get("filename") or "file").replace("/", "_")
            if not url:
                continue
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                data = urllib.request.urlopen(req, timeout=12).read()
                path = os.path.join(MEDIA_DIR, f"{mid}_{fn}")
                with open(path, "wb") as f:
                    f.write(data)
                _emit(f"[GW] 削除メディア保存: {path} ({len(data)}B)")
            except Exception as e:  # noqa: BLE001
                _emit(f"[GW] メディアDL失敗 {fn}: {e}")
    threading.Thread(target=_dl, daemon=True).start()


def server_connect(data) -> None:
    try:
        host = (data.server.sni or (data.server.address[0] if data.server.address else "") or "")
        if GW_IP and "discord.gg" in host:
            port = data.server.address[1] if data.server.address else 443
            data.server.address = (GW_IP, port)
            data.server.sni = GW_HOST
    except Exception as e:  # noqa: BLE001
        _emit(f"server_connect override 失敗: {e}")


def _atts_of(d: dict) -> list:
    return [{"url": a.get("url"), "proxy_url": a.get("proxy_url"), "filename": a.get("filename")}
            for a in (d.get("attachments") or [])]


class GwMod:
    def __init__(self) -> None:
        self.count = 0
        _emit(f"=== logger loaded (zstd={_decmode or 'OFF'}, cache={len(_cache)}, media=on) ===")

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
            _cache_put(d.get("id"), (d.get("author") or {}).get("username"), d.get("content"),
                       d.get("channel_id"), _atts_of(d))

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
                _cache_put(mid, author, new, d.get("channel_id"), prev.get("atts") or _atts_of(d))

        elif t == "MESSAGE_DELETE":
            mid = d.get("id")
            c = _cache.get(mid)
            if c:
                line = f"DELETE ch={d.get('channel_id')} id={mid} {c.get('author')}: {c.get('content')!r}"
                atts = c.get("atts") or []
                if atts:
                    names = ", ".join(a.get("filename") or "?" for a in atts)
                    line += f"  [添付: {names}]"
                    for a in atts:
                        _tslog(DELETED_PATH, f"   media-url: {a.get('url')}")
                    _save_media(mid, atts)
            else:
                line = f"DELETE ch={d.get('channel_id')} id={mid} (本文不明=キャッシュ前)"
            _emit("[GW] " + line)
            _tslog(DELETED_PATH, line)

        elif t == "MESSAGE_DELETE_BULK":
            for mid in (d.get("ids") or []):
                c = _cache.get(mid)
                body = f"{c.get('author')}: {c.get('content')!r}" if c else "(本文不明)"
                line = f"DELETE-bulk ch={d.get('channel_id')} id={mid} {body}"
                if c and (c.get("atts")):
                    _save_media(mid, c["atts"])
                    line += f"  [添付{len(c['atts'])}]"
                _emit("[GW] " + line)
                _tslog(DELETED_PATH, line)

        elif t == "VOICE_STATE_UPDATE":
            uid = d.get("user_id")
            cid = d.get("channel_id")
            gid = d.get("guild_id")
            if cid:
                _tslog(VC_PATH, f"guild={gid} chan={cid} <- user {uid} (join/move)")
            else:
                _tslog(VC_PATH, f"guild={gid} <- user {uid} (left VC)")

        elif t == "READY":
            # 自分のアクティブセッション（どの端末/クライアントでログイン中か）
            sess = d.get("sessions") or []
            out = [f"あなたのアクティブセッション: {len(sess)}件  ({time.strftime('%Y-%m-%d %H:%M:%S')})"]
            for s in sess:
                if not isinstance(s, dict):
                    continue
                ci = s.get("client_info") or {}
                out.append(f"  - {ci.get('client') or '?'} / os={ci.get('os') or '?'}  status={s.get('status')}  v={ci.get('version')}")
            try:
                with open(SESSIONS_PATH, "w") as f:
                    f.write("\n".join(out) + "\n")
            except Exception:  # noqa: BLE001
                pass
            _emit(f"[GW] sessions {len(sess)}件 -> {SESSIONS_PATH}")


addons = [GwMod()]
