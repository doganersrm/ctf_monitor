# Değişiklik Günlüğü

## 2.1.0

### Yeni
- **Hedefe erişim göstergesi:** ◉ erişilebilir, ✕ yanıt yok. Ping'e cevap vermeyen makineler için TCP yoklaması.
- **Bildirimler:** VPN koptu, yeniden bağlandı, VPN IP'si değişti; hedef yanıt vermiyor ya da tekrar erişilebilir.
- **Hostname desteği:** `ctfmon target -u IP -n box.htb`; overlay `box.htb (IP)` gösterir.
- **/etc/hosts yönetimi:** `--hosts` / `ctfmon hosts [--remove]`; yalnızca `# ctfmon` satırına dokunur, yedek alır.
- **Hedef geçmişi:** son 5 hedef; `ctfmon target --history` ve sağ tık menüsünde "Son Hedefler".
- **Ayarlar:** `ctfmon config` ile konum, kenar boşluğu, yazı boyutu, monitör, koyu zemin, tıklama geçirgenliği, erişim kontrolü ve bildirimler.
- **Tıklama geçirgen mod:** overlay altındaki pencereleri engellemez.
- **Gizle / göster:** `ctfmon toggle` (kısayol tuşuna atanabilir) ve menüde "Gizle".
- **Panel çıktısı:** `ctfmon status --short` (Polybar, Waybar, XFCE genmon, tmux) ve `ctfmon status --json`.
- `ctfmon env` artık `$DOMAIN` ve `$TARGET_HOSTS` de üretir.

### İyileştirmeler
- Ağ bilgileri ve erişim kontrolü arka plan thread'inde; arayüz donmaz.
- CLI değişiklikleri overlay'e sinyalle **anında** yansır (eskiden en geç 5 sn).
- Overlay panellerin (GNOME üst çubuğu vb.) altında kalmaz; konum çalışma alanına göre hesaplanır.
- Overlay stilleri artık menü ve diyalogları etkilemiyor.
- Hedef ayarlama diyaloğuna hostname alanı eklendi.

## 2.0.0

- Kod `src/` altında ayrı dosyalara bölündü; testler ve CI eklendi.
- `ctfmon target -u` çalışan overlay'e yeniden başlatmadan yansır.
- IP doğrulaması, güvenli config yazımı, markup kaçışı.
- VPN (`tun*`, `tap*`, `wg*`, `ppp*`) ve Local IP otomatik algılama; `ctfmon iface`.
- Wayland'de XWayland desteği, PID dosyası ile süreç yönetimi.
- `ctfmon env`, `ctfmon version`, sürüm kontrollü `ctfmon update`.
- apt, dnf, pacman, zypper desteği.
