#!/usr/bin/env python3
"""
CTF VPN Monitor - Always-on-top Overlay Edition
Ekranın üst ortasında her zaman görünür.
"""

import os
import subprocess
import sys

# GTK3'te Wayland altında pencere konumlandırma ve "her zaman üstte" çalışmaz;
# XWayland (x11 backend) üzerinden çalıştırıyoruz. Kullanıcı açıkça bir
# GDK_BACKEND belirlediyse ona dokunmuyoruz.
if os.environ.get("WAYLAND_DISPLAY") and "GDK_BACKEND" not in os.environ:
    os.environ["GDK_BACKEND"] = "x11"

import gi  # noqa: E402

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

import ctfmon_core as core  # noqa: E402

UPDATE_INTERVAL_SECONDS = 5

COLORS = {
    "vpn": "#00ff00",
    "vpn_down": "#ff3333",
    "local": "#00aaff",
    "target": "#ffaa00",
    "empty": "#666666",
}


def notify(title, message, timeout_ms=2000):
    """notify-send yoksa veya hata verirse sessizce geçer."""
    try:
        subprocess.run(
            ["notify-send", "-t", str(timeout_ms), title, message],
            timeout=2,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def markup(color, text):
    return f'<span foreground="{color}">{GLib.markup_escape_text(text)}</span>'


class CTFVPNOverlay:
    def __init__(self):
        self.config = core.load_config()
        self.config_mtime = core.config_mtime()
        self.info = {"vpn": None, "local": None, "target": core.get_target(self.config)}
        self._last_snapshot = None

        self.window = Gtk.Window()
        self.window.set_decorated(False)
        self.window.set_keep_above(True)
        self.window.set_accept_focus(False)
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.stick()
        self.window.set_type_hint(Gdk.WindowTypeHint.DOCK)
        self.window.set_app_paintable(True)

        screen = self.window.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.window.set_visual(visual)

        css_provider = Gtk.CssProvider()
        css_provider.load_from_data(b"""
            window {
                background-color: rgba(0, 0, 0, 0);
            }
            box {
                padding: 4px 10px;
            }
            label {
                color: #ffffff;
                font-family: "Monospace", "Courier New", monospace;
                font-size: 14px;
                font-weight: bold;
                text-shadow: 2px 2px 4px rgba(0, 0, 0, 0.9);
            }
            label.separator {
                color: #888888;
                padding: 0px 6px;
            }
        """)
        Gtk.StyleContext.add_provider_for_screen(
            screen, css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)

        self.vpn_label = Gtk.Label()
        self.local_label = Gtk.Label()
        self.target_label = Gtk.Label()
        for index, label in enumerate((self.vpn_label, self.local_label, self.target_label)):
            if index:
                sep = Gtk.Label(label="│")
                sep.get_style_context().add_class("separator")
                hbox.pack_start(sep, False, False, 4)
            hbox.pack_start(label, False, False, 0)

        event_box = Gtk.EventBox()
        event_box.add(hbox)
        event_box.connect("button-press-event", self.on_click)

        self.window.add(event_box)
        self.create_menu()
        self.update_info()
        self.window.show_all()
        GLib.idle_add(self.position_window)

        GLib.timeout_add_seconds(UPDATE_INTERVAL_SECONDS, self.update_info)
        screen.connect("size-changed", lambda s: self.position_window())
        screen.connect("monitors-changed", lambda s: self.position_window())

        print("✓ CTF VPN Overlay başlatıldı!")
        print("  Ekranın üst ortasında görmelisiniz")
        print("  Sağ tık: Menü | IP üzerinde sol tık: Kopyala")
        sys.stdout.flush()

    # ------------------------------------------------------------------ #
    # Konum
    # ------------------------------------------------------------------ #

    def position_window(self):
        display = Gdk.Display.get_default()
        monitor = display.get_primary_monitor() or display.get_monitor(0)
        if monitor is None:
            return False
        geometry = monitor.get_geometry()
        width, _ = self.window.get_size()
        x = geometry.x + (geometry.width - width) // 2
        y = geometry.y + 5
        self.window.move(x, y)
        return False

    # ------------------------------------------------------------------ #
    # Menü ve tıklama
    # ------------------------------------------------------------------ #

    def create_menu(self):
        self.menu = Gtk.Menu()

        title = Gtk.MenuItem(label="═══ CTF VPN Monitor ═══")
        title.set_sensitive(False)
        self.menu.append(title)
        self.menu.append(Gtk.SeparatorMenuItem())

        copy_menu = Gtk.MenuItem(label="📋 Kopyala")
        copy_submenu = Gtk.Menu()
        for ip_type, text in (("vpn", "VPN IP"), ("local", "Local IP"), ("target", "Target IP")):
            item = Gtk.MenuItem(label=text)
            item.connect("activate", lambda w, t=ip_type: self.copy_to_clipboard(t))
            copy_submenu.append(item)
        copy_menu.set_submenu(copy_submenu)
        self.menu.append(copy_menu)
        self.menu.append(Gtk.SeparatorMenuItem())

        set_target = Gtk.MenuItem(label="⚙️  Hedef IP Ayarla...")
        set_target.connect("activate", self.set_target_ip)
        self.menu.append(set_target)

        clear_target = Gtk.MenuItem(label="🗑️  Hedef IP Temizle")
        clear_target.connect("activate", self.clear_target_ip)
        self.menu.append(clear_target)

        self.menu.append(Gtk.SeparatorMenuItem())

        refresh = Gtk.MenuItem(label="🔄 Yenile")
        refresh.connect("activate", self.force_update)
        self.menu.append(refresh)

        fix_pos = Gtk.MenuItem(label="📍 Pozisyonu Düzelt")
        fix_pos.connect("activate", lambda w: self.position_window())
        self.menu.append(fix_pos)

        self.menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="❌ Çıkış")
        quit_item.connect("activate", self.quit)
        self.menu.append(quit_item)

        self.menu.show_all()

    def on_click(self, widget, event):
        if event.button == 3:
            self.menu.popup_at_pointer(event)
            return True
        if event.button == 1:
            # Etiketlerin gerçek konumlarını kullan; pencere yeniden boyutlansa da
            # tıklanan VPN, Local veya Target alanı doğru eşleşsin.
            for ip_type, label in (
                ("vpn", self.vpn_label),
                ("local", self.local_label),
                ("target", self.target_label),
            ):
                position = label.translate_coordinates(widget, 0, 0)
                if position is None:
                    continue
                x, y = position
                if (x <= event.x < x + label.get_allocated_width()
                        and y <= event.y < y + label.get_allocated_height()):
                    self.copy_to_clipboard(ip_type)
                    return True
            return True
        return False

    def copy_to_clipboard(self, ip_type):
        ip = self.info.get(ip_type)
        if not ip:
            return
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(ip, -1)
        clipboard.store()
        print(f"✓ {ip} panoya kopyalandı")
        notify("Kopyalandı", f"{ip_type.upper()}: {ip}")

    # ------------------------------------------------------------------ #
    # Güncelleme
    # ------------------------------------------------------------------ #

    def reload_config_if_changed(self):
        """`ctfmon target -u` gibi dışarıdan yapılan değişiklikleri yakalar."""
        mtime = core.config_mtime()
        if mtime != self.config_mtime:
            self.config_mtime = mtime
            self.config = core.load_config()

    def update_info(self):
        self.reload_config_if_changed()
        self.info = core.get_addresses(self.config)
        vpn, local, target = self.info["vpn"], self.info["local"], self.info["target"]

        if vpn:
            self.vpn_label.set_markup(markup(COLORS["vpn"], f"● VPN: {vpn}"))
        else:
            self.vpn_label.set_markup(markup(COLORS["vpn_down"], "● VPN: Bağlı değil"))

        self.local_label.set_markup(
            markup(COLORS["local"], f"■ Local: {local}") if local
            else markup(COLORS["empty"], "■ Local: --")
        )
        self.target_label.set_markup(
            markup(COLORS["target"], f"▸ Target: {target}") if target
            else markup(COLORS["empty"], "▸ Target: --")
        )

        # Metin değiştiyse genişlik de değişmiş olabilir; pencereyi küçült ve ortala.
        snapshot = (vpn, local, target)
        if snapshot != self._last_snapshot:
            self._last_snapshot = snapshot
            self.window.resize(1, 1)
            GLib.idle_add(self.position_window)
        return True

    def force_update(self, widget=None):
        self.update_info()
        notify("CTF VPN Monitor", "Güncellendi", 1000)

    # ------------------------------------------------------------------ #
    # Hedef IP
    # ------------------------------------------------------------------ #

    def set_target_ip(self, widget):
        dialog = Gtk.Dialog(title="Hedef IP Ayarla", transient_for=self.window, flags=0)
        dialog.add_buttons(
            "_İptal", Gtk.ResponseType.CANCEL,
            "_Tamam", Gtk.ResponseType.OK,
        )
        dialog.set_default_size(350, 120)
        dialog.set_keep_above(True)

        content = dialog.get_content_area()
        content.set_spacing(10)
        content.set_border_width(15)

        label = Gtk.Label()
        label.set_markup("<b>Hedef IP adresini girin:</b>")
        content.add(label)

        entry = Gtk.Entry()
        entry.set_text(self.info.get("target") or "")
        entry.set_width_chars(20)
        entry.set_activates_default(True)
        content.add(entry)

        dialog.set_default_response(Gtk.ResponseType.OK)
        dialog.show_all()

        while dialog.run() == Gtk.ResponseType.OK:
            try:
                new_ip = core.set_target(entry.get_text())
            except ValueError:
                error = Gtk.MessageDialog(
                    transient_for=dialog,
                    flags=0,
                    message_type=Gtk.MessageType.ERROR,
                    buttons=Gtk.ButtonsType.OK,
                    text="Geçersiz IP adresi!",
                )
                error.format_secondary_text("Örnek: 10.10.11.202")
                error.run()
                error.destroy()
                continue
            except OSError as exc:
                notify("CTF VPN Monitor", f"Config kaydedilemedi: {exc}")
                break
            self.update_info()
            notify("Hedef IP Ayarlandı", new_ip)
            print(f"✓ Hedef IP: {new_ip}")
            break

        dialog.destroy()

    def clear_target_ip(self, widget):
        try:
            core.clear_target()
        except OSError as exc:
            notify("CTF VPN Monitor", f"Config kaydedilemedi: {exc}")
            return
        self.update_info()
        notify("Hedef IP Temizlendi", "Target IP sıfırlandı")
        print("✓ Hedef IP temizlendi")

    def quit(self, widget):
        print("CTF VPN Overlay kapatılıyor...")
        Gtk.main_quit()


def main():
    if os.geteuid() == 0:
        print("⚠ Root olarak çalışıyorsunuz!")
        print("  Not: Overlay root olarak da çalışır ama bazı özellikler kısıtlı olabilir.")

    CTFVPNOverlay()
    try:
        Gtk.main()
    except KeyboardInterrupt:
        print("\nKapatılıyor...")


if __name__ == "__main__":
    main()
