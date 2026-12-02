#!/usr/bin/env python3
"""CTF VPN Monitor - ortak çekirdek.

GTK'ya bağımlı değildir; hem overlay hem de `ctfmon` CLI tarafından kullanılır.
Doğrudan çalıştırıldığında küçük bir komut satırı arayüzü sunar (bkz. main()).
"""

import ipaddress
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

CONFIG_FILE = Path(os.environ.get("CTFMON_CONFIG", Path.home() / ".ctf_vpn_config.json"))

# VPN olarak kabul edilen arayüz önekleri (OpenVPN tun/tap, WireGuard, PPP)
VPN_PREFIXES = ("tun", "tap", "wg", "ppp")
# Local IP aranırken atlanacak sanal arayüzler
VIRTUAL_PREFIXES = ("lo", "docker", "br-", "veth", "virbr", "vmnet", "vboxnet", "lxc", "lxd", "cni", "flannel", "podman")

_ADDR_RE = re.compile(r"^\d+:\s+(\S+?)(?:@\S+)?\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+")


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def load_config(path=None):
    """Config'i sözlük olarak döndürür; yoksa veya bozuksa boş sözlük."""
    path = Path(path or CONFIG_FILE)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(config, path=None):
    """Config'i atomik olarak yazar (önce geçici dosya, sonra rename)."""
    path = Path(path or CONFIG_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".ctf_vpn_config.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def config_mtime(path=None):
    try:
        return Path(path or CONFIG_FILE).stat().st_mtime_ns
    except OSError:
        return None


def get_target(config=None):
    config = load_config() if config is None else config
    value = config.get("target_ip", "")
    return value if isinstance(value, str) and is_valid_ip(value) else ""


def set_target(ip, path=None):
    """Hedef IP'yi doğrular ve diğer ayarları koruyarak kaydeder."""
    ip = normalize_ip(ip)
    config = load_config(path)
    config["target_ip"] = ip
    save_config(config, path)
    return ip


def clear_target(path=None):
    config = load_config(path)
    config["target_ip"] = ""
    save_config(config, path)


# --------------------------------------------------------------------------- #
# IP doğrulama
# --------------------------------------------------------------------------- #

def is_valid_ip(value):
    try:
        ipaddress.ip_address(value.strip())
        return True
    except (ValueError, AttributeError):
        return False


def normalize_ip(value):
    """Geçerli IPv4/IPv6 adresini standart biçimde döndürür, değilse ValueError."""
    try:
        return str(ipaddress.ip_address(str(value).strip()))
    except ValueError:
        raise ValueError(f"Geçersiz IP adresi: {value!r}") from None


# --------------------------------------------------------------------------- #
# Arayüz tespiti
# --------------------------------------------------------------------------- #

def parse_ip_addr(output):
    """`ip -4 -o addr show` çıktısını [(arayüz, ip), ...] listesine çevirir."""
    result = []
    for line in output.splitlines():
        match = _ADDR_RE.match(line.strip())
        if match:
            result.append((match.group(1), match.group(2)))
    return result


def parse_default_route_devs(output):
    """`ip -4 route show default` çıktısından arayüz adlarını sırayla döndürür."""
    devs = []
    for line in output.splitlines():
        match = re.search(r"\bdev\s+(\S+)", line)
        if match and match.group(1) not in devs:
            devs.append(match.group(1))
    return devs


def is_vpn_iface(name):
    return name.startswith(VPN_PREFIXES)


def is_virtual_iface(name):
    return name.startswith(VIRTUAL_PREFIXES)


def pick_vpn(addrs, preferred=None):
    """VPN IP'sini seçer. `preferred` verilmişse yalnızca o arayüze bakar."""
    if preferred:
        for iface, ip in addrs:
            if iface == preferred:
                return ip
        return None
    vpn = [(iface, ip) for iface, ip in addrs if is_vpn_iface(iface)]
    # tun0 < tun1 < wg0 ... ama tun ailesi önce (HTB/THM varsayılanı)
    vpn.sort(key=lambda item: (VPN_PREFIXES.index(next(p for p in VPN_PREFIXES if item[0].startswith(p))), item[0]))
    return vpn[0][1] if vpn else None


def pick_local(addrs, default_devs=(), preferred=None):
    """Yerel (LAN) IP'sini seçer.

    Sıra: config'teki arayüz → VPN olmayan varsayılan rota arayüzü →
    sanal/VPN olmayan ilk arayüz.
    """
    if preferred:
        for iface, ip in addrs:
            if iface == preferred:
                return ip
        return None
    by_iface = {}
    for iface, ip in addrs:
        by_iface.setdefault(iface, ip)
    for dev in default_devs:
        if dev in by_iface and not is_vpn_iface(dev) and not is_virtual_iface(dev):
            return by_iface[dev]
    for iface, ip in addrs:
        if not is_vpn_iface(iface) and not is_virtual_iface(iface):
            return ip
    return None


def _run(cmd):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=2)
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _socket_local_ip():
    """`ip` komutu yoksa son çare: varsayılan rotanın kaynak adresi (paket gönderilmez)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))  # TEST-NET-1, yalnızca rota seçimi için
            ip = sock.getsockname()[0]
        return None if ip.startswith("127.") or ip == "0.0.0.0" else ip
    except OSError:
        return None


def get_addresses(config=None):
    """{'vpn': ..., 'local': ..., 'target': ...} döndürür (bulunamayan None/'')."""
    config = load_config() if config is None else config
    addr_output = _run(["ip", "-4", "-o", "addr", "show"])
    addrs = parse_ip_addr(addr_output)
    default_devs = parse_default_route_devs(_run(["ip", "-4", "route", "show", "default"]))
    local_iface = config.get("local_interface") or None
    local = pick_local(addrs, default_devs, local_iface)
    if local is None and not addr_output and not local_iface:
        local = _socket_local_ip()
    return {
        "vpn": pick_vpn(addrs, config.get("vpn_interface") or None),
        "local": local,
        "target": get_target(config),
    }


# --------------------------------------------------------------------------- #
# CLI (ctfmon wrapper tarafından çağrılır)
# --------------------------------------------------------------------------- #

USAGE = """Kullanım: ctfmon_core.py <komut>
  get <vpn|local|target>   Tek bir değeri yazdır
  status-json              Tüm değerleri JSON olarak yazdır
  set-target <IP>          Hedef IP ayarla
  clear-target             Hedef IP temizle
  set-iface <vpn|local> <ARAYÜZ|auto>  Arayüzü sabitle / otomatiğe al
  env                      Shell için export satırları üret
