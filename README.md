# phoenix-mod

A local **MITM-based modding toolkit for Discord "Phoenix"** — Discord's new desktop client rebuilt in **Rust + GPUI** (no Electron; Nitro early access as of Dec 2026).

Because Phoenix is a native Rust client, the entire **Vencord / BetterDiscord** ecosystem (which injects JavaScript into Electron/Chromium) **does not work** — there is no web renderer to inject into. This project mods Phoenix at the **network layer** via a local HTTPS / WebSocket man-in-the-middle, so it needs **zero binary patching**.

> Research / educational. macOS only. You run it against your own machine and your own account. Read **Responsible use** below.

## Features
- **NoTrack** — drops Discord telemetry (`/api/v9/science`, `/track`, `/metrics`) locally.
- **localAvatars** — replace avatars client-side (your view only).
- **Gateway logger** — decrypts the gateway WebSocket and records **deleted** (anti-delete) and **edited** messages, including **deleted attachments/images** (downloaded to `~/phoenix-mod-logs/deleted-media/`, so they survive even after the message is gone).
- **VC monitor** — logs who joins/leaves/moves between voice channels (user/channel IDs).
- **Session lister** — on connect, records which clients your account is logged in from (`desktop` / `mobile` / `web` / `embedded`=console + OS) to `~/phoenix-mod-logs/sessions.txt`.
- **Hidden-channel counter** (`reveal-hidden.py`) — counts the channels you can't view, per server, from the client's local cache. Note: the new Discord backend redacts hidden channel *names* server-side (they arrive as `___hidden___`), so this reports counts/types only — names are not recoverable (same limit applies to Vencord-style tools on this backend).

## How it works (the interesting part)
Phoenix's `Contents/MacOS/Discord` is a statically-linked **Rust** binary (the `libdiscord` core) with a **GPUI**-rendered UI, plus a bundled **CEF** for embedded web (activities). The main chat UI is native, so there's no JS runtime to hook — hence the network-layer approach.

From static analysis of the binary:

| Layer | Finding | Consequence |
|---|---|---|
| TLS | `rustls` + **`rustls-platform-verifier`** | Trusts the **macOS keychain** → trust your own CA, no pinning observed, no patching |
| REST (`discord.com`) | `reqwest`, honors **macOS system proxy** (ignores `HTTPS_PROXY` env) | Point the system proxy at mitmproxy → read/rewrite REST |
| Gateway (`gateway.discord.gg`) | `tokio-tungstenite`, does **not** use the system proxy | Intercept via `/etc/hosts` → `127.0.0.1` + mitmproxy **reverse** mode |
| Gateway compression | **`zstd-stream`** | mitmproxy's Python had no `zstandard`, but it's Python 3.15 → decode with stdlib **`compression.zstd`** (3.14+) |

Two details that make the gateway work:
- **Loop break:** with `gateway.discord.gg` pointed at `127.0.0.1`, the addon's `server_connect` hook rewrites the upstream address to the real gateway IP while keeping the SNI, so mitmproxy doesn't connect to itself.
- **Logger model:** cache `MESSAGE_CREATE` (`id → content`); on `MESSAGE_DELETE` (which only carries the id) look it up; diff `MESSAGE_UPDATE` against the cache for edit logs. Same idea as Vencord's MessageLogger.

## Requirements
- macOS
- [mitmproxy](https://mitmproxy.org/) 12+ (`brew install mitmproxy`) — ships Python 3.14+ (needed for `compression.zstd`)
- Discord Nitro (Phoenix is Nitro early access right now)

## Setup
1. Generate and trust the mitmproxy CA for SSL in your **login** keychain (no sudo):
   ```sh
   mitmdump   # run once to create ~/.mitmproxy, then Ctrl-C
   security add-trusted-cert -r trustRoot -p ssl \
     -k ~/Library/Keychains/login.keychain-db \
     ~/.mitmproxy/mitmproxy-ca-cert.pem
   ```
2. **REST mods** (NoTrack / localAvatars) — edit `addon.py` config, then:
   ```sh
   zsh test-mitm.sh          # proxy on → relaunch Discord PTB → proxy auto-off
   ```
3. **Gateway logger** (anti-delete / edit log):
   ```sh
   sudo zsh gw-on.sh         # Ctrl-C restores /etc/hosts automatically
   ```
   Persistent output lands in `~/phoenix-mod-logs/`: `messagelog.txt` (deleted/edited) and `vc-activity.txt`. For hidden-channel counts, run `python3 reveal-hidden.py`.

The scripts target the **Discord PTB** release channel so your main client stays untouched.

## Files
- `addon.py` — REST addon (NoTrack + localAvatars)
- `gw_addon.py` — gateway addon (zstd decode + message logger)
- `test-mitm.sh` — REST test runner (system proxy on/off + relaunch)
- `gw-on.sh` — gateway interceptor (sudo; trap-restores `/etc/hosts`)
- `run-proxy.sh`, `launch-phoenix-ptb.sh` — helpers

## Responsible use
- The gateway logger records messages from **other people** in channels you can see. Only use with consent / for your own research. Publishing other users' messages may be unlawful where you live and breaks Discord's Terms of Service.
- Running this associates interception with your own account; account action is possible.
- **Never commit secrets:** your CA private key (`~/.mitmproxy`), `/etc/hosts`, tokens, and the capture logs are all in `.gitignore` — keep them there.

## License
MIT — no warranty, use at your own risk.
