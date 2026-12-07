#!/usr/bin/env python3
"""
Ultra-lightweight Pluto TV break/loop volume ducker (-50% during Pluto breaks).
Fixed Kodi JSON-RPC framing + exact Pluto TV OandO / ad_bumper / animation_dots markers.
"""
import json, re, socket, ssl, time, urllib.request

M3U_PATH = "/storage/.kodi/userdata/canais_brasil_ativos.m3u"
AD_MARKERS = (
    "pluto_tv_oando",
    "pluto_tv_o_and_o",
    "ad_bumper",
    "adbumper",
    "animation_dots",
    "bumper",
    "_ad/",
    "_ad%",
    "/ad/",
    "creative",
    "slate",
    "promo",
)

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

def load_pluto_map():
    pmap = {}
    try:
        lines = open(M3U_PATH, encoding="utf-8", errors="ignore").read().splitlines()
        for i, l in enumerate(lines):
            if l.startswith("#EXTINF:") and i + 1 < len(lines):
                u = lines[i + 1].strip()
                m = re.search(r"plu-([0-9a-f]{24})", u)
                if m:
                    name = l.rsplit(",", 1)[-1].strip().lower()
                    pmap[name] = (m.group(1), u)
    except Exception:
        pass
    return pmap

def kodi_rpc(method, params=None):
    s = socket.create_connection(("127.0.0.1", 9090), timeout=2)
    try:
        req = {"jsonrpc": "2.0", "id": 1, "method": method}
        if params is not None:
            req["params"] = params
        s.sendall(json.dumps(req).encode())
        buf = ""
        while True:
            c = s.recv(8192)
            if not c:
                break
            buf += c.decode("utf-8", "ignore")
            try:
                return json.loads(buf)
            except json.JSONDecodeError:
                continue
        return {}
    finally:
        s.close()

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
    # Check first 2 segments (closest to live playback position)
    return any(any(m in u for m in AD_MARKERS) for u in segs[:2])

def main():
    pluto_map = load_pluto_map()
    ducked = False
    saved_vol = None
    ducked_vol = None
    cached_cid = None
    cached_variant = None
    variant_ts = 0

    while True:
        time.sleep(5)
        try:
            players = kodi_rpc("Player.GetActivePlayers").get("result", [])
            vid = next((p["playerid"] for p in players if p.get("type") == "video"), None)
            if vid is None:
                if ducked and saved_vol is not None:
                    kodi_rpc("Application.SetVolume", {"volume": saved_vol})
                ducked, saved_vol, ducked_vol = False, None, None
                continue

            item = kodi_rpc("Player.GetItem", {"playerid": vid, "properties": ["channel"]}).get("result", {}).get("item", {})
            ch_name = (item.get("channel") or item.get("label") or "").strip().lower()
            entry = pluto_map.get(ch_name)

            if not entry:
                if ducked and saved_vol is not None:
                    kodi_rpc("Application.SetVolume", {"volume": saved_vol})
                ducked, saved_vol, ducked_vol = False, None, None
                continue

            cid, master_url = entry
            now = time.time()
            if cid != cached_cid or not cached_variant or (now - variant_ts) > 240:
                cached_variant = get_variant_url(master_url)
                cached_cid = cid
                variant_ts = now
            if not cached_variant:
                continue

            in_break = is_pluto_break(cached_variant)
            cur_vol = kodi_rpc("Application.GetProperties", {"properties": ["volume"]}).get("result", {}).get("volume")
            if cur_vol is None:
                continue

            if in_break and not ducked:
                saved_vol = int(cur_vol)
                ducked_vol = max(5, int(round(saved_vol * 0.5)))
                kodi_rpc("Application.SetVolume", {"volume": ducked_vol})
                ducked = True
            elif not in_break and ducked:
                if saved_vol is not None and abs(int(cur_vol) - int(ducked_vol or 0)) <= 5:
                    kodi_rpc("Application.SetVolume", {"volume": saved_vol})
                ducked, saved_vol, ducked_vol = False, None, None
        except Exception:
            cached_variant = None

if __name__ == "__main__":
    main()