"""


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    cmd, args = argv[0], argv[1:]

    if cmd == "get" and len(args) == 1 and args[0] in ("vpn", "local", "target"):
        value = get_target() if args[0] == "target" else get_addresses()[args[0]]
        if value:
            print(value)
        return 0

    if cmd == "status-json" and not args:
        print(json.dumps(get_addresses()))
        return 0

    if cmd == "set-target" and len(args) == 1:
        try:
            print(set_target(args[0]))
        except ValueError as exc:
            sys.stderr.write(f"{exc}\n")
            return 1
        return 0

    if cmd == "clear-target" and not args:
        clear_target()
        return 0

    if cmd == "set-iface" and len(args) == 2 and args[0] in ("vpn", "local"):
        name = args[1]
        if name != "auto" and not re.fullmatch(r"[A-Za-z0-9_.:@-]{1,15}", name):
            sys.stderr.write(f"Geçersiz arayüz adı: {name!r}\n")
            return 1
        config = load_config()
        key = f"{args[0]}_interface"
        if name == "auto":
            config.pop(key, None)
        else:
            config[key] = name
        save_config(config)
        return 0

    if cmd == "env" and not args:
        info = get_addresses()
        lines = []
        if info["vpn"]:
            lines.append(f"export LHOST={shlex.quote(info['vpn'])}")
        if info["local"]:
            lines.append(f"export LOCAL_IP={shlex.quote(info['local'])}")
        if info["target"]:
            lines.append(f"export TARGET={shlex.quote(info['target'])}")
            lines.append(f"export IP={shlex.quote(info['target'])}")
        print("\n".join(lines))
        return 0

    sys.stderr.write(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
