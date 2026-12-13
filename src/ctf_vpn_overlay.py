#!/usr/bin/env python3
"""
CTF VPN Monitor - Always-on-top Overlay Edition

Sinyaller:
  SIGUSR1  config'i hemen yeniden oku ve bilgileri yenile (ctfmon her değişiklikte gönderir)
  SIGUSR2  overlay'i gizle / göster (ctfmon toggle)
"""

import os
import signal
import subprocess
import sys
import threading
import time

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

try:
    import cairo  # python3-cairo; yalnızca tıklama geçirgenliği için
except ImportError:  # pragma: no cover - dağıtıma bağlı
    cairo = None

UPDATE_INTERVAL_SECONDS = 5
CONFIG_POLL_SECONDS = 2

COLORS = {
    "vpn": "#00ff00",
    "vpn_down": "#ff3333",
    "local": "#00aaff",
    "target": "#ffaa00",
    "empty": "#666666",
    "up": "#00ff00",
    "down": "#ff3333",
    "unknown": "#888888",
}

POSITION_LABELS = {
    "top-center": "Üst orta",
    "top-left": "Sol üst",
    "top-right": "Sağ üst",
    "bottom-center": "Alt orta",
    "bottom-left": "Sol alt",
    "bottom-right": "Sağ alt",
}

CSS_TEMPLATE = """
window#ctfmon-window {{
    background-color: rgba(0, 0, 0, 0);
}}
#ctfmon-bar {{
    padding: 4px 10px;
    border-radius: 8px;
    background-color: {background};
}}
#ctfmon-bar label {{
    color: #ffffff;
    font-family: "Monospace", "Courier New", monospace;
    font-size: {font_size}px;
    font-weight: bold;
    text-shadow: 2px 2px 4px rgba(0, 0, 0, 0.9);
}}
#ctfmon-bar label.separator {{
    color: #888888;
    padding: 0px 6px;
}}
"""


