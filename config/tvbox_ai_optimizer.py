#!/usr/bin/env python3
"""
TV Box RK3229 Autonomous Sentinel & Self-Healing AI Engine (v3)
Monitors Kodi + Linux hardware in real time (byte-accurate log stream + JSON-RPC) and fixes:
  1. Post-NTP EPG Guard: detects no-RTC 2025 boot OR corrupt future timestamps in Epg16.db
     and auto-recovers 100% EPG coverage without delaying fast boot
  2. Pluto TV / HLS discontinuity video death (Codec id 27 extradata / TS reader) -> instant reload
  3. Unexpected EOF / demuxer errors -> automatic reopen (never fights user Stop/Back)
  4. Audio/Video render stalls & ActiveAE PTS jumps -> instant stream reset
  5. Frozen playback clock (>=15s, only on streams whose clock actually ticks) -> reload
  6. Hardware VDEC close deadlock (Closing stream player 2) -> clean Kodi restart + resume
  7. Repeated dead-channel failures (3x in 90s) -> triggers auto_heal_channels.py --now
  8. Smart Thermal Governor: caps CPU at 1008 MHz if >=86C, restores 1200 MHz when <76C
  9. Watchdog for pluto-ad-duck.service, RAM page-cache relief, Kodi priority & Wi-Fi power_save off
"""

import json
import os
import re
import socket
import sqlite3
import subprocess
import time
from datetime import datetime, timedelta

KODI_LOG = "/storage/.kodi/temp/kodi.log"
EPG_DB = "/storage/.kodi/userdata/Database/Epg16.db"
LAST_FILE = "/storage/.cache/last_channel_id.txt"
SENTINEL_LOG = "/storage/.cache/tvbox_sentinel.log"
HEALER_SCRIPT = "/storage/.config/auto_heal_channels.py"
CPU_MAX_FREQ = "/sys/devices/system/cpu/cpu0/cpufreq/scaling_max_freq"

POLL_INTERVAL = 3.0


