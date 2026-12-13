#!/bin/bash
# bash -c '...' bloklarındaki $1 vb. bilerek tek tırnakta (alt kabukta açılır)
# shellcheck disable=SC2016
# CTF VPN Monitor - Testler
# Kullanım: ./test.sh
set -uo pipefail

cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
# GitHub web arayüzünden yüklenen dosyalar çalıştırma iznini kaybeder
chmod +x install.sh test.sh src/ctfmon src/ctf_vpn_overlay.py src/ctfmon_core.py 2>/dev/null

PASS=0
FAIL=0
SKIP=0
OUT="$(mktemp)"

ok()   { echo "   ✅ $*"; PASS=$((PASS + 1)); }
bad()  { echo "   ❌ $*"; FAIL=$((FAIL + 1)); }
skip() { echo "   ⏭  $*"; SKIP=$((SKIP + 1)); }

check() {
    # check "<açıklama>" komut...
    local desc="$1"; shift
    if "$@" >"$OUT" 2>&1; then ok "$desc"; else bad "$desc"; sed 's/^/      /' "$OUT"; fi
}

SHELL_FILES=(install.sh src/ctfmon test.sh)
PY_FILES=(src/ctfmon_core.py src/ctf_vpn_overlay.py tests/test_core.py)

echo "1️⃣  Söz dizimi"
for f in "${SHELL_FILES[@]}"; do check "bash -n $f" bash -n "$f"; done
for f in "${PY_FILES[@]}"; do check "py_compile $f" python3 -m py_compile "$f"; done
find . -name __pycache__ -type d -prune -exec rm -rf {} +
echo ""

echo "2️⃣  shellcheck"
if command -v shellcheck >/dev/null 2>&1; then
    for f in "${SHELL_FILES[@]}"; do check "shellcheck $f" shellcheck "$f"; done
else
    skip "shellcheck kurulu değil"
fi
echo ""

echo "3️⃣  Python birim testleri"
check "tests/test_core.py" python3 -m unittest -q tests/test_core.py
echo ""

# Testler gerçek HOME'a dokunmasın
SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"; rm -f "$OUT"' EXIT
export HOME="$SANDBOX/home"
mkdir -p "$HOME"
touch "$HOME/.bashrc"
unset DISPLAY WAYLAND_DISPLAY CTFMON_CONFIG CTFMON_STATE_DIR
CTFMON="$ROOT/src/ctfmon"
CFG="$HOME/.ctf_vpn_config.json"

echo "4️⃣  CLI"
check "target -u geçerli IP" "$CTFMON" target -u 10.10.11.202
check "config JSON geçerli ve doğru" python3 -c "import json,sys; assert json.load(open(sys.argv[1]))['target_ip']=='10.10.11.202'" "$CFG"
check "target (göster)" bash -c '[ "$("$1" target)" = "10.10.11.202" ]' _ "$CTFMON"
check "geçersiz IP reddedilir" bash -c '! "$1" target -u 999.1.1.1' _ "$CTFMON"
check "JSON enjeksiyonu reddedilir" bash -c '! "$1" target -u "1.2.3.4\", \"x\": \"y"' _ "$CTFMON"
check "red sonrası eski hedef korunur" bash -c '[ "$("$1" target)" = "10.10.11.202" ]' _ "$CTFMON"
check "iface vpn tun1" "$CTFMON" iface vpn tun1
check "iface ayarı hedefi silmez" python3 -c "import json,sys; d=json.load(open(sys.argv[1])); assert d['target_ip']=='10.10.11.202' and d['vpn_interface']=='tun1', d" "$CFG"
check "iface vpn auto" "$CTFMON" iface vpn auto
check "geçersiz arayüz adı reddedilir" bash -c '! "$1" iface vpn "a;b"' _ "$CTFMON"
check "env TARGET/IP üretir" bash -c 'eval "$("$1" env)" && [ "$TARGET" = "10.10.11.202" ] && [ "$IP" = "$TARGET" ]' _ "$CTFMON"
check "status çalışır" "$CTFMON" status
check "target --clear" "$CTFMON" target --clear
check "temizlenince target hata döner" bash -c '! "$1" target' _ "$CTFMON"
check "grafik oturum yokken start hata verir" bash -c '! "$1" start' _ "$CTFMON"
check "stop (çalışmıyorken) sorunsuz" "$CTFMON" stop
check "toggle overlay yokken hata döner" bash -c '! "$1" toggle' _ "$CTFMON"
echo ""

