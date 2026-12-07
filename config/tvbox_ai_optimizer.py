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

def check_pts_freeze(last_size):
    try:
        sz = os.path.getsize(KODI_LOG)
        if sz <= last_size:
            return sz, False
        with open(KODI_LOG, "rb") as f:
            f.seek(max(0, sz - 4096))
            tail = f.read().decode("utf-8", "ignore")
        errs = [abs(float(x)) for x in re.findall(r"large audio sync error:\s*(-?[0-9.]+)", tail)]
        return sz, (sum(1 for e in errs if e > 15000.0) >= 4)
    except Exception:
        return last_size, False

def main():
    time.sleep(10)
    boost_kodi()
    rpc = KodiRPC()
    last_log_sz = os.path.getsize(KODI_LOG) if os.path.exists(KODI_LOG) else 0
    last_time_key = None
    stuck_ticks = 0
    last_recover = 0
    tick = 0

    while True:
        time.sleep(8)
        tick += 1

        try:
            players = rpc.call("Player.GetActivePlayers").get("result", [])
            vid = next((p["playerid"] for p in players if p.get("type") == "video"), None)
            if vid is None:
                last_time_key, stuck_ticks = None, 0
            else:
                props = rpc.call("Player.GetProperties", {"playerid": vid, "properties": ["time", "speed"]}).get("result", {})
                speed = props.get("speed", 0)
                t = props.get("time") or {}
                t_key = (t.get("hours"), t.get("minutes"), t.get("seconds"))
                if speed == 1:
                    if t_key == last_time_key:
                        stuck_ticks += 1
                    else:
                        last_time_key = t_key
                        stuck_ticks = 0
                else:
                    last_time_key, stuck_ticks = None, 0

                last_log_sz, pts_frozen = check_pts_freeze(last_log_sz)
                # Trigger recovery if stream is frozen (clock stuck >=16s OR huge PTS jump)
                if (stuck_ticks >= 2 or pts_frozen) and (time.time() - last_recover) > 25:
                    item = rpc.call("Player.GetItem", {"playerid": vid, "properties": ["channel"]}).get("result", {}).get("item", {})
                    cid = item.get("id")
                    if item.get("type") == "channel" and cid:
                        rpc.call("Player.Stop", {"playerid": vid})
                        time.sleep(1.5)
                        rpc.call("Player.Open", {"item": {"channelid": cid}})
                        last_recover = time.time()
                        stuck_ticks = 0
                        last_time_key = None
        except Exception:
            rpc.close()

        if tick % 8 == 0:
            boost_kodi()
            if get_mem_avail_mb() < 75:
                try:
                    open("/proc/sys/vm/drop_caches", "w").write("1\n")
                except Exception:
                    pass

if __name__ == "__main__":
    main()
