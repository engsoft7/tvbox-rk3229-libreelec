#!/bin/sh
# Fast IR repeat timing
ir-keytable -D 260 -P 90 2>/dev/null || true
renice -n -10 -p $(pidof eventlircd) 2>/dev/null || true

# Enable 256 MB ZRAM swap (zstd/lz4 fast compressed RAM)
modprobe zram 2>/dev/null
if [ -e /sys/block/zram0/disksize ]; then
  echo zstd > /sys/block/zram0/comp_algorithm 2>/dev/null || echo lz4 > /sys/block/zram0/comp_algorithm 2>/dev/null || true
  echo 268435456 > /sys/block/zram0/disksize 2>/dev/null
  mkswap /dev/zram0 2>/dev/null && swapon -p 100 /dev/zram0 2>/dev/null || true
fi

# Cool & responsive CPU governor (keeps RK3229 ~67C instead of 87C)
for g in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
  echo schedutil > "$g" 2>/dev/null || true
done

# Disable Wi-Fi power save once interface is up (prevents 5GHz streaming stalls)
(sleep 12; iw dev wlan0 set power_save off 2>/dev/null || true) &

# Daily EPG refresh in background after Wi-Fi is up
(sleep 45; python3 /storage/.config/update_epg.py) &
