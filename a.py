#!/data/data/com.termux/files/usr/bin/python3
# -*- coding: utf-8 -*-
import os, sys, socket, time, re, shlex, signal
import subprocess, threading, curses, shutil
from collections import deque

AP_SSID   = "beles_wifi_valla_abi"
AP_IF     = "wlan1"
AP_NET    = "192.168.43.1/24"
DHCP_A    = "192.168.43.50"
DHCP_B    = "192.168.43.200"
DNS_UP    = "8.8.8.8"
DNS_PORT  = 5353
YT_WINDOW = 25
BASE      = "/data/local/tmp/fox"
LEASES    = BASE + "/leases.txt"
SYS_LEASES = "/data/misc/dhcp/dnsmasq.leases"
HOSTAPD_CFG = BASE + "/hostapd.conf"
DNSMASQ_CFG = BASE + "/dnsmasq.conf"
PY        = "/data/data/com.termux/files/usr/bin/python3"
PKGS      = ["hostapd", "dnsmasq", "iw", "iproute2"]

MODE = "hostapd"
WAN  = ""
running = True

lock = threading.Lock()
clients = {}
events = deque(maxlen=12)
yt_hits = 0
yt_last = 0.0

def log(msg):
    with lock:
        events.append("[%s] %s" % (time.strftime("%H:%M:%S"), msg))

def sh(cmd, t=20):
    try:
        return subprocess.run(["su", "-c", cmd], capture_output=True, text=True, timeout=t)
    except subprocess.TimeoutExpired:
        return None

def sh0(cmd):
    r = sh(cmd)
    return r.stdout if r else ""

def install_deps():
    need = [p for p in PKGS if not shutil.which(p)]
    if not need:
        return
    print("[*] paketler kuruluyor:", " ".join(need))
    subprocess.run(["pkg", "update", "-y"])
    subprocess.run(["pkg", "install", "-y"] + need)

def ensure_root():
    try:
        if os.geteuid() == 0:
            return
    except AttributeError:
        pass
    script = os.path.abspath(__file__)
    env = ("PATH=/data/data/com.termux/files/usr/bin:/system/bin:/system/xbin "
           "LD_LIBRARY_PATH=/data/data/com.termux/files/usr/lib "
           "HOME=/data/data/com.termux/files/home "
           "TMPDIR=/data/data/com.termux/files/usr/tmp "
           "TERM=xterm-256color LANG=C.UTF-8")
    print("[*] root aliniyor...")
    os.system('su -c "env %s %s %s --run"' % (env, PY, shlex.quote(script)))
    sys.exit(0)

def dns_redirect():
    sh("iptables -t nat -I PREROUTING -i %s -p udp --dport 53 -j REDIRECT --to-ports %d" % (AP_IF, DNS_PORT))
    sh("iptables -t nat -I PREROUTING -i %s -p tcp --dport 53 -j REDIRECT --to-ports %d" % (AP_IF, DNS_PORT))

def try_system_tether():
    global AP_IF, MODE
    MODE = "system"
    cfg = '{"ssid":"%s","preSharedKey":"","securityType":"OPEN","band":0}' % AP_SSID
    sh("settings put global wifi_tether_configured %s" % shlex.quote(cfg))
    sh("cmd wifi start-softap")
    time.sleep(6)
    iface = None
    for name in sh0("ip -o link | awk -F': ' '{print $2}'").splitlines():
        name = name.strip()
        if re.match(r"^(ap|softap)\d*$", name):
            iface = name; break
    if not iface:
        for name in sh0("ip -o link | awk -F': ' '{print $2}'").splitlines():
            if name.strip().startswith("wlan1"):
                iface = name.strip(); break
    if not iface:
        return False
    AP_IF = iface
    dns_redirect()
    log("system tether modu: %s" % iface)
    return True

