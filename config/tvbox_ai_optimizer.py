#!/usr/bin/env python3
import subprocess, time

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

def main():
    time.sleep(8)
    boost_kodi()
    while True:
        time.sleep(60)
        boost_kodi()
        if get_mem_avail_mb() < 75:
            try:
                open("/proc/sys/vm/drop_caches", "w").write("1\n")
            except Exception:
                pass

if __name__ == "__main__":
    main()
