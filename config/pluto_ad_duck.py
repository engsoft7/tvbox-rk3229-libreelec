#!/usr/bin/env python3
"""
Smart Per-Channel Volume Leveler + Pluto TV Ad-Break Volume Ducking (v2)
- Learns and remembers your preferred volume per channel automatically
  (/storage/.cache/channel_vol_memory.json)
- Applies balanced defaults: Pluto TV = 100% (quieter streams), Open TV = 85% (louder streams)
- During Pluto TV commercial breaks/bumpers, ducks volume by 30% and restores automatically
"""

import json
import os
import re
import socket
import ssl
import time
import urllib.request

M3U_PATH = "/storage/.kodi/userdata/canais_brasil_ativos.m3u"
VOL_MEM_PATH = "/storage/.cache/channel_vol_memory.json"

DEFAULT_PLUTO_VOL = 100
DEFAULT_OPEN_VOL = 85
AD_DUCK_FACTOR = 0.70  # -30% during Pluto TV commercials

AD_MARKERS = (
    "pluto_tv_oando", "pluto_tv_o_and_o", "ad_bumper", "adbumper",
    "animation_dots", "bumper", "_ad/", "_ad%", "/ad/", "creative", "slate", "promo",
)

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE


def load_pluto_map():
    pmap = {}
    try:
        lines = open(M3U_PATH, encoding="utf-8", errors="ignore").read().splitlines()
        for i, l in enumerate(lines):
            if l.startswith("#EXTINF:"):
                j = i + 1
                while j < len(lines) and not lines[j].strip().startswith("http"):
                    j += 1
                if j < len(lines):
                    u = lines[j].strip()
                    m = re.search(r"plu-([0-9a-f]{24})", u)
                    if m:
                        pmap[l.rsplit(",", 1)[-1].strip().lower()] = (m.group(1), u)
    except Exception:
        pass
    return pmap