def setup():
    global WAN
    sh("mkdir -p %s" % BASE)
    sh("pkill -f 'hostapd.*%s' ; kill $(cat %s/hostapd.pid) 2>/dev/null; kill $(cat %s/dnsmasq.pid) 2>/dev/null; true" % (BASE, BASE, BASE))
    sh("iw dev %s del 2>/dev/null; true" % AP_IF)

    try:
        phy = sh0("ls /sys/class/ieee80211/").split()[0]
    except IndexError:
        phy = "phy0"

    freq = re.search(r"freq (\d+)", sh0("iw dev wlan0 info"))
    if freq and int(freq.group(1)) > 4000:
        hw_mode, chan = "a", int(freq.group(1)) - 5000
    else:
        hw_mode, chan = "g", 6

    if not sh("iw phy %s interface add %s type __ap" % (phy, AP_IF)).returncode == 0:
        return try_system_tether()
    sh("ip link set %s up" % AP_IF)
    sh("ip addr add %s dev %s 2>/dev/null; true" % (AP_NET, AP_IF))

    conf = ("interface=%s\ndriver=nl80211\nssid=%s\nhw_mode=%s\nchannel=%d\n"
            "wpa=0\nauth_algs=1\nignore_broadcast_ssid=0\nmacaddr_acl=0\n"
            % (AP_IF, AP_SSID, hw_mode, chan))
    sh("cat > %s <<EOF\n%sEOF\n" % (HOSTAPD_CFG, conf))
    sh("hostapd -B -P %s/hostapd.pid -f %s/hostapd.log %s" % (BASE, BASE, HOSTAPD_CFG))
    time.sleep(2)
    if sh0("kill -0 $(cat %s/hostapd.pid) 2>/dev/null && echo 0" % BASE) != "0":
        return try_system_tether()

    dconf = ("interface=%s\nbind-interfaces\nport=0\ndhcp-authoritative\n"
             "dhcp-range=%s,%s,12h\ndhcp-option=3,192.168.43.1\n"
             "dhcp-option=6,192.168.43.1\n"
             "dhcp-leasefile=%s\n--pid-file=%s/dnsmasq.pid\n"
             % (AP_IF, DHCP_A, DHCP_B, LEASES, BASE))
    sh("cat > %s <<EOF\n%sEOF\n" % (DNSMASQ_CFG, dconf))
    sh("dnsmasq -C %s" % DNSMASQ_CFG)

    WAN = sh0("ip route | awk '/default/{print $5; exit}'").strip() or "wlan0"
    sh("sysctl -w net.ipv4.ip_forward=1 >/dev/null 2>&1")
    sh("iptables -t nat -I POSTROUTING -o %s -j MASQUERADE" % WAN)
    sh("iptables -I FORWARD -i %s -o %s -j ACCEPT" % (AP_IF, WAN))
    sh("iptables -I FORWARD -i %s -o %s -m state --state RELATED,ESTABLISHED -j ACCEPT" % (WAN, AP_IF))
    dns_redirect()
    return True

def cleanup():
    sh("kill $(cat %s/hostapd.pid) $(cat %s/dnsmasq.pid) 2>/dev/null; true" % (BASE, BASE))
    if WAN:
        sh("iptables -t nat -D POSTROUTING -o %s -j MASQUERADE 2>/dev/null; true" % WAN)
        sh("iptables -D FORWARD -i %s -o %s -j ACCEPT 2>/dev/null; true" % (AP_IF, WAN))
        sh("iptables -D FORWARD -i %s -o %s -m state --state RELATED,ESTABLISHED -j ACCEPT 2>/dev/null; true" % (WAN, AP_IF))
    sh("iptables -t nat -D PREROUTING -i %s -p udp --dport 53 -j REDIRECT --to-ports %d 2>/dev/null; true" % (AP_IF, DNS_PORT))
    sh("iptables -t nat -D PREROUTING -i %s -p tcp --dport 53 -j REDIRECT --to-ports %d 2>/dev/null; true" % (AP_IF, DNS_PORT))
    if MODE == "hostapd":
        sh("ip link set %s down 2>/dev/null; iw dev %s del 2>/dev/null; true" % (AP_IF, AP_IF))
    sh("ip addr flush dev %s 2>/dev/null; true" % AP_IF)

def parse_qname(pkt):
    if len(pkt) < 13 or (pkt[2] >> 7):
        return None
    off, n = 12, pkt[12]
    labels = []
    while n:
        if n & 0xC0 or off + 1 + n > len(pkt):
            return None
        labels.append(pkt[off + 1:off + 1 + n].decode("utf-8", "replace"))
        off += 1 + n
        if off >= len(pkt):
            return None
        n = pkt[off]
    return ".".join(labels) if labels else None

YT_DOMAINS = ("youtube.com", "youtu.be", "googlevideo.com", "ytimg.com")

def dns_loop():
    global yt_hits, yt_last
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", DNS_PORT))
    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    u.bind(("0.0.0.0", 0))
    u.settimeout(4)
    while running:
        try:
            data, addr = s.recvfrom(4096)
        except OSError:
            continue
        name = parse_qname(data)
        if name:
            low = name.lower()
            if any(low == d or low.endswith("." + d) for d in YT_DOMAINS):
                yt_hits += 1
                yt_last = time.time()
                log("DNS> %s  <<< YOUTUBE!" % name)
            else:
                log("DNS> %s" % name)
        try:
            u.sendto(data, (DNS_UP, 53))
            r, _ = u.recvfrom(4096)
            s.sendto(r, addr)
        except Exception:
            pass

def parse_leases():
    res = {}
    for path in (LEASES, SYS_LEASES):
        try:
            with open(path) as f:
                for ln in f:
                    p = ln.split()
                    if len(p) >= 3:
                        res[p[1].lower()] = (p[2], p[3] if len(p) > 3 and p[3] != "*" else "")
        except OSError:
            pass
    return res

