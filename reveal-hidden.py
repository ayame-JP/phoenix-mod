#!/usr/bin/env python3
"""
Phoenix hidden-channel COUNTER.

Phoenix はチャンネル一覧を gateway で送らず、ローカルの cache.sqlite に JSON で保持する。
この DB を読み、「@everyone が VIEW_CHANNEL 拒否」= あなたが見れないチャンネルの "件数" を
サーバーごとに種類別で出す（MITM不要）。

重要な制約: Discord は閲覧不可チャンネルの "名前" をサーバー側で伏せて送る（クライアントには
"___hidden___" として届く）。よって本スクリプトは件数・種類のみを報告し、名前は出さない
（新 Discord バックエンドでは名前取得は不可能＝Vencord 系でも同じ）。
キャッシュ済みギルド（＝一度開いたサーバー）のみ対象。判定は @everyone 拒否ヒューリスティック。
"""
import glob
import json
import os
import sqlite3
import sys

VIEW_CHANNEL = 1 << 10
TYPES = {0: "text", 2: "voice", 4: "category", 5: "news", 13: "stage", 15: "forum"}

dbs = glob.glob(os.path.expanduser("~/Library/Application Support/discord*/phoenix/store/*/cache.sqlite"))
if not dbs:
    print("cache.sqlite が見つからない（Phoenixでサーバーを開くと生成される）")
    sys.exit(1)

gname: dict[str, str] = {}
counts: dict[str, dict] = {}  # gid -> {type: count}（複数キャッシュは多い方を採用）

for db in dbs:
    con = sqlite3.connect(f"file:{db}?immutable=1", uri=True)
    for (v,) in con.execute("SELECT v FROM guilds"):
        try:
            p = json.loads(v).get("properties") or {}
            if p.get("name"):
                gname[str(p.get("id"))] = p["name"]
        except Exception:
            pass
    local: dict[str, dict] = {}
    for (v,) in con.execute("SELECT v FROM channels"):
        try:
            c = json.loads(v)
        except Exception:
            continue
        gid = str(c.get("guild_id") or "")
        if not gid or gid == "None":
            continue
        for ow in (c.get("permission_overwrites") or []):
            try:
                if str(ow.get("id")) == gid and (int(ow.get("deny", "0")) & VIEW_CHANNEL):
                    ty = TYPES.get(c.get("type"), str(c.get("type")))
                    local.setdefault(gid, {})
                    local[gid][ty] = local[gid].get(ty, 0) + 1
                    break
            except Exception:
                pass
    con.close()
    for gid, by in local.items():
        dst = counts.setdefault(gid, {})
        for ty, n in by.items():
            dst[ty] = max(dst.get(ty, 0), n)  # より完全なキャッシュを採用

for gid, by in sorted(counts.items(), key=lambda kv: -sum(kv[1].values())):
    total = sum(by.values())
    brk = ", ".join(f"{k}:{v}" for k, v in sorted(by.items()))
    print(f"{gname.get(gid) or gid} — 見れないチャンネル {total}件 ({brk})")

if not counts:
    print("(キャッシュ済みギルドに閲覧不可チャンネルは見つからず)")
print("\n※ 名前は Discord がサーバー側で伏せる(___hidden___)ため、件数・種類のみ。")
