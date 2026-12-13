#!/bin/bash
# CTF VPN Monitor - One-Click Installer
# Kullanım: curl -sSL https://raw.githubusercontent.com/doganersrm/ctf_monitor/main/install.sh | bash
#
# Ortam değişkenleri:
#   CTFMON_REF=<branch|tag>   Hangi sürümden kurulacağı (varsayılan: main)
#   CTFMON_SKIP_DEPS=1        Paket kontrolünü/kurulumunu atla
#   CTFMON_NO_START=1         Kurulumdan sonra overlay'i başlatma
#   CTFMON_NO_AUTOSTART=1     Oturum açılışında otomatik başlatmayı ayarlama
#   CTFMON_RAW_BASE=<url>     Dosyaların indirileceği adres (test için)

set -euo pipefail

REPO_SLUG="doganersrm/ctf_monitor"
REF="${CTFMON_REF:-main}"
RAW_BASE="${CTFMON_RAW_BASE:-https://raw.githubusercontent.com/$REPO_SLUG/$REF}"

INSTALL_DIR="$HOME/.ctf-vpn-monitor"
BIN_DIR="$HOME/.local/bin"
AUTOSTART_DIR="$HOME/.config/autostart"

# Kurulacak dosyalar (repo kökünden göreli yol)
FILES=(src/ctfmon_core.py src/ctf_vpn_overlay.py src/ctfmon VERSION)

if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
    BLUE='\033[0;34m'; CYAN='\033[0;36m'; NC='\033[0m'
else
    RED=''; GREEN=''; YELLOW=''; BLUE=''; CYAN=''; NC=''
fi

TMP_DIR=""
cleanup() {
    if [ -n "$TMP_DIR" ]; then rm -rf "$TMP_DIR"; fi
}
trap cleanup EXIT

die() {
    echo -e "${RED}✗ $*${NC}" >&2
    exit 1
}

banner() {
    if [ -t 1 ]; then clear; fi
    echo -e "${CYAN}"
    cat << "EOF"
╔════════════════════════════════════════════════════╗
║                                                    ║
║        CTF VPN Monitor - Overlay Edition           ║
║              One-Click Installer                   ║
║                                                    ║
╚════════════════════════════════════════════════════╝
EOF
    echo -e "${NC}"
}

check_root() {
    if [ "$EUID" -eq 0 ]; then
        echo -e "${YELLOW}⚠ Root kullanıcı olarak kurulum yapılıyor.${NC}"
        echo -e "${YELLOW}  Kurulum dizini: $INSTALL_DIR${NC}"
        echo -e "${YELLOW}  Komut dizini:   $BIN_DIR${NC}"
        echo ""
    fi
}

as_root() {
    if [ "$EUID" -eq 0 ]; then "$@"; else sudo "$@"; fi
}

gtk_available() {
    python3 -c "import gi; gi.require_version('Gtk', '3.0'); from gi.repository import Gtk" >/dev/null 2>&1
}