VENDOR = {
    "98:0d:2e": "Samsung", "ac:5f:3e": "Samsung", "2c:10:c1": "Samsung", "d8:29:fc": "Samsung",
    "f0:18:98": "Apple", "a4:83:e7": "Apple", "3c:07:54": "Apple", "ac:bc:32": "Apple", "c8:2a:14": "Apple",
    "28:6c:07": "Xiaomi", "64:cc:2e": "Xiaomi", "78:11:dc": "Xiaomi", "3c:dd:11": "Xiaomi",
    "24:25:3f": "Huawei", "8c:34:fd": "Huawei", "f8:99:b8": "Huawei",
    "b0:4e:26": "OPPO", "7c:61:93": "OnePlus", "9c:b2:b2": "Lenovo",
    "50:c7:bf": "TP-Link", "f8:8e:85": "TP-Link", "20:4e:7f": "Netgear",
    "34:02:86": "Intel", "00:20:a6": "Qualcomm",
}

def vendor(mac):
    return VENDOR.get(mac[:8], "?")

def poll_loop():
    while running:
        time.sleep(3)
        try:
            poll_clients()
        except Exception:
            pass

def poll_clients():
    global clients
    cur = {}
    r = sh("iw dev %s station dump" % AP_IF, t=8)
    if r is not None and r.returncode == 0 and r.stdout.strip():
        mac = None
        for line in r.stdout.splitlines():
            line = line.strip()
            if line.startswith("Station "):
                m = re.search(r"([0-9a-f]{2}(?::[0-9a-f]{2}){5})", line)
                if m:
                    mac = m.group(1).lower()
                    cur[mac] = {}
            elif mac and line.startswith("signal:"):
                cur[mac]["sig"] = line.split()[1]
            elif mac and line.startswith("connected time:"):
                cur[mac]["up"] = int(line.split()[2])
    else:
        r2 = sh("ip -4 neigh show dev %s" % AP_IF, t=8)
        if r2 is not None:
            for line in r2.stdout.splitlines():
                m = re.match(r"(\d+\.\d+\.\d+\.\d+)\s+lladdr\s+([0-9a-f:]+)", line)
                if m:
                    cur[m.group(2).lower()] = {"ip": m.group(1)}
    leases = parse_leases()
    with lock:
        old, new = set(clients), set(cur)
        for m in new - old:
            log("BAGLANDI %s (%s)" % (m.upper(), vendor(m)))
        for m in old - new:
            log("AYRILDI %s (%s)" % (m.upper(), vendor(m)))
        clients = {}
        for m, d in cur.items():
            ip, host = leases.get(m, ("", ""))
            d.setdefault("ip", ip)
            d.setdefault("host", host)
            d.setdefault("sig", "-")
            d.setdefault("up", 0)
            clients[m] = d

SMILEY = [
    "   <<< BIRI YOUTUBE GELDI ABISI >>>",
    "   ▄▄▄▄▄▄▄▄▄▄",
    "   █ O    O █",
    "   █   ∪   █",
    "   ▀▀▀▀▀▀▀▀▀▀",
]

def yt_active():
    return time.time() - yt_last < YT_WINDOW

def ui_main(stdscr):
    curses.curs_set(0)
    stdscr.nodelay(1)
    while running:
        stdscr.erase()
        h, w = stdscr.getmaxyx()
        y = 0
        if h > y:
            stdscr.addnstr(y, 0, " BELES WIFI MONITOR | mod: %s | AP: %s | SSID: %s | client: %d | YT hit: %d" % (
                MODE, AP_IF, AP_SSID, len(clients), yt_hits), w, curses.A_BOLD)
        y += 1
        if h > y:
            stdscr.addnstr(y, 0, " %-16s %-18s %-9s %-5s %-16s %s" % ("IP", "MAC", "VENDOR", "dBm", "HOST", "UP"), w)
        y += 1
        with lock:
            rows = sorted(clients.items())
        for mac, d in rows:
            if h <= y:
                break
            up = "%dm%02ds" % (d["up"] // 60, d["up"] % 60) if d["up"] else "-"
            stdscr.addnstr(y, 0, " %-16s %-18s %-9s %-5s %-16s %s" % (
                d["ip"], mac.upper(), vendor(mac), d["sig"], d["host"][:16], up), w)
            y += 1
        y += 1
        if h > y:
            stdscr.addnstr(y, 0, " LOG", w, curses.A_BOLD)
        y += 1
        with lock:
            evs = list(events)
        for e in evs:
            if h <= y:
                break
            stdscr.addnstr(y, 0, " " + e, w)
            y += 1
        y += 1
        if yt_active():
            if int(time.time() * 2) % 2:
                for i, ln in enumerate(SMILEY):
                    if h > y + i:
                        stdscr.addnstr(y + i, 2, ln, w, curses.A_REVERSE)
        elif h > y:
            stdscr.addnstr(y, 0, " [youtube bekleniyor...]", w)
        stdscr.refresh()
        time.sleep(0.15)

def main():
    install_deps()
    ensure_root()
    if not setup():
        print("[-] AP kurulamadi. log: %s/hostapd.log" % BASE)
        sys.exit(1)
    threading.Thread(target=dns_loop, daemon=True).start()
    threading.Thread(target=poll_loop, daemon=True).start()
    signal.signal(signal.SIGINT, lambda *a: sys.exit(0))
    try:
        curses.wrapper(ui_main)
    finally:
        running = False
        cleanup()

if __name__ == "__main__":
    main()
