#!/usr/bin/env python3
"""CTF VPN Monitor - ortak çekirdek.

GTK'ya bağımlı değildir; hem overlay hem de `ctfmon` CLI tarafından kullanılır.
Doğrudan çalıştırıldığında küçük bir komut satırı arayüzü sunar (bkz. main()).
"""

import errno
import ipaddress
import json
import os
import re
import select
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CONFIG_FILE = Path(os.environ.get("CTFMON_CONFIG", Path.home() / ".ctf_vpn_config.json"))

# VPN olarak kabul edilen arayüz önekleri (OpenVPN tun/tap, WireGuard, PPP)
VPN_PREFIXES = ("tun", "tap", "wg", "ppp")
# Local IP aranırken atlanacak sanal arayüzler
VIRTUAL_PREFIXES = ("lo", "docker", "br-", "veth", "virbr", "vmnet", "vboxnet", "lxc", "lxd", "cni", "flannel", "podman")

_ADDR_RE = re.compile(r"^\d+:\s+(\S+?)(?:@\S+)?\s+inet\s+(\d+\.\d+\.\d+\.\d+)/\d+")
_HOST_LABEL = r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?"
_HOST_RE = re.compile(rf"{_HOST_LABEL}(?:\.{_HOST_LABEL})*")
_IFACE_RE = re.compile(r"[A-Za-z0-9_.:@-]{1,15}")

HISTORY_SIZE = 5
HOSTS_MARK = "# ctfmon"
HOSTS_FILE = "/etc/hosts"

# Ping'e cevap vermeyen (ör. Windows) hedefler için TCP yoklaması yapılan portlar.
# Bağlantının kabul ya da reddedilmesi (RST) hedefin ayakta olduğunu gösterir.
PROBE_PORTS = (80, 443, 22, 445, 3389, 8080, 5985)

POSITIONS = ("top-center", "top-left", "top-right", "bottom-center", "bottom-left", "bottom-right")

# Ayar adı: (tür, varsayılan, ek kısıt)
SETTINGS = {
    "position": ("choice", "top-center", POSITIONS),
    "margin": ("int", 5, (0, 1000)),
    "font_size": ("int", 14, (8, 48)),
    "monitor": ("monitor", "primary", None),
    "background": ("choice", "none", ("none", "dark")),
    "click_through": ("bool", False, None),
    "ping": ("bool", True, None),
    "ping_interval": ("int", 10, (3, 600)),
    "notify": ("bool", True, None),
}

SETTING_HELP = {
    "position": "Ekrandaki konum: " + ", ".join(POSITIONS),
    "margin": "Ekran kenarına uzaklık (piksel)",
    "font_size": "Yazı boyutu (piksel, 8-48)",
    "monitor": "'primary' veya monitör numarası (0, 1, ...)",
    "background": "'none' (şeffaf) veya 'dark' (yarı saydam koyu zemin)",
    "click_through": "true: tıklamalar alttaki pencereye geçer",
    "ping": "Hedefe erişimi kontrol et (true/false)",
    "ping_interval": "Erişim kontrolü aralığı (saniye)",
    "notify": "VPN ve hedef durum değişikliklerinde bildirim göster",
}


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


# --------------------------------------------------------------------------- #
# Ayarlar
# --------------------------------------------------------------------------- #

def parse_setting(key, raw):
    """Metin değeri (CLI'den gelen) doğrular ve doğru türe çevirir."""
    if key not in SETTINGS:
        raise ValueError(f"Bilinmeyen ayar: {key}")
    kind, _default, extra = SETTINGS[key]
    text = str(raw).strip()
    if kind == "bool":
        low = text.lower()
        if low in ("1", "true", "yes", "on", "evet", "açık", "acik"):
            return True
        if low in ("0", "false", "no", "off", "hayır", "hayir", "kapalı", "kapali"):
            return False
        raise ValueError(f"{key} için true veya false girin")
    if kind == "int":
        try:
            value = int(text)
        except ValueError:
            raise ValueError(f"{key} bir sayı olmalı") from None
        low, high = extra
        if not low <= value <= high:
            raise ValueError(f"{key} {low} ile {high} arasında olmalı")
        return value
    if kind == "choice":
        if text not in extra:
            raise ValueError(f"{key} şunlardan biri olmalı: {', '.join(extra)}")
        return text
    if kind == "monitor":
        if text == "primary":
            return text
        if text.isdigit() and int(text) < 16:
            return int(text)
        raise ValueError("monitor 'primary' veya 0-15 arası bir sayı olmalı")
    raise AssertionError(kind)