def slog(msg):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    try:
        os.makedirs(os.path.dirname(SENTINEL_LOG), exist_ok=True)
        lines = []
        if os.path.exists(SENTINEL_LOG):
            with open(SENTINEL_LOG, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.read().splitlines()[-299:]
        lines.append(line)
        with open(SENTINEL_LOG, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def boost_kodi():
    try:
        pid = subprocess.check_output(["pidof", "kodi.bin"], text=True).strip().split()[0]
        subprocess.run(["renice", "-n", "-5", "-p", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(["ionice", "-c", "2", "-n", "0", "-p", pid], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def ensure_wifi_perf():
    try:
        subprocess.run(["iw", "dev", "wlan0", "set", "power_save", "off"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def ensure_ad_duck_alive():
    try:
        res = subprocess.run(["systemctl", "is-active", "pluto-ad-duck.service"], capture_output=True, text=True)
        if res.stdout.strip() != "active":
            slog("Watchdog: pluto-ad-duck.service inativo -> reiniciando")
            subprocess.run(["systemctl", "restart", "pluto-ad-duck.service"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def get_mem_avail_mb():
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 500


def get_cpu_temp_c():
    try:
        with open("/sys/class/thermal/thermal_zone0/temp", "r", encoding="utf-8") as f:
            return int(f.read().strip()) // 1000
    except Exception:
        return 0


def set_cpu_max_freq(khz):
    try:
        with open(CPU_MAX_FREQ, "w", encoding="utf-8") as f:
            f.write(f"{khz}\n")
    except Exception:
        pass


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


class LogStreamWatcher:
    """Reads only newly appended bytes from kodi.log so old errors never re-trigger."""

    def __init__(self, path):
        self.path = path
        self.pos = os.path.getsize(path) if os.path.exists(path) else 0
        self.vdec_closing = False

    def read_events(self):
        events = {
            "codec_death": False,
            "eof_crash": False,
            "pts_jump": False,
            "render_stall": False,
            "vdec_stuck": False,
        }
        try:
            if not os.path.exists(self.path):
                self.pos = 0
                return events
            sz = os.path.getsize(self.path)
            if sz < self.pos:
                self.pos = 0
                self.vdec_closing = False
            if sz == self.pos:
                events["vdec_stuck"] = self.vdec_closing
                return events

            with open(self.path, "rb") as f:
                f.seek(self.pos)
                raw = f.read(min(sz - self.pos, 65536))
            self.pos = sz
            chunk = raw.decode("utf-8", "ignore")

            c_pos = chunk.rfind("Closing stream player 2")
            d_pos = chunk.rfind("finished waiting")
            if c_pos >= 0 and c_pos > d_pos:
                self.vdec_closing = True
            elif d_pos >= 0:
                self.vdec_closing = False
            events["vdec_stuck"] = self.vdec_closing

            if (
                "Codec id 27 require extradata" in chunk
                or "Cannot initialize TS sample reader" in chunk
            ):
                events["codec_death"] = True

            if (
                "Process - eof reading from demuxer" in chunk
                or "OpenDemuxStream - Error creating demuxer" in chunk
                or "Download failed, HTTP error" in chunk
            ):
                events["eof_crash"] = True

            errs = [abs(float(x)) for x in re.findall(r"large audio sync error:\s*(-?[0-9.]+)", chunk)]
            if sum(1 for e in errs if e > 10000.0) >= 3:
                events["pts_jump"] = True

            stall_hits = (
                chunk.count("AddPacketsRenderer - timeout")
                + chunk.count("OutputPicture - timeout waiting for buffer")
            )
            if stall_hits >= 4:
                events["render_stall"] = True
        except Exception:
            pass
        return events


def sanitize_future_epg_scan():
    """Remove any corrupt future timestamps (> tomorrow) from Epg16.db lastepgscan."""
    try:
        if not os.path.exists(EPG_DB):
            return 0
        cutoff = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        con = sqlite3.connect(EPG_DB, timeout=5)
        n = con.execute("DELETE FROM lastepgscan WHERE sLastScan > ?", (cutoff,)).rowcount
        if n > 0:
            con.commit()
        con.close()
        if n > 0:
            slog(f"EPG Guard: limpos {n} registros futuros corrompidos em lastepgscan")
        return n
    except Exception:
        return 0


def ensure_epg_after_ntp(rpc):
    """Ensure EPG is populated once NTP clock syncs (fixes no-RTC 2025 boot & corrupt scan dates)."""
    for _ in range(25):
        if datetime.now().year >= 2026:
            break
        time.sleep(1)
    if datetime.now().year < 2026:
        return
    try:
        cleaned = sanitize_future_epg_scan()
        chans = rpc.call("PVR.GetChannels", {"channelgroupid": "alltv", "properties": ["broadcastnow"]}).get("result", {}).get("channels", [])
        if not chans:
            return
        with_epg = sum(1 for c in chans[:30] if c.get("broadcastnow", {}).get("title"))
        if with_epg < 5 or cleaned > 0:
            slog(f"EPG Guard: grade vazia ({with_epg}/30) apos NTP -> recarregando pvr.iptvsimple")
            rpc.call("Addons.SetAddonEnabled", {"addonid": "pvr.iptvsimple", "enabled": False})
            time.sleep(1.5)
            rpc.call("Addons.SetAddonEnabled", {"addonid": "pvr.iptvsimple", "enabled": True})
            time.sleep(4.0)
    except Exception:
        pass


def auto_resume_last_channel(rpc):
    if not wait_for_internet(30):
        return
    ensure_epg_after_ntp(rpc)
    chans = []
    for _ in range(30):
        chans = rpc.call("PVR.GetChannels", {"channelgroupid": "alltv"}).get("result", {}).get("channels", [])
        if chans:
            break
        time.sleep(1.5)
    if not chans:
        return
    if rpc.call("Player.GetActivePlayers").get("result", []):
        return
    target_id = None
    if os.path.exists(LAST_FILE):
        try:
            saved = int(open(LAST_FILE, "r", encoding="utf-8").read().strip())
            if any(c["channelid"] == saved for c in chans):
                target_id = saved
        except Exception:
            pass
    if target_id is None:
        target_id = chans[0]["channelid"]
    slog(f"Auto-resume: abrindo canal {target_id}")
    rpc.call("Player.Open", {"item": {"channelid": target_id}})


def trigger_channel_healer():
    if os.path.exists(HEALER_SCRIPT):
        try:
            slog("Canal falhando repetidamente -> disparando auto_heal_channels.py --now")
            subprocess.Popen(
                ["/usr/bin/python3", HEALER_SCRIPT, "--now"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass


def main():
    time.sleep(5)
    boost_kodi()
    ensure_wifi_perf()
    rpc = KodiRPC()
    slog("=== Sentinel v3 (IA Autonoma) iniciado ===")
    auto_resume_last_channel(rpc)

    watcher = LogStreamWatcher(KODI_LOG)
    last_time_key = None
    clock_ever_moved = False
    stuck_ticks = 0
    vdec_stuck_ticks = 0
    last_recover = 0.0
    last_healer_trigger = 0.0
    last_saved_cid = None
    was_playing_cid = None
    play_started_at = 0.0
    recent_recoveries = []
    thermal_tier = 0  # 0=1200MHz, 1=1008MHz, 2=816MHz
    tick = 0

    while True:
        time.sleep(POLL_INTERVAL)
        tick += 1
        now_t = time.time()

        try:
            ev = watcher.read_events()

            # A. Hardware VDEC close deadlock -> clean Kodi restart
            if ev["vdec_stuck"]:
                vdec_stuck_ticks += 1
                if vdec_stuck_ticks >= 4 and (now_t - last_recover) > 45:
                    slog("CRITICO: VDEC travado no Close -> reiniciando Kodi")
                    subprocess.run(["systemctl", "restart", "kodi"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    vdec_stuck_ticks = 0
                    last_recover = time.time()
                    rpc.close()
                    time.sleep(10)
                    watcher = LogStreamWatcher(KODI_LOG)
                    auto_resume_last_channel(rpc)
                    continue
            else:
                vdec_stuck_ticks = 0

            players = rpc.call("Player.GetActivePlayers").get("result", [])
            vid = next((p["playerid"] for p in players if p.get("type") == "video"), None)

            if vid is None:
                if was_playing_cid and (ev["eof_crash"] or ev["codec_death"]) and (now_t - last_recover) > 10:
                    recent_recoveries = [t for t in recent_recoveries if (now_t - t) < 90]
                    if len(recent_recoveries) < 3:
                        slog(f"RECUPERACAO: canal {was_playing_cid} fechou por EOF/demuxer -> reabrindo")
                        time.sleep(1.2)
                        rpc.call("Player.Open", {"item": {"channelid": was_playing_cid}})
                        recent_recoveries.append(now_t)
                        last_recover = time.time()
                        play_started_at = last_recover
                        last_time_key, clock_ever_moved, stuck_ticks = None, False, 0
                        continue
                    else:
                        slog(f"AVISO: canal {was_playing_cid} falhou 3x em 90s; parando tentativas.")
                        if (now_t - last_healer_trigger) > 1800:
                            trigger_channel_healer()
                            last_healer_trigger = now_t
                was_playing_cid = None
                last_time_key, clock_ever_moved, stuck_ticks = None, False, 0
            else:
                item = rpc.call("Player.GetItem", {"playerid": vid, "properties": ["channel"]}).get("result", {}).get("item", {})
                cid = item.get("id")
                is_channel = (item.get("type") == "channel" and bool(cid))
                if is_channel:
                    if cid != was_playing_cid:
                        was_playing_cid = cid
                        play_started_at = now_t
                        last_time_key, clock_ever_moved, stuck_ticks = None, False, 0
                    if cid != last_saved_cid:
                        last_saved_cid = cid
                        with open(LAST_FILE, "w", encoding="utf-8") as f:
                            f.write(str(cid))

                props = rpc.call("Player.GetProperties", {"playerid": vid, "properties": ["time", "speed"]}).get("result", {})
                speed = props.get("speed", 0)
                t = props.get("time") or {}
                t_key = (t.get("hours"), t.get("minutes"), t.get("seconds"))
                if speed == 1:
                    if last_time_key is None:
                        last_time_key = t_key
                        stuck_ticks = 0
                    elif t_key != last_time_key:
                        if t_key != (0, 0, 0):
                            clock_ever_moved = True
                        last_time_key = t_key
                        stuck_ticks = 0
                    elif clock_ever_moved and t_key != (0, 0, 0):
                        stuck_ticks += 1
                else:
                    last_time_key, clock_ever_moved, stuck_ticks = None, False, 0

                grace_over = (now_t - play_started_at) > 12.0

                reason = None
                if ev["codec_death"]:
                    reason = "Codec id 27 / TS reader falhou na virada"
                elif grace_over and ev["pts_jump"]:
                    reason = "ActiveAE PTS desync >10s"
                elif grace_over and ev["render_stall"]:
                    reason = "Audio/Video renderer stall"
                elif grace_over and clock_ever_moved and stuck_ticks >= 5:
                    reason = "Relogio congelado >=15s"

                if is_channel and reason and (now_t - last_recover) > 15:
                    recent_recoveries = [t for t in recent_recoveries if (now_t - t) < 90]
                    if len(recent_recoveries) < 3:
                        slog(f"RECUPERACAO ({reason}): recarregando canal {cid}")
                        rpc.call("Player.Stop", {"playerid": vid})
                        time.sleep(1.0)
                        rpc.call("Player.Open", {"item": {"channelid": cid}})
                        recent_recoveries.append(now_t)
                        last_recover = time.time()
                        play_started_at = last_recover
                        stuck_ticks = 0
                        last_time_key = None
                        clock_ever_moved = False
                    else:
                        slog(f"AVISO: canal {cid} atingiu limite de 3 recuperacoes em 90s.")
                        if (now_t - last_healer_trigger) > 1800:
                            trigger_channel_healer()
                            last_healer_trigger = now_t
        except Exception:
            rpc.close()

        # System health, 2-tier thermal guard & watchdog every ~30s
        if tick % 10 == 0:
            temp = get_cpu_temp_c()
            if temp >= 90 and thermal_tier < 2:
                set_cpu_max_freq(816000)
                thermal_tier = 2
                slog(f"Termico inteligente (nivel 2): {temp}C -> limitando teto CPU para 816 MHz")
            elif temp >= 86 and thermal_tier < 1:
                set_cpu_max_freq(1008000)
                thermal_tier = 1
                slog(f"Termico inteligente (nivel 1): {temp}C -> limitando teto CPU para 1008 MHz")
            elif temp <= 81 and thermal_tier == 2:
                set_cpu_max_freq(1008000)
                thermal_tier = 1
                slog(f"Termico inteligente: {temp}C -> subindo teto CPU para 1008 MHz")
            elif temp <= 76 and thermal_tier > 0:
                set_cpu_max_freq(1200000)
                thermal_tier = 0
                slog(f"Termico inteligente: {temp}C -> liberando teto CPU para 1200 MHz")

        if tick % 20 == 0:
            boost_kodi()
            ensure_wifi_perf()
            ensure_ad_duck_alive()
            mem = get_mem_avail_mb()
            if mem < 100:
                slog(f"RAM baixa ({mem} MB) -> limpando page cache")
                try:
                    with open("/proc/sys/vm/drop_caches", "w", encoding="utf-8") as f:
                        f.write("1\n")
                except Exception:
                    pass


if __name__ == "__main__":
    main()
