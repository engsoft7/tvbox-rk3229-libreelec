#!/usr/bin/env python3
import json, os, re, socket, subprocess, time

KODI_LOG = "/storage/.kodi/temp/kodi.log"
LAST_FILE = "/storage/.kodi/userdata/last_channel_id.txt"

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

def wait_for_internet(max_wait=30):
    for _ in range(max_wait):
        try:
            s = socket.create_connection(("1.1.1.1", 53), timeout=1.5)
            s.close()
            return True
        except Exception:
            time.sleep(1)
    return False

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

def auto_resume_last_channel(rpc):
    # Only auto-resume if nothing is playing yet and internet + PVR are ready
    if not wait_for_internet(30):
        return
    for _ in range(30):
        players = rpc.call("Player.GetActivePlayers").get("result", [])
        if players:
            return
        chans = rpc.call("PVR.GetChannels", {"channelgroupid": "alltv", "limits": {"start": 0, "end": 50}}).get("result", {}).get("channels", [])
        if chans:
            break
        time.sleep(1)
    else:
        return
    time.sleep(2)
    if rpc.call("Player.GetActivePlayers").get("result", []):
        return
    target_id = None
    if os.path.exists(LAST_FILE):
        try:
            saved = int(open(LAST_FILE).read().strip())
            all_ch = rpc.call("PVR.GetChannels", {"channelgroupid": "alltv"}).get("result", {}).get("channels", [])
            if any(c["channelid"] == saved for c in all_ch):
                target_id = saved
        except Exception:
            pass
    if target_id is None:
        target_id = chans[0]["channelid"]
    rpc.call("Player.Open", {"item": {"channelid": target_id}})

def check_log_health(last_size):
    """Detect huge PTS jump (>15s), VDEC close deadlock, or unexpected Pluto/HLS EOF."""
    try:
        sz = os.path.getsize(KODI_LOG)
        with open(KODI_LOG, "rb") as f:
            f.seek(max(0, sz - 6144))
            tail = f.read().decode("utf-8", "ignore")
        errs = [abs(float(x)) for x in re.findall(r"large audio sync error:\s*(-?[0-9.]+)", tail)]
        pts_frozen = (sz > last_size) and (sum(1 for e in errs if e > 15000.0) >= 4)
        # Check if Closing stream player 2 appeared without finished waiting
        close_pos = tail.rfind("Closing stream player 2")
        done_pos = tail.rfind("finished waiting")
        vdec_stuck = (close_pos >= 0 and close_pos > done_pos)
        # Check if player exited due to unexpected HLS/Pluto discontinuity EOF or demuxer error
        eof_markers = (
            "Process - eof reading from demuxer",
            "OpenDemuxStream - Error creating demuxer",
            "Codec id 27 require extradata",
            "Cannot initialize TS sample reader",
        )
        eof_crash = (sz > last_size) and any(m in tail for m in eof_markers)
        return sz, pts_frozen, vdec_stuck, eof_crash
    except Exception:
        return last_size, False, False, False

def main():
    time.sleep(5)
    boost_kodi()
    rpc = KodiRPC()
    auto_resume_last_channel(rpc)

    last_log_sz = os.path.getsize(KODI_LOG) if os.path.exists(KODI_LOG) else 0
    last_time_key = None
    stuck_ticks = 0
    vdec_stuck_ticks = 0
    last_recover = 0
    last_saved_cid = None
    was_playing_cid = None
    eof_reopen_times = []
    tick = 0

    while True:
        time.sleep(3)
        tick += 1

        try:
            last_log_sz, pts_frozen, vdec_stuck, eof_crash = check_log_health(last_log_sz)
            if vdec_stuck:
                vdec_stuck_ticks += 1
                if vdec_stuck_ticks >= 5 and (time.time() - last_recover) > 45:
                    # Hardware VDEC thread deadlocked on close -> cleanly restart Kodi
                    subprocess.run(["systemctl", "restart", "kodi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    vdec_stuck_ticks = 0
                    last_recover = time.time()
                    rpc.close()
                    time.sleep(10)
                    auto_resume_last_channel(rpc)
                    continue
            else:
                vdec_stuck_ticks = 0

            players = rpc.call("Player.GetActivePlayers").get("result", [])
            vid = next((p["playerid"] for p in players if p.get("type") == "video"), None)
            if vid is None:
                # Auto-reopen channel if playback ended unexpectedly from Pluto/HLS EOF or demuxer crash
                now_t = time.time()
                if was_playing_cid and eof_crash and (now_t - last_recover) > 12:
                    eof_reopen_times = [t for t in eof_reopen_times if (now_t - t) < 90]
                    if len(eof_reopen_times) < 3:
                        time.sleep(1.5)
                        rpc.call("Player.Open", {"item": {"channelid": was_playing_cid}})
                        eof_reopen_times.append(now_t)
                        last_recover = now_t
                        last_time_key, stuck_ticks = None, 0
                        continue
                was_playing_cid = None
                last_time_key, stuck_ticks = None, 0
            else:
                item = rpc.call("Player.GetItem", {"playerid": vid, "properties": ["channel"]}).get("result", {}).get("item", {})
                cid = item.get("id")
                if item.get("type") == "channel" and cid:
                    was_playing_cid = cid
                    if cid != last_saved_cid:
                        last_saved_cid = cid
                        open(LAST_FILE, "w").write(str(cid))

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

                if (stuck_ticks >= 5 or pts_frozen or eof_crash) and (time.time() - last_recover) > 15:
                    if item.get("type") == "channel" and cid:
                        rpc.call("Player.Stop", {"playerid": vid})
                        time.sleep(1.0)
                        rpc.call("Player.Open", {"item": {"channelid": cid}})
                        last_recover = time.time()
                        stuck_ticks = 0
                        last_time_key = None
        except Exception:
            rpc.close()

        if tick % 20 == 0:
            boost_kodi()
            if get_mem_avail_mb() < 75:
                try:
                    open("/proc/sys/vm/drop_caches", "w").write("1\n")
                except Exception:
                    pass

if __name__ == "__main__":
    main()