def notify(title, message, timeout_ms=3000, urgency="normal"):
    """notify-send yoksa veya hata verirse sessizce geçer."""
    try:
        subprocess.run(
            ["notify-send", "-u", urgency, "-t", str(timeout_ms), "-a", "CTF VPN Monitor", title, message],
            timeout=2,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def markup(color, text):
    return f'<span foreground="{color}">{GLib.markup_escape_text(text)}</span>'


class Poller(threading.Thread):
    """Ağ bilgilerini ve hedefe erişimi arka planda toplar; arayüzü dondurmaz."""

    def __init__(self, overlay):
        super().__init__(daemon=True)
        self.overlay = overlay
        self.wake = threading.Event()
        self.last_ping = 0.0
        self.last_target = None
        self.reachable = None

    def run(self):
        while True:
            config = self.overlay.config
            try:
                state = core.get_addresses(config)
            except Exception as exc:  # thread ölmesin
                print(f"⚠ Bilgi alınamadı: {exc}", file=sys.stderr)
                state = {"vpn": None, "local": None, "target": "", "names": []}

            target = state["target"]
            if target != self.last_target:
                self.last_target = target
                self.reachable = None
                self.last_ping = 0.0
                state["reachable"] = None
                GLib.idle_add(self.overlay.apply_state, dict(state))

            if not target or not core.get_setting(config, "ping"):
                self.reachable = None
            elif time.monotonic() - self.last_ping >= core.get_setting(config, "ping_interval"):
                self.last_ping = time.monotonic()
                self.reachable = core.check_reachable(target)
            state["reachable"] = self.reachable

            GLib.idle_add(self.overlay.apply_state, state)
            self.wake.wait(UPDATE_INTERVAL_SECONDS)
            self.wake.clear()

    def refresh(self, force_ping=False):
        if force_ping:
            self.last_ping = 0.0
        self.wake.set()


class CTFVPNOverlay:
    def __init__(self):
        self.config = core.load_config()
        self.config_mtime = core.config_mtime()
        self.info = {"vpn": None, "local": None, "target": "", "names": [], "reachable": None}
        self.hidden = False
        self._last_snapshot = None
        self._seen_first_state = False
        self._applied_click_through = None
        self._updating_menu = False

        self.window = Gtk.Window()
        self.window.set_name("ctfmon-window")
        self.window.set_title("CTF VPN Monitor")
        self.window.set_decorated(False)
        self.window.set_keep_above(True)
        self.window.set_accept_focus(False)
        self.window.set_skip_taskbar_hint(True)
        self.window.set_skip_pager_hint(True)
        self.window.set_resizable(False)
        self.window.stick()
        self.window.set_type_hint(Gdk.WindowTypeHint.DOCK)
        self.window.set_app_paintable(True)

        screen = self.window.get_screen()
        visual = screen.get_rgba_visual()
        if visual:
            self.window.set_visual(visual)

        self.css_provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(
            screen, self.css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        hbox.set_name("ctfmon-bar")

        self.vpn_label = Gtk.Label()
        self.local_label = Gtk.Label()
        self.target_label = Gtk.Label()
        self.reach_label = Gtk.Label()
        for index, label in enumerate((self.vpn_label, self.local_label, self.target_label)):
            if index:
                sep = Gtk.Label(label="│")
                sep.get_style_context().add_class("separator")
                hbox.pack_start(sep, False, False, 4)
            hbox.pack_start(label, False, False, 0)
        hbox.pack_start(self.reach_label, False, False, 6)

        event_box = Gtk.EventBox()
        event_box.set_visible_window(False)
        event_box.add(hbox)
        event_box.connect("button-press-event", self.on_click)

        self.window.add(event_box)
        self.create_menu()
        self.apply_config()
        self.render()
        self.window.show_all()
        self.window.connect("size-allocate", lambda *a: self.position_window())
        self.apply_click_through()
        GLib.idle_add(self.position_window)

        screen.connect("size-changed", lambda s: self.position_window())
        screen.connect("monitors-changed", lambda s: self.position_window())
        GLib.timeout_add_seconds(CONFIG_POLL_SECONDS, self.reload_config_if_changed)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR1, self.on_reload_signal)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGUSR2, self.on_toggle_signal)
        for sig in (signal.SIGTERM, signal.SIGINT):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self.on_quit_signal)

        self.poller = Poller(self)
        self.poller.start()

        print("✓ CTF VPN Overlay başlatıldı!")
        print("  Sağ tık: Menü | IP üzerinde sol tık: Kopyala")
        sys.stdout.flush()

    # ------------------------------------------------------------------ #
    # Config ve görünüm
    # ------------------------------------------------------------------ #

    def setting(self, key):
        return core.get_setting(self.config, key)

    def apply_config(self):
        background = "rgba(0, 0, 0, 0.65)" if self.setting("background") == "dark" else "rgba(0, 0, 0, 0)"
        css = CSS_TEMPLATE.format(font_size=self.setting("font_size"), background=background)
        self.css_provider.load_from_data(css.encode("utf-8"))
        self.rebuild_history_menu()
        self.sync_menu_state()
        if self.window.get_realized():
            self.apply_click_through()
            self.window.resize(1, 1)
            GLib.idle_add(self.position_window)

    def reload_config(self):
        self.config_mtime = core.config_mtime()
        self.config = core.load_config()
        self.apply_config()
        self.poller.refresh(force_ping=True)

    def reload_config_if_changed(self):
        """`ctfmon target -u` gibi dışarıdan yapılan değişiklikleri yakalar (sinyal gelmese bile)."""
        if core.config_mtime() != self.config_mtime:
            self.reload_config()
        return True

    def apply_click_through(self):
        enabled = self.setting("click_through")
        if enabled == self._applied_click_through:
            return
        if enabled:
            if cairo is None:
                print("⚠ Tıklama geçirgenliği için python3-cairo (python3-gi-cairo) gerekli", file=sys.stderr)
                return
            self.window.input_shape_combine_region(cairo.Region())
        else:
            self.window.input_shape_combine_region(None)
        self._applied_click_through = enabled

    def position_window(self):
        display = Gdk.Display.get_default()
        monitor = None
        choice = self.setting("monitor")
        if isinstance(choice, int) and choice < display.get_n_monitors():
            monitor = display.get_monitor(choice)
        monitor = monitor or display.get_primary_monitor() or display.get_monitor(0)
        if monitor is None:
            return False
        area = monitor.get_workarea()  # paneller (ör. GNOME üst çubuğu) hariç alan
        width, height = self.window.get_size()
        margin = self.setting("margin")
        vertical, horizontal = self.setting("position").split("-")

        if horizontal == "left":
            x = area.x + margin
        elif horizontal == "right":
            x = area.x + area.width - width - margin
        else:
            x = area.x + (area.width - width) // 2
        y = area.y + margin if vertical == "top" else area.y + area.height - height - margin

        if self.window.get_position() != (x, y):
            self.window.move(x, y)
        return False

    def set_hidden(self, hidden):
        self.hidden = hidden
        if hidden:
            self.window.hide()
        else:
            self.window.show_all()
            self._applied_click_through = None
            self.apply_click_through()
            GLib.idle_add(self.position_window)

    # ------------------------------------------------------------------ #
    # Sinyaller
    # ------------------------------------------------------------------ #

    def on_reload_signal(self):
        self.reload_config()
        return True

    def on_toggle_signal(self):
        self.set_hidden(not self.hidden)
        return True

    def on_quit_signal(self):
        Gtk.main_quit()
        return False

    # ------------------------------------------------------------------ #
    # Menü
    # ------------------------------------------------------------------ #

    def create_menu(self):
        self.menu = Gtk.Menu()

        title = Gtk.MenuItem(label="═══ CTF VPN Monitor ═══")
        title.set_sensitive(False)
        self.menu.append(title)
        self.menu.append(Gtk.SeparatorMenuItem())

        copy_menu = Gtk.MenuItem(label="📋 Kopyala")
        copy_submenu = Gtk.Menu()
        for ip_type, text in (("vpn", "VPN IP"), ("local", "Local IP"), ("target", "Target IP"), ("names", "Hostname")):
            item = Gtk.MenuItem(label=text)
            item.connect("activate", lambda w, t=ip_type: self.copy_to_clipboard(t))
            copy_submenu.append(item)
        copy_menu.set_submenu(copy_submenu)
        self.menu.append(copy_menu)
        self.menu.append(Gtk.SeparatorMenuItem())

        set_target = Gtk.MenuItem(label="⚙️  Hedef Ayarla...")
        set_target.connect("activate", self.set_target_dialog)
        self.menu.append(set_target)

        self.history_item = Gtk.MenuItem(label="🕘 Son Hedefler")
        self.menu.append(self.history_item)

        clear_target = Gtk.MenuItem(label="🗑️  Hedefi Temizle")
        clear_target.connect("activate", self.clear_target_ip)
        self.menu.append(clear_target)

        self.menu.append(Gtk.SeparatorMenuItem())

        refresh = Gtk.MenuItem(label="🔄 Yenile")
        refresh.connect("activate", self.force_update)
        self.menu.append(refresh)

        position_item = Gtk.MenuItem(label="📍 Konum")
        position_menu = Gtk.Menu()
        group = None
        self.position_items = {}
        for value in core.POSITIONS:
            item = Gtk.RadioMenuItem.new_with_label_from_widget(group, POSITION_LABELS[value])
            group = group or item
            item.connect("toggled", self.on_position_toggled, value)
            position_menu.append(item)
            self.position_items[value] = item
        position_item.set_submenu(position_menu)
        self.menu.append(position_item)

        self.dark_item = Gtk.CheckMenuItem(label="🌑 Koyu Zemin")
        self.dark_item.connect("toggled", self.on_check_toggled, "background", ("dark", "none"))
        self.menu.append(self.dark_item)

        self.ping_item = Gtk.CheckMenuItem(label="📡 Hedefe Erişimi Kontrol Et")
        self.ping_item.connect("toggled", self.on_check_toggled, "ping", ("true", "false"))
        self.menu.append(self.ping_item)

        click_through = Gtk.MenuItem(label="🖱️  Tıklamaları Alttaki Pencereye Geçir")
        click_through.connect("activate", self.enable_click_through)
        self.menu.append(click_through)

        hide = Gtk.MenuItem(label="🙈 Gizle")
        hide.connect("activate", self.hide_from_menu)
        self.menu.append(hide)

        self.menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="❌ Çıkış")
        quit_item.connect("activate", self.quit)
        self.menu.append(quit_item)

        self.menu.show_all()

    def rebuild_history_menu(self):
        submenu = Gtk.Menu()
        history = core.get_history(self.config)
        current = core.get_target(self.config)
        for entry in history:
            label = core.target_label(entry["ip"], entry["names"][:1])
            item = Gtk.MenuItem(label=("● " if entry["ip"] == current else "   ") + label)
            item.connect("activate", lambda w, ip=entry["ip"]: self.save_target(ip, None))
            submenu.append(item)
        if not history:
            empty = Gtk.MenuItem(label="(boş)")
            empty.set_sensitive(False)
            submenu.append(empty)
        submenu.show_all()
        self.history_item.set_submenu(submenu)

    def sync_menu_state(self):
        self._updating_menu = True
        try:
            self.position_items[self.setting("position")].set_active(True)
            self.dark_item.set_active(self.setting("background") == "dark")
            self.ping_item.set_active(self.setting("ping"))
        finally:
            self._updating_menu = False

    def change_setting(self, key, value):
        try:
            core.set_setting(key, value)
        except (OSError, ValueError) as exc:
            notify("CTF VPN Monitor", f"Ayar kaydedilemedi: {exc}")
            return
        self.reload_config()

    def on_position_toggled(self, item, value):
        if item.get_active() and not self._updating_menu:
            self.change_setting("position", value)

    def on_check_toggled(self, item, key, values):
        if not self._updating_menu:
            self.change_setting(key, values[0] if item.get_active() else values[1])

    def enable_click_through(self, widget):
        notify("Tıklama geçirgen mod açık",
               "Overlay artık tıklamaları alttaki pencereye geçirir.\n"
               "Kapatmak için: ctfmon config click_through false", 6000)
        self.change_setting("click_through", "true")

    def hide_from_menu(self, widget):
        notify("Overlay gizlendi", "Tekrar göstermek için: ctfmon toggle", 4000)
        self.set_hidden(True)

    # ------------------------------------------------------------------ #
    # Tıklama ve kopyalama
    # ------------------------------------------------------------------ #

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
        if ip_type == "names":
            value = " ".join(self.info.get("names") or [])
        else:
            value = self.info.get(ip_type)
        if not value:
            return
        clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        clipboard.set_text(value, -1)
        clipboard.store()
        print(f"✓ {value} panoya kopyalandı")
        notify("Kopyalandı", f"{ip_type.upper()}: {value}", 2000)

    # ------------------------------------------------------------------ #
    # Durum
    # ------------------------------------------------------------------ #

    def apply_state(self, state):
        """Poller'dan gelen sonucu uygular (ana thread'de çalışır)."""
        previous = self.info
        self.info = state
        if self._seen_first_state and self.setting("notify"):
            self.notify_changes(previous, state)
        self._seen_first_state = True
        self.render()
        return False

    def notify_changes(self, old, new):
        if old["vpn"] and not new["vpn"]:
            notify("⚠ VPN bağlantısı koptu!", f"{old['vpn']} artık yok", 8000, "critical")
        elif not old["vpn"] and new["vpn"]:
            notify("VPN bağlandı", new["vpn"])
        elif old["vpn"] and new["vpn"] and old["vpn"] != new["vpn"]:
            notify("VPN IP değişti", f"{old['vpn']} → {new['vpn']}\nPayload'lardaki LHOST'u güncelleyin!", 8000)

        if old["target"] == new["target"] and new["target"]:
            label = core.target_label(new["target"], new["names"][:1])
            if old.get("reachable") is True and new.get("reachable") is False:
                notify("Hedef yanıt vermiyor", label, 6000, "critical")
            elif old.get("reachable") is False and new.get("reachable") is True:
                notify("Hedef tekrar erişilebilir", label)

    def render(self):
        vpn, local, target = self.info["vpn"], self.info["local"], self.info["target"]
        names = self.info.get("names") or []
        reachable = self.info.get("reachable")

        if vpn:
            self.vpn_label.set_markup(markup(COLORS["vpn"], f"● VPN: {vpn}"))
        else:
            self.vpn_label.set_markup(markup(COLORS["vpn_down"], "● VPN: Bağlı değil"))

        self.local_label.set_markup(
            markup(COLORS["local"], f"■ Local: {local}") if local
            else markup(COLORS["empty"], "■ Local: --")
        )
        self.target_label.set_markup(
            markup(COLORS["target"], f"▸ Target: {core.target_label(target, names[:1])}") if target
            else markup(COLORS["empty"], "▸ Target: --")
        )

        show_reach = bool(target) and self.setting("ping")
        if show_reach:
            color = {True: COLORS["up"], False: COLORS["down"]}.get(reachable, COLORS["unknown"])
            symbol = {True: "◉", False: "✕"}.get(reachable, "◌")
            self.reach_label.set_markup(markup(color, symbol))
            tooltip = {True: "Hedef erişilebilir", False: "Hedef yanıt vermiyor"}.get(reachable, "Kontrol ediliyor...")
            self.reach_label.set_tooltip_text(tooltip)
        self.reach_label.set_visible(show_reach)

        snapshot = (vpn, local, target, tuple(names), show_reach)
        if snapshot != self._last_snapshot:
            self._last_snapshot = snapshot
            self.window.resize(1, 1)
            GLib.idle_add(self.position_window)

    def force_update(self, widget=None):
        self.poller.refresh(force_ping=True)
        notify("CTF VPN Monitor", "Yenileniyor...", 1000)

    # ------------------------------------------------------------------ #
    # Hedef
    # ------------------------------------------------------------------ #

    def save_target(self, ip, names):
        try:
            ip, names = core.set_target(ip, names)
        except (OSError, ValueError) as exc:
            notify("CTF VPN Monitor", str(exc))
            return False
        self.reload_config()
        notify("Hedef ayarlandı", core.target_label(ip, names[:1]), 2000)
        print(f"✓ Hedef: {core.target_label(ip, names)}")
        return True

    def set_target_dialog(self, widget):
        dialog = Gtk.Dialog(title="Hedef Ayarla", transient_for=self.window, flags=0)
        dialog.add_buttons(
            "_İptal", Gtk.ResponseType.CANCEL,
            "_Tamam", Gtk.ResponseType.OK,
        )
        dialog.set_default_size(380, 160)
        dialog.set_keep_above(True)

        content = dialog.get_content_area()
        content.set_spacing(8)
        content.set_border_width(15)

        ip_label = Gtk.Label(xalign=0)
        ip_label.set_markup("<b>Hedef IP:</b>")
        content.add(ip_label)
        ip_entry = Gtk.Entry()
        ip_entry.set_text(self.info.get("target") or "")
        ip_entry.set_placeholder_text("10.10.11.202")
        ip_entry.set_activates_default(True)
        content.add(ip_entry)

        name_label = Gtk.Label(xalign=0)
        name_label.set_markup("<b>Hostname</b> (opsiyonel, boşlukla ayırın):")
        content.add(name_label)
        name_entry = Gtk.Entry()
        name_entry.set_text(" ".join(self.info.get("names") or []))
        name_entry.set_placeholder_text("box.htb dc01.box.htb")
        name_entry.set_activates_default(True)
        content.add(name_entry)

        dialog.set_default_response(Gtk.ResponseType.OK)
        dialog.show_all()

        while dialog.run() == Gtk.ResponseType.OK:
            names = name_entry.get_text().replace(",", " ").split()
            try:
                core.normalize_ip(ip_entry.get_text())
                for name in names:
                    core.normalize_hostname(name)
            except ValueError as exc:
                error = Gtk.MessageDialog(
                    transient_for=dialog,
                    flags=0,
                    message_type=Gtk.MessageType.ERROR,
                    buttons=Gtk.ButtonsType.OK,
                    text=str(exc),
                )
                error.format_secondary_text("Örnek: 10.10.11.202  ve  box.htb")
                error.run()
                error.destroy()
                continue
            self.save_target(ip_entry.get_text(), names)
            break

        dialog.destroy()

    def clear_target_ip(self, widget):
        try:
            core.clear_target()
        except OSError as exc:
            notify("CTF VPN Monitor", f"Config kaydedilemedi: {exc}")
            return
        self.reload_config()
        notify("Hedef temizlendi", "Target sıfırlandı", 2000)
        print("✓ Hedef temizlendi")

    def quit(self, widget):
        print("CTF VPN Overlay kapatılıyor...")
        Gtk.main_quit()


def main():
    if os.geteuid() == 0:
        print("⚠ Root olarak çalışıyorsunuz!")
        print("  Not: Overlay root olarak da çalışır ama bazı özellikler kısıtlı olabilir.")

    CTFVPNOverlay()
    Gtk.main()


if __name__ == "__main__":
    main()