def get_setting(config, key):
    """Config'teki değeri döndürür; yoksa ya da geçersizse varsayılanı."""
    default = SETTINGS[key][1]
    if key not in config:
        return default
    value = config[key]
    if isinstance(value, bool) and SETTINGS[key][0] != "bool":
        return default
    try:
        return parse_setting(key, str(value).lower() if isinstance(value, bool) else value)
    except ValueError:
        return default


def all_settings(config=None):
    config = load_config() if config is None else config
    return {key: get_setting(config, key) for key in SETTINGS}


def set_setting(key, raw, path=None):
    value = parse_setting(key, raw)
    config = load_config(path)
    config[key] = value
    save_config(config, path)
    return value


def reset_setting(key, path=None):
    if key not in SETTINGS:
        raise ValueError(f"Bilinmeyen ayar: {key}")
    config = load_config(path)
    config.pop(key, None)
    save_config(config, path)
    return SETTINGS[key][1]


# --------------------------------------------------------------------------- #
# Doğrulama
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


def is_valid_hostname(value):
    return (
        isinstance(value, str)
        and len(value) <= 253
        and bool(_HOST_RE.fullmatch(value))
        and not is_valid_ip(value)
        and not value.replace(".", "").isdigit()
    )


def normalize_hostname(value):
    name = str(value).strip().rstrip(".").lower()
    if not is_valid_hostname(name):
        raise ValueError(f"Geçersiz hostname: {value!r}")
    return name


def _dedupe(items):
    seen = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


# --------------------------------------------------------------------------- #
# Hedef, hostname'ler ve geçmiş
# --------------------------------------------------------------------------- #

def get_target(config=None):
    config = load_config() if config is None else config
    value = config.get("target_ip", "")
    return value if isinstance(value, str) and is_valid_ip(value) else ""


def get_target_names(config=None):
    config = load_config() if config is None else config
    if not get_target(config):
        return []
    names = config.get("target_names", [])
    if not isinstance(names, list):
        return []
    return _dedupe([n for n in names if is_valid_hostname(n)])


def get_history(config=None):
    config = load_config() if config is None else config
    history = config.get("target_history", [])
    result = []
    if not isinstance(history, list):
        return result
    for entry in history:
        if not isinstance(entry, dict):
            continue
        ip = entry.get("ip")
        if not isinstance(ip, str) or not is_valid_ip(ip):
            continue
        names = entry.get("names", [])
        names = [n for n in names if is_valid_hostname(n)] if isinstance(names, list) else []
        if ip not in [e["ip"] for e in result]:
            result.append({"ip": ip, "names": _dedupe(names)})
    return result[:HISTORY_SIZE]


def _remember(config, ip, names):
    history = [e for e in get_history(config) if e["ip"] != ip]
    history.insert(0, {"ip": ip, "names": list(names)})
    config["target_history"] = history[:HISTORY_SIZE]


def set_target(ip, names=None, path=None):
    """Hedef IP'yi (ve isteğe bağlı hostname'leri) doğrular ve kaydeder.

    names verilmezse: hedef aynıysa mevcut hostname'ler korunur, değilse
    geçmişteki hostname'ler geri yüklenir.
    """
    ip = normalize_ip(ip)
    config = load_config(path)
    if names is None:
        if get_target(config) == ip:
            names = get_target_names(config)
        else:
            previous = next((e for e in get_history(config) if e["ip"] == ip), None)
            names = previous["names"] if previous else []
    else:
        names = _dedupe([normalize_hostname(n) for n in names])
    config["target_ip"] = ip
    config["target_names"] = names
    _remember(config, ip, names)
    save_config(config, path)
    return ip, names


def add_target_names(names, path=None):
    """Mevcut hedefe hostname ekler (ör. sonradan bulunan alt alan adı)."""
    config = load_config(path)
    ip = get_target(config)
    if not ip:
        raise ValueError("Önce hedef IP ayarlayın: ctfmon target -u <IP>")
    new = [normalize_hostname(n) for n in names]
    merged = _dedupe(get_target_names(config) + new)
    config["target_names"] = merged
    _remember(config, ip, merged)
    save_config(config, path)
    return ip, merged


def clear_target(path=None):
    config = load_config(path)
    config["target_ip"] = ""
    config["target_names"] = []
    save_config(config, path)


def target_label(ip, names):
    """Overlay ve kısa durum için: 'box.htb (10.10.11.202)' veya yalnızca IP."""
    if not ip:
        return ""
    return f"{names[0]} ({ip})" if names else ip


# --------------------------------------------------------------------------- #
# /etc/hosts
# --------------------------------------------------------------------------- #