def load_vol_memory():
    if os.path.exists(VOL_MEM_PATH):
        try:
            with open(VOL_MEM_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_vol_memory(mem):
    try:
        os.makedirs(os.path.dirname(VOL_MEM_PATH), exist_ok=True)
        tmp = VOL_MEM_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(mem, f, indent=2, ensure_ascii=False)
        os.replace(tmp, VOL_MEM_PATH)
    except Exception:
        pass


class KodiRPC:
    def __init__(self):
        self.s = None
        self.rid = 1

    def close(self):
        if self.s:
            try:
                self.s.close()
            except Exception:
                pass
            self.s = None

    def call(self, method, params=None):
        for _ in range(2):
            try:
                if self.s is None:
                    self.s = socket.create_connection(("127.0.0.1", 9090), timeout=2.5)
                self.rid += 1
                req = {"jsonrpc": "2.0", "id": self.rid, "method": method}
                if params is not None:
                    req["params"] = params
                self.s.sendall(json.dumps(req).encode())
                dec = json.JSONDecoder()
                buf = ""
                end_t = time.time() + 2.5
                while time.time() < end_t:
                    c = self.s.recv(8192)
                    if not c:
                        raise ConnectionError("closed")
                    buf += c.decode("utf-8", "ignore")
                    idx = 0
                    while idx < len(buf):
                        while idx < len(buf) and buf[idx].isspace():
                            idx += 1
                        if idx >= len(buf):
                            break
                        try:
                            obj, end = dec.raw_decode(buf, idx)
                            idx = end
                            if obj.get("id") == self.rid:
                                return obj
                        except json.JSONDecodeError:
                            break
                    buf = buf[idx:]
            except Exception:
                self.close()
        return {}


def get_variant_url(master_url):
    req = urllib.request.Request(master_url, headers={"User-Agent": "Kodi/21.0"})
    with urllib.request.urlopen(req, timeout=4, context=ctx) as r:
        final_u = r.geturl()
        body = r.read(16384).decode("utf-8", "ignore")
    for l in body.splitlines():
        l = l.strip()
        if l and not l.startswith("#"):
            return l if l.startswith("http") else (final_u.rsplit("/", 1)[0] + "/" + l)
    return None


def is_pluto_break(variant_url):
    req = urllib.request.Request(variant_url, headers={"User-Agent": "Kodi/21.0"})
    with urllib.request.urlopen(req, timeout=4, context=ctx) as r:
        media = r.read(16384).decode("utf-8", "ignore")
    segs = [l.strip().lower() for l in media.splitlines() if l.strip() and not l.startswith("#")]
    if not segs:
        return False
    # Check last 6 segments (~24-30s) to bridge across third-party ad segments inside a break
    tail = segs[-6:]
    hits = sum(1 for s in tail if any(m in s for m in AD_MARKERS))
    return hits >= 1


def main():
    time.sleep(8)
    rpc = KodiRPC()
    pmap = load_pluto_map()
    vol_mem = load_vol_memory()
    last_m3u_mtime = os.path.getmtime(M3U_PATH) if os.path.exists(M3U_PATH) else 0

    cur_chan_key = None
    cur_pluto_id = None
    variant_url = None
    ducked = False
    clear_streak = 0  # Consecutive clean checks required before restoring volume (anti-bounce)
    saved_vol = None
    last_applied_vol = None
    last_ad_check = 0.0

    while True:
        time.sleep(2.0)
        try:
            if os.path.exists(M3U_PATH):
                mt = os.path.getmtime(M3U_PATH)
                if mt != last_m3u_mtime:
                    pmap = load_pluto_map()
                    last_m3u_mtime = mt

            players = rpc.call("Player.GetActivePlayers").get("result", [])
            vid = next((p["playerid"] for p in players if p.get("type") == "video"), None)
            if vid is None:
                if ducked and saved_vol is not None:
                    rpc.call("Application.SetVolume", {"volume": saved_vol})
                    ducked = False
                    saved_vol = None
                cur_chan_key = None
                cur_pluto_id = None
                variant_url = None
                last_applied_vol = None
                continue

            item = rpc.call("Player.GetItem", {"playerid": vid, "properties": ["channel"]}).get("result", {}).get("item", {})
            if item.get("type") != "channel":
                continue

            cname = (item.get("channel") or item.get("label") or "").strip().lower()
            if not cname:
                continue

            is_pluto = cname in pmap

            # 1. Channel switched -> apply memorized or balanced default volume for this channel
            if cname != cur_chan_key:
                cur_chan_key = cname
                if ducked:
                    ducked = False
                    saved_vol = None
                target_vol = vol_mem.get(cname, DEFAULT_PLUTO_VOL if is_pluto else DEFAULT_OPEN_VOL)
                target_vol = max(10, min(100, int(target_vol)))
                rpc.call("Application.SetVolume", {"volume": target_vol})
                last_applied_vol = target_vol
                if is_pluto:
                    cur_pluto_id, master_u = pmap[cname]
                    try:
                        variant_url = get_variant_url(master_u)
                    except Exception:
                        variant_url = None
                else:
                    cur_pluto_id = None
                    variant_url = None
                last_ad_check = 0.0
                continue

            # 2. Learn user's manual volume adjustments (when NOT ducked in an ad)
            if not ducked:
                cur_vol = rpc.call("Application.GetProperties", {"properties": ["volume"]}).get("result", {}).get("volume")
                if isinstance(cur_vol, int) and last_applied_vol is not None and cur_vol != last_applied_vol:
                    vol_mem[cname] = cur_vol
                    save_vol_memory(vol_mem)
                    last_applied_vol = cur_vol

            # 3. Pluto TV commercial break ducking (-30%) with 15s hysteresis (anti-bounce)
            if is_pluto and variant_url and (time.time() - last_ad_check) >= 5.0:
                last_ad_check = time.time()
                try:
                    in_ad = is_pluto_break(variant_url)
                except Exception:
                    try:
                        variant_url = get_variant_url(pmap[cname][1])
                    except Exception:
                        variant_url = None
                    in_ad = False

                if in_ad:
                    clear_streak = 0
                    if not ducked:
                        cur_vol = rpc.call("Application.GetProperties", {"properties": ["volume"]}).get("result", {}).get("volume", DEFAULT_PLUTO_VOL)
                        saved_vol = cur_vol
                        duck_vol = max(10, int(round(cur_vol * AD_DUCK_FACTOR)))
                        rpc.call("Application.SetVolume", {"volume": duck_vol})
                        ducked = True
                elif ducked:
                    # Wait 3 consecutive clean checks (~15s) to match ISA buffer & prevent ping-pong
                    clear_streak += 1
                    if clear_streak >= 3:
                        restore_v = saved_vol if saved_vol is not None else vol_mem.get(cname, DEFAULT_PLUTO_VOL)
                        rpc.call("Application.SetVolume", {"volume": restore_v})
                        last_applied_vol = restore_v
                        ducked = False
                        clear_streak = 0
                        saved_vol = None
        except Exception:
            rpc.close()


if __name__ == "__main__":
    main()
