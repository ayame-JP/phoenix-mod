"""
Phoenix MITM mod — mitmproxy addon (REST layer)

  [NoTrack]      drop Discord telemetry endpoints (/science, /track, /metrics) with a local 204
  [localAvatars] replace avatar images client-side (your view only)

Run via:  zsh test-mitm.sh   (starts mitmproxy + system proxy + relaunches Discord PTB)
"""
import logging
import re
import time

from mitmproxy import http

log = logging.getLogger("phoenix-mod")

DISCORD_API_HOSTS = ("discord.com", "canary.discord.com", "ptb.discord.com")
CDN_HOSTS = ("cdn.discordapp.com", "media.discordapp.net")

# ========== config ==========
# [NoTrack] discord API paths containing any of these are short-circuited with 204 (never forwarded)
BLOCK_TELEMETRY = True
TELEMETRY_PATTERNS = ("/science", "/api/v9/track", "/api/v9/metrics")

# [localAvatars] user_id -> replacement image path
AVATAR_REPLACEMENTS: dict[str, str] = {
    # "123456789012345678": "./custom.png",
}
# replace every avatar (demo sledgehammer; None = off, use AVATAR_REPLACEMENTS for real use)
AVATAR_REPLACE_ALL: str | None = None

_AVATAR_RE = re.compile(r"/avatars/(\d+)/")


def _ts() -> str:
    return time.strftime("%H:%M:%S")


def _load(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read()
    except Exception as e:  # noqa: BLE001
        log.error(f"image load failed {path}: {e}")
        return None


class PhoenixMod:
    def __init__(self) -> None:
        self.api_hits = 0
        self.blocked = 0
        self.rewritten = 0

    def request(self, flow: http.HTTPFlow) -> None:
        host = flow.request.pretty_host
        path = flow.request.path

        if BLOCK_TELEMETRY and host in DISCORD_API_HOSTS and any(p in path for p in TELEMETRY_PATTERNS):
            flow.response = http.Response.make(204)
            self.blocked += 1
            log.warning(f"[{_ts()}] BLOCKED telemetry {host}{path.split('?')[0]} (x{self.blocked})")
            return

        if host in DISCORD_API_HOSTS and "/api/" in path:
            log.info(f"[{_ts()}] -> {flow.request.method} {host}{path.split('?')[0]}")

    def response(self, flow: http.HTTPFlow) -> None:
        host = flow.request.pretty_host
        path = flow.request.path

        if host in DISCORD_API_HOSTS and "/api/" in path:
            self.api_hits += 1
            n = len(flow.response.content or b"")
            log.info(f"[{_ts()}] <- {flow.response.status_code} {path.split('?')[0]} ({n}B) [OK #{self.api_hits}]")

        if host in CDN_HOSTS and "/avatars/" in path:
            m = _AVATAR_RE.search(path)
            uid = m.group(1) if m else "?"
            img_path = AVATAR_REPLACEMENTS.get(uid) or AVATAR_REPLACE_ALL
            if img_path:
                data = _load(img_path)
                if data:
                    flow.response.content = data
                    flow.response.headers["content-type"] = "image/png"
                    flow.response.headers.pop("content-disposition", None)
                    self.rewritten += 1
                    log.warning(f"[{_ts()}] *AVATAR REWROTE* uid={uid} -> {img_path} ({len(data)}B) (x{self.rewritten})")


addons = [PhoenixMod()]