def render_hosts(content, ip=None, names=()):
    """ctfmon'un yönettiği satırı kaldırıp (varsa) yenisini ekler.

    Yalnızca sonu '# ctfmon' ile biten satırlara dokunulur.
    """
    lines = [line for line in content.splitlines() if not line.rstrip().endswith(HOSTS_MARK)]
    while lines and not lines[-1].strip():
        lines.pop()
    if ip and names:
        lines.append(f"{ip}\t{' '.join(names)}\t{HOSTS_MARK}")
    return "\n".join(lines) + "\n"


def hosts_conflicts(content, names):
    """Aynı hostname'i içeren, ctfmon dışında eklenmiş satırları döndürür."""
    wanted = {n.lower() for n in names}
    conflicts = []
    for line in content.splitlines():
        if line.rstrip().endswith(HOSTS_MARK):
            continue
        fields = line.split("#", 1)[0].split()
        if len(fields) >= 2 and wanted & {f.lower() for f in fields[1:]}:
            conflicts.append(line)
    return conflicts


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


def _vpn_rank(item):
    iface = item[0]
    prefix_index = next(i for i, p in enumerate(VPN_PREFIXES) if iface.startswith(p))
    return (prefix_index, iface)


def pick_vpn(addrs, preferred=None):
    """VPN IP'sini seçer. `preferred` verilmişse yalnızca o arayüze bakar."""
    if preferred:
        for iface, ip in addrs:
            if iface == preferred:
                return ip
        return None
    vpn = sorted(((iface, ip) for iface, ip in addrs if is_vpn_iface(iface)), key=_vpn_rank)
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


def _run(cmd, timeout=2):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _socket_local_ip():
    """`ip` komutu yoksa son çare: varsayılan rotanın kaynak adresi (paket gönderilmez)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("192.0.2.1", 9))  # TEST-NET-1, yalnızca rota seçimi için
            ip = sock.getsockname()[0]
        return None if ip.startswith("127.") or ip == "0.0.0.0" else ip
    except OSError:
        return None


def get_addresses(config=None):
    """{'vpn', 'local', 'target', 'names'} döndürür (bulunamayan None/''/[])."""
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
        "names": get_target_names(config),
    }


# --------------------------------------------------------------------------- #
# Hedefe erişim
# --------------------------------------------------------------------------- #

def _ping(ip, timeout=1):
    cmd = ["ping", "-n", "-c", "1", "-W", str(timeout), ip]
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=timeout + 2).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def tcp_probe(ip, ports=PROBE_PORTS, timeout=1.0):
    """Portlara aynı anda bağlanmayı dener; biri kabul eder ya da reddederse True."""
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    pending = {}
    try:
        for port in ports:
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.setblocking(False)
            code = sock.connect_ex((ip, port))
            if code in (0, errno.ECONNREFUSED):
                sock.close()
                return True
            if code in (errno.EINPROGRESS, errno.EWOULDBLOCK, errno.EAGAIN):
                pending[sock.fileno()] = sock
            else:
                sock.close()
        if not pending:
            return False
        poller = select.poll()
        for fd in pending:
            poller.register(fd, select.POLLOUT | select.POLLERR | select.POLLHUP)
        deadline = time.monotonic() + timeout
        while pending:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            events = poller.poll(int(left * 1000) + 1)
            if not events:
                break
            for fd, _event in events:
                sock = pending.pop(fd, None)
                if sock is None:
                    continue
                poller.unregister(fd)
                err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                sock.close()
                if err in (0, errno.ECONNREFUSED):
                    return True
        return False
    finally:
        for sock in pending.values():
            sock.close()


def check_reachable(ip, timeout=1):
    """Önce ICMP ping, yanıt yoksa TCP yoklaması. Geçersiz IP için False."""
    if not is_valid_ip(ip):
        return False
    return _ping(ip, timeout) or tcp_probe(ip, timeout=timeout)


# --------------------------------------------------------------------------- #
# CLI (ctfmon wrapper tarafından çağrılır)
# --------------------------------------------------------------------------- #

USAGE = """Kullanım: ctfmon_core.py <komut>
  get <vpn|local|target|names>          Tek bir değeri yazdır
  status-json [--check]                 Tüm değerleri JSON olarak yazdır
  status-short                          Panel/bar için tek satır
  set-target <IP> [HOSTNAME...]         Hedef IP (ve hostname) ayarla
  add-names <HOSTNAME...>               Mevcut hedefe hostname ekle
  clear-target                          Hedef IP temizle
  history                               Son hedefler
  reachable [IP]                        Hedefe erişim (çıkış kodu 0/1)
  set-iface <vpn|local> <ARAYÜZ|auto>   Arayüzü sabitle / otomatiğe al
  config [AYAR [DEĞER|--reset]]         Ayarları göster / değiştir
  hosts-render <DOSYA> [--remove]       Yeni /etc/hosts içeriğini stdout'a yaz
  env                                   Shell için export satırları üret