echo "4️⃣ b Hostname, geçmiş, hosts, config"
HOSTS="$SANDBOX/hosts"
printf '127.0.0.1\tlocalhost\n10.0.0.5 old.htb\n' > "$HOSTS"
export CTFMON_HOSTS_FILE="$HOSTS"
check "target -u IP -n HOST" "$CTFMON" target -u 10.10.11.202 -n box.htb
check "target -n alt alan adı ekler" "$CTFMON" target -n dev.box.htb
check "hostname'ler kaydedildi" bash -c '[ "$("$1" target | tail -1)" = "box.htb dev.box.htb" ]' _ "$CTFMON"
check "geçersiz hostname reddedilir" bash -c '! "$1" target -n "a b"' _ "$CTFMON"
check "hosts kaydı eklenir" bash -c '"$1" hosts && grep -q "^10.10.11.202	box.htb dev.box.htb	# ctfmon$" "$2" && grep -q "old.htb" "$2"' _ "$CTFMON" "$HOSTS"
check "hosts yedeği alındı" test -f "$HOSTS.ctfmon.bak"
check "hosts tekrar çalışınca kopya oluşmaz" bash -c '"$1" hosts && [ "$(grep -c "# ctfmon" "$2")" = 1 ]' _ "$CTFMON" "$HOSTS"
check "yeni hedef + --hosts eski kaydı değiştirir" bash -c '"$1" target -u 10.10.11.50 -n two.htb --hosts && grep -q "^10.10.11.50	two.htb" "$2" && ! grep -q box.htb "$2"' _ "$CTFMON" "$HOSTS"
check "geçmiş iki hedefi listeler" bash -c '"$1" target --history | grep -q "10.10.11.202  box.htb dev.box.htb"' _ "$CTFMON"
check "geçmişteki hedefe dönünce hostname'ler gelir" bash -c '"$1" target -u 10.10.11.202 >/dev/null && "$1" target | grep -q box.htb' _ "$CTFMON"
check "env DOMAIN üretir" bash -c 'eval "$("$1" env)" && [ "$DOMAIN" = "box.htb" ]' _ "$CTFMON"
check "status --short" bash -c '"$1" status --short | grep -q "| T box.htb 10.10.11.202$"' _ "$CTFMON"
check "status --json geçerli JSON" bash -c '"$1" status --json | python3 -c "import json,sys; d=json.load(sys.stdin); assert d[\"names\"]==[\"box.htb\",\"dev.box.htb\"] and \"reachable\" in d"' _ "$CTFMON"
check "hosts --remove yalnızca ctfmon satırını siler" bash -c '"$1" hosts --remove && [ "$(cat "$2")" = "$(printf "127.0.0.1\tlocalhost\n10.0.0.5 old.htb")" ]' _ "$CTFMON" "$HOSTS"
unset CTFMON_HOSTS_FILE
check "config listesi" bash -c '"$1" config | grep -q "^font_size"' _ "$CTFMON"
check "config değer ayarlar" bash -c '"$1" config position bottom-right && [ "$("$1" config position)" = bottom-right ]' _ "$CTFMON"
check "config geçersiz değeri reddeder" bash -c '! "$1" config font_size 99 && ! "$1" config position middle && ! "$1" config nope 1' _ "$CTFMON"
check "config --reset" bash -c '"$1" config position --reset >/dev/null && [ "$("$1" config position)" = top-center ]' _ "$CTFMON"
check "version" bash -c '[ "$("$1" version)" = "$(cat VERSION)" ]' _ "$CTFMON"
check "bilinmeyen komut hata döner" bash -c '! "$1" foo' _ "$CTFMON"
echo ""