check_dependencies() {
    if [ "${CTFMON_SKIP_DEPS:-0}" = "1" ]; then
        echo -e "${YELLOW}○ Paket kontrolü atlandı (CTFMON_SKIP_DEPS=1)${NC}"
        echo ""
        return
    fi

    echo -e "${YELLOW}📦 Gerekli paketler kontrol ediliyor...${NC}"
    echo ""

    local need_python=0 need_gtk=0 need_notify=0 need_cairo=0

    if command -v python3 >/dev/null 2>&1; then
        echo -e "${GREEN}✓ Python3 kurulu${NC}"
    else
        echo -e "${RED}✗ Python3 bulunamadı${NC}"
        need_python=1
    fi

    if [ "$need_python" -eq 0 ] && gtk_available; then
        echo -e "${GREEN}✓ python3-gi (GTK3) kurulu${NC}"
    else
        echo -e "${RED}✗ python3-gi (GTK3) bulunamadı${NC}"
        need_gtk=1
    fi

    if [ "$need_gtk" -eq 0 ] && python3 -c "import cairo; from gi.repository import cairo as _c" >/dev/null 2>&1; then
        echo -e "${GREEN}✓ python3-gi-cairo kurulu${NC}"
    else
        echo -e "${YELLOW}○ python3-gi-cairo bulunamadı (opsiyonel, tıklama geçirgen mod için)${NC}"
        need_cairo=1
    fi

    if command -v notify-send >/dev/null 2>&1; then
        echo -e "${GREEN}✓ notify-send kurulu${NC}"
    else
        echo -e "${YELLOW}○ notify-send bulunamadı (opsiyonel, bildirimler için)${NC}"
        need_notify=1
    fi
    echo ""

    if [ $((need_python + need_gtk + need_notify + need_cairo)) -eq 0 ]; then
        echo -e "${GREEN}✓ Tüm paketler mevcut!${NC}"
        echo ""
        return
    fi

    local pm="" pkgs=()
    if command -v apt-get >/dev/null 2>&1; then
        pm="apt"
        [ "$need_python" -eq 1 ] && pkgs+=(python3)
        [ "$need_gtk" -eq 1 ] && pkgs+=(python3-gi gir1.2-gtk-3.0)
        [ "$need_notify" -eq 1 ] && pkgs+=(libnotify-bin)
        [ "$need_cairo" -eq 1 ] && pkgs+=(python3-gi-cairo)
    elif command -v dnf >/dev/null 2>&1; then
        pm="dnf"
        [ "$need_python" -eq 1 ] && pkgs+=(python3)
        [ "$need_gtk" -eq 1 ] && pkgs+=(python3-gobject gtk3)
        [ "$need_notify" -eq 1 ] && pkgs+=(libnotify)
        [ "$need_cairo" -eq 1 ] && pkgs+=(python3-cairo)
    elif command -v pacman >/dev/null 2>&1; then
        pm="pacman"
        [ "$need_python" -eq 1 ] && pkgs+=(python)
        [ "$need_gtk" -eq 1 ] && pkgs+=(python-gobject gtk3)
        [ "$need_notify" -eq 1 ] && pkgs+=(libnotify)
        [ "$need_cairo" -eq 1 ] && pkgs+=(python-cairo)
    elif command -v zypper >/dev/null 2>&1; then
        pm="zypper"
        [ "$need_python" -eq 1 ] && pkgs+=(python3)
        [ "$need_gtk" -eq 1 ] && pkgs+=(python3-gobject python3-gobject-Gdk typelib-1_0-Gtk-3_0)
        [ "$need_notify" -eq 1 ] && pkgs+=(libnotify-tools)
        [ "$need_cairo" -eq 1 ] && pkgs+=(python3-cairo)
    fi

    if [ -z "$pm" ]; then
        if [ $((need_python + need_gtk)) -gt 0 ]; then
            die "Paket yöneticisi tanınmadı. Python3 ve PyGObject (GTK3) paketlerini elle kurup tekrar deneyin."
        fi
        echo -e "${YELLOW}Opsiyonel paketler olmadan devam ediliyor.${NC}"
        echo ""
        return
    fi

    echo -e "${YELLOW}⚠ Eksik paketler: ${pkgs[*]}${NC}"
    [ "$EUID" -ne 0 ] && echo -e "${CYAN}Kurmak için sudo yetkisi gerekiyor...${NC}"
    case "$pm" in
        apt)    as_root apt-get update && as_root apt-get install -y "${pkgs[@]}" ;;
        dnf)    as_root dnf install -y "${pkgs[@]}" ;;
        pacman) as_root pacman -S --needed --noconfirm "${pkgs[@]}" ;;
        zypper) as_root zypper --non-interactive install "${pkgs[@]}" ;;
    esac || {
        if [ $((need_python + need_gtk)) -gt 0 ]; then
            die "Paketler kurulamadı."
        fi
        echo -e "${YELLOW}Opsiyonel paketler kurulamadı, onlarsız devam ediliyor.${NC}"
    }

    gtk_available || die "GTK3 Python modülü yüklenemedi."
    echo ""
    echo -e "${GREEN}✓ Paketler kuruldu!${NC}"
    echo ""
}

download() {
    # download <url> <dosya>
    if command -v curl >/dev/null 2>&1; then
        curl -fsSL --retry 2 -o "$2" "$1"
    elif command -v wget >/dev/null 2>&1; then
        wget -q -O "$2" "$1"
    else
        die "Dosyaları indirmek için curl veya wget gerekli."
    fi
}

# Dosyaları yerel repodan (./install.sh) ya da GitHub'dan (curl | bash) alır.
fetch_sources() {
    local script_dir="" f
    if [ -n "${BASH_SOURCE[0]:-}" ] && [ -f "${BASH_SOURCE[0]}" ]; then
        script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
    fi

    if [ -n "$script_dir" ] && [ -f "$script_dir/src/ctf_vpn_overlay.py" ]; then
        echo -e "${CYAN}📂 Yerel kaynaklar kullanılıyor: $script_dir${NC}"
        SRC_DIR="$script_dir"
        return
    fi

    echo -e "${CYAN}⬇ Dosyalar indiriliyor ($REF)...${NC}"
    TMP_DIR="$(mktemp -d)"
    for f in "${FILES[@]}"; do
        mkdir -p "$TMP_DIR/$(dirname "$f")"
        download "$RAW_BASE/$f" "$TMP_DIR/$f" || die "$f indirilemedi"
        [ -s "$TMP_DIR/$f" ] || die "$f boş indi"
    done
    SRC_DIR="$TMP_DIR"
}