"""


def _err(message):
    sys.stderr.write(f"{message}\n")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        sys.stderr.write(USAGE)
        return 2
    cmd, args = argv[0], argv[1:]

    try:
        return _dispatch(cmd, args)
    except ValueError as exc:
        _err(exc)
        return 1
    except OSError as exc:
        _err(f"Hata: {exc}")
        return 1


def _dispatch(cmd, args):
    if cmd == "get" and len(args) == 1 and args[0] in ("vpn", "local", "target", "names"):
        if args[0] == "target":
            value = get_target()
        elif args[0] == "names":
            value = " ".join(get_target_names())
        else:
            value = get_addresses()[args[0]]
        if value:
            print(value)
        return 0

    if cmd == "status-json" and args in ([], ["--check"]):
        info = get_addresses()
        if args and info["target"]:
            info["reachable"] = check_reachable(info["target"])
        print(json.dumps(info))
        return 0

    if cmd == "status-short" and not args:
        info = get_addresses()
        target = " ".join(info["names"][:1] + [info["target"]]) if info["target"] else "--"
        print(f"VPN {info['vpn'] or '--'} | T {target}")
        return 0

    if cmd == "set-target" and args:
        ip, names = set_target(args[0], args[1:] or None)
        print(target_label(ip, names))
        return 0

    if cmd == "add-names" and args:
        ip, names = add_target_names(args)
        print(target_label(ip, names) + (f" [{' '.join(names)}]" if len(names) > 1 else ""))
        return 0

    if cmd == "clear-target" and not args:
        clear_target()
        return 0

    if cmd == "history" and not args:
        current = get_target()
        for entry in get_history():
            mark = "*" if entry["ip"] == current else " "
            names = " ".join(entry["names"])
            print(f"{mark} {entry['ip']}" + (f"  {names}" if names else ""))
        return 0

    if cmd == "reachable" and len(args) <= 1:
        ip = args[0] if args else get_target()
        if not ip:
            raise ValueError("Hedef IP ayarlı değil")
        return 0 if check_reachable(ip) else 1

    if cmd == "set-iface" and len(args) == 2 and args[0] in ("vpn", "local"):
        name = args[1]
        if name != "auto" and not _IFACE_RE.fullmatch(name):
            raise ValueError(f"Geçersiz arayüz adı: {name!r}")
        config = load_config()
        key = f"{args[0]}_interface"
        if name == "auto":
            config.pop(key, None)
        else:
            config[key] = name
        save_config(config)
        return 0

    if cmd == "config" and len(args) <= 2:
        if not args:
            for key, value in all_settings().items():
                shown = str(value).lower() if isinstance(value, bool) else value
                print(f"{key:<14} {shown!s:<12} # {SETTING_HELP[key]}")
            return 0
        key = args[0]
        if key not in SETTINGS:
            raise ValueError(f"Bilinmeyen ayar: {key} (ayarlar: {', '.join(SETTINGS)})")
        if len(args) == 1:
            value = get_setting(load_config(), key)
            print(str(value).lower() if isinstance(value, bool) else value)
            return 0
        value = reset_setting(key) if args[1] == "--reset" else set_setting(key, args[1])
        print(f"{key} = {str(value).lower() if isinstance(value, bool) else value}")
        return 0

    if cmd == "hosts-render" and len(args) in (1, 2) and args[1:] in ([], ["--remove"]):
        with open(args[0], "r", encoding="utf-8") as f:
            content = f.read()
        if args[1:]:
            sys.stdout.write(render_hosts(content))
            return 0
        config = load_config()
        ip, names = get_target(config), get_target_names(config)
        if not ip:
            raise ValueError("Hedef IP ayarlı değil")
        if not names:
            raise ValueError("Hostname yok. Ekleyin: ctfmon target -n box.htb")
        for line in hosts_conflicts(content, names):
            _err(f"Uyarı: aynı isim başka bir satırda da var: {line}")
        sys.stdout.write(render_hosts(content, ip, names))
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
        if info["names"]:
            lines.append(f"export DOMAIN={shlex.quote(info['names'][0])}")
            lines.append(f"export TARGET_HOSTS={shlex.quote(' '.join(info['names']))}")
        print("\n".join(lines))
        return 0

    sys.stderr.write(USAGE)
    return 2


if __name__ == "__main__":
    sys.exit(main())
