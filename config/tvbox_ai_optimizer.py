#!/usr/bin/env python3
import json, os, re, socket, subprocess, time

KODI_LOG = "/storage/.kodi/temp/kodi.log"

def boost_kodi():
    try:
        pid = subprocess.check_output(["pidof", "kodi.bin"], text=True).strip().split()[0]
        subprocess.run(["renice", "-n", "-5", "-p", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["ionice", "-c", "2", "-n", "0", "-p", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def get_mem_avail_mb():
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 500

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

def check_pts_freeze(last_size):
    """Detect Kodi ActiveAE huge PTS jump (>15000ms) that freezes Pluto TV streams."""
    try:
        sz = os.path.getsize(KODI_LOG)
        if sz <= last_size:
            return sz, False
        with open(KODI_LOG, "rb") as f:
            f.seek(max(0, sz - 4096))
            tail = f.read().decode("utf-8", "ignore")
        errs = [abs(float(x)) for x in re.findall(r"large audio sync error:\s*(-?[0-9.]+)", tail)]
        frozen = sum(1 for e in errs if e > 15000.0) >= 4
        return sz, frozen
    except Exception:
        return last_size, False

def main():
    time.sleep(10)
    boost_kodi()
    last_log_sz = os.path.getsize(KODI_LOG) if os.path.exists(KODI_LOG) else 0
    tick = 0
    last_recover = 0

    while True:
        time.sleep(8)
        tick += 1

        # Auto-recover frozen Pluto/HLS channel on huge PTS jump (>15s)
        last_log_sz, frozen = check_pts_freeze(last_log_sz)
        if frozen and (time.time() - last_recover) > 25:
            try:
                players = kodi_rpc("Player.GetActivePlayers").get("result", [])
                vid = next((p["playerid"] for p in players if p.get("type") == "video"), None)
                if vid is not None:
                    item = kodi_rpc("Player.GetItem", {"playerid": vid, "properties": ["channel"]}).get("result", {}).get("item", {})
                    cid = item.get("id")
                    kodi_rpc("Player.Stop", {"playerid": vid})
                    time.sleep(1.5)
                    if cid:
                        kodi_rpc("Player.Open", {"item": {"channelid": cid}})
                    last_recover = time.time()
            except Exception:
                pass

        # Every ~64s: maintain Kodi priority + emergency RAM guard
        if tick % 8 == 0:
            boost_kodi()
            if get_mem_avail_mb() < 75:
                try:
                    open("/proc/sys/vm/drop_caches", "w").write("1\n")
                except Exception:
                    pass

if __name__ == "__main__":
    main()