install_files() {
    echo -e "${CYAN}📝 Program dosyaları yükleniyor...${NC}"
    mkdir -p "$INSTALL_DIR" "$BIN_DIR"

    local f dest
    for f in "${FILES[@]}"; do
        dest="$INSTALL_DIR/$(basename "$f")"
        # Önce geçici ada kopyala, sonra taşı: çalışan bir ctfmon'u yarıda bozmaz.
        cp "$SRC_DIR/$f" "$dest.new"
        mv -f "$dest.new" "$dest"
    done
    chmod +x "$INSTALL_DIR/ctfmon" "$INSTALL_DIR/ctf_vpn_overlay.py" "$INSTALL_DIR/ctfmon_core.py"

    # Eski sürümden kalan dosyalar
    rm -f "$INSTALL_DIR/__pycache__"/*.pyc 2>/dev/null || true

    ln -sfn "$INSTALL_DIR/ctfmon" "$BIN_DIR/ctfmon"
    echo -e "${GREEN}✓ Dosyalar yüklendi (v$(cat "$INSTALL_DIR/VERSION"))${NC}"
    echo ""
}

setup_path() {
    case ":$PATH:" in
        *":$BIN_DIR:"*)
            return
            ;;
    esac

    echo -e "${CYAN}🔧 PATH ayarlanıyor...${NC}"
    local rc
    for rc in "$HOME/.bashrc" "$HOME/.zshrc"; do
        if [ -f "$rc" ] && ! grep -qF "$BIN_DIR" "$rc"; then
            {
                echo ""
                echo "# CTF VPN Monitor"
                echo "export PATH=\"\$PATH:$BIN_DIR\""
            } >> "$rc"
        fi
    done
    export PATH="$PATH:$BIN_DIR"
    echo -e "${GREEN}✓ PATH ayarlandı${NC}"
    echo ""
}

setup_autostart() {
    if [ "${CTFMON_NO_AUTOSTART:-0}" = "1" ]; then
        return
    fi
    mkdir -p "$AUTOSTART_DIR"
    cat > "$AUTOSTART_DIR/ctf-vpn-monitor.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=CTF VPN Monitor
Comment=VPN and target IP overlay
Exec="$BIN_DIR/ctfmon" start
Terminal=false
X-GNOME-Autostart-enabled=true
X-GNOME-Autostart-Delay=3
EOF
    echo -e "${GREEN}✓ Oturum açılışında otomatik başlatma ayarlandı${NC}"
}

start_if_graphical() {
    if [ "${CTFMON_NO_START:-0}" = "1" ]; then
        return
    fi
    if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
        "$BIN_DIR/ctfmon" restart || echo -e "${YELLOW}Overlay başlatılamadı; log: $INSTALL_DIR/ctf_vpn_monitor.log${NC}"
    else
        echo -e "${YELLOW}Grafik oturum bulunamadı; overlay sonraki masaüstü oturumunda başlayacak.${NC}"
    fi
}

finish() {
    echo ""
    echo -e "${GREEN}"
    cat << "EOF"
╔════════════════════════════════════════════════════╗
║                                                    ║
║           ✓ Kurulum Tamamlandı!                    ║
║                                                    ║
╚════════════════════════════════════════════════════╝
EOF
    echo -e "${NC}"

    echo -e "${CYAN}🚀 Hızlı Başlangıç:${NC}"
    echo ""
    echo -e "  ${YELLOW}# Komut bulunamazsa yeni terminal aç veya:${NC}"
    echo -e "  ${CYAN}source ~/.bashrc${NC}  # veya source ~/.zshrc"
    echo ""
    echo -e "  ${YELLOW}# Hedef ayarla, hostname'i /etc/hosts'a da yaz:${NC}"
    echo -e "  ${CYAN}ctfmon target -u 10.10.11.202 -n box.htb --hosts${NC}"
    echo ""
    echo -e "  ${YELLOW}# IP'leri shell değişkeni yap (\$LHOST, \$TARGET, \$IP):${NC}"
    echo -e "  ${CYAN}eval \"\$(ctfmon env)\"${NC}"
    echo ""
    echo -e "${BLUE}Daha fazla bilgi: ctfmon help${NC}"
    echo ""
}

main() {
    banner
    check_root
    check_dependencies
    fetch_sources
    install_files
    setup_path
    setup_autostart
    start_if_graphical
    finish
}

# Tüm script indirilmeden hiçbir şey çalışmasın diye en sonda çağrılır.
main "$@"