echo "5️⃣  Kurulum / kaldırma (yerel kaynakla, sandbox HOME)"
export CTFMON_SKIP_DEPS=1
check "install.sh" bash ./install.sh
check "dosyalar kuruldu" test -x "$HOME/.ctf-vpn-monitor/ctfmon" -a -f "$HOME/.ctf-vpn-monitor/ctfmon_core.py" -a -f "$HOME/.ctf-vpn-monitor/VERSION"
check "ctfmon symlink" test -L "$HOME/.local/bin/ctfmon"
check "autostart dosyası" grep -q 'ctfmon" start' "$HOME/.config/autostart/ctf-vpn-monitor.desktop"
check "PATH .bashrc'ye eklendi" grep -q '^# CTF VPN Monitor$' "$HOME/.bashrc"
check "kurulu ctfmon çalışır" "$HOME/.local/bin/ctfmon" target -u 10.10.10.10
check "tekrar kurulum PATH'i çoğaltmaz" bash -c './install.sh >/dev/null && [ "$(grep -c "^# CTF VPN Monitor$" "$HOME/.bashrc")" = 1 ]'
check "kurulu sürüm doğru" bash -c '[ "$("$HOME/.local/bin/ctfmon" version)" = "$(cat VERSION)" ]'
check "uninstall" "$HOME/.local/bin/ctfmon" uninstall
check "her şey kaldırıldı" bash -c '[ ! -e "$HOME/.ctf-vpn-monitor" ] && [ ! -e "$HOME/.local/bin/ctfmon" ] && [ ! -e "$HOME/.ctf_vpn_config.json" ] && [ ! -e "$HOME/.config/autostart/ctf-vpn-monitor.desktop" ]'
check "PATH satırları temizlendi" bash -c '! grep -q "CTF VPN Monitor\|\.local/bin" "$HOME/.bashrc"'
unset CTFMON_SKIP_DEPS
echo ""

echo "6️⃣  Overlay duman testi (Xvfb)"
if command -v xvfb-run >/dev/null 2>&1 \
    && python3 -c "import gi; gi.require_version('Gtk', '3.0'); from gi.repository import Gtk" >/dev/null 2>&1; then
    echo '{"target_ip": "10.10.11.202"}' > "$CFG"
    # 7 sn çalışsın: en az bir periyodik güncelleme tetiklenir; çökmeden ayakta kalmalı (timeout → 124)
    # NO_AT_BRIDGE=1: Xvfb'de erişilebilirlik (AT-SPI) servisi yok; GTK'nin zararsız
    # "dbind-WARNING ... AT-SPI" uyarısını basmasını engeller.
    NO_AT_BRIDGE=1 xvfb-run -a timeout 7 python3 src/ctf_vpn_overlay.py >"$SANDBOX/overlay.log" 2>&1
    rc=$?
    # Yedek önlem: yine de basılırsa AT-SPI/dbind satırlarını uyarı taramasından çıkar
    if [ "$rc" -eq 124 ] && grep -q "başlatıldı" "$SANDBOX/overlay.log" \
        && ! grep -viE "dbind-WARNING|AT-SPI" "$SANDBOX/overlay.log" | grep -qiE "traceback|warning|critical"; then
        ok "overlay açılıp çalışmaya devam etti"
    else
        bad "overlay çöktü (çıkış kodu $rc)"
        sed 's/^/      /' "$SANDBOX/overlay.log"
    fi
else
    skip "xvfb-run veya python3-gi (GTK3) yok"
fi
echo ""

echo "════════════════════════════════════════════"
echo "Sonuç: $PASS başarılı, $FAIL başarısız, $SKIP atlandı"
[ "$FAIL" -eq 0 ]
