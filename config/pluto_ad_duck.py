#!/usr/bin/env python3
import json, re, socket, ssl, time, urllib.request

M3U_PATH = "/storage/.kodi/userdata/canais_brasil_ativos.m3u"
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

class KodiRPC:
    def __init__(self):
        self.s = None
        self.rid = 1

    def close(self):
        if self.s:
            try: self.s.close()
            except Exception: pass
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
    return bool(segs) and any(any(m in u for m in AD_MARKERS) for u in segs[:2])

def main():
    pluto_map = load_pluto_map()
    rpc = KodiRPC()
    ducked, saved_vol, ducked_vol = False, None, None
    cached_cid, cached_variant, variant_ts = None, None, 0

    while True:
        time.sleep(5)
        try:
            players = rpc.call("Player.GetActivePlayers").get("result", [])
            vid = next((p["playerid"] for p in players if p.get("type") == "video"), None)
            if vid is None:
                if ducked and saved_vol is not None:
                    rpc.call("Application.SetVolume", {"volume": saved_vol})
                ducked, saved_vol, ducked_vol = False, None, None
                continue

            item = rpc.call("Player.GetItem", {"playerid": vid, "properties": ["channel"]}).get("result", {}).get("item", {})
            ch_name = (item.get("channel") or item.get("label") or "").strip().lower()
            entry = pluto_map.get(ch_name)
            if not entry:
                if ducked and saved_vol is not None:
                    rpc.call("Application.SetVolume", {"volume": saved_vol})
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
            cur_vol = rpc.call("Application.GetProperties", {"properties": ["volume"]}).get("result", {}).get("volume")
            if cur_vol is None:
                continue

            if in_break and not ducked:
                saved_vol = int(cur_vol)
                ducked_vol = max(5, int(round(saved_vol * 0.7)))
                rpc.call("Application.SetVolume", {"volume": ducked_vol})
                ducked = True
            elif not in_break and ducked:
                if saved_vol is not None and abs(int(cur_vol) - int(ducked_vol or 0)) <= 5:
                    rpc.call("Application.SetVolume", {"volume": saved_vol})
                ducked, saved_vol, ducked_vol = False, None, None
        except Exception:
            cached_variant = None
            rpc.close()

if __name__ == "__main__":
    main()
