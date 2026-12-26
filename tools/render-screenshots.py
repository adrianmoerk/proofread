"""Render the real popup to PNG files, without a screen and with made-up text only.

Run it as `nix run .#screenshots -- [DIR]`, or without Nix as

  PYTHONPATH=src PROOFREAD_SCREENSHOT_XVFB=1 \\
    xvfb-run -a -s "-screen 0 1280x900x24 -noreset" python3 tools/render-screenshots.py [DIR]

It never captures a screen: it paints the popup's own widgets into an image, and it
refuses to run on a normal session.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile

# Synthetic German/Denglisch fixture: typos, two rewrites, a protected URL and a flag.
ORIGINAL = (
    "hallo zusammen, ich hab gestern das neue release deployed und es laeuft jetzt "
    "endlich stabil\n\nkoennt ihr bitte mal den build mit --release testen und das "
    "ergebniss unter https://example.org/test_liste eintragen"
)
MODEL_OUTPUT = (
    "Hallo zusammen, ich habe gestern das neue Release deployed und es läuft jetzt "
    "endlich stabil.\n\nKönnt ihr bitte einmal den Build mit --release testen und das "
    "Ergebnis unter https://example.org/Test_Liste eintragen?"
)


def isolate(use_my_theme: bool) -> None:
    """Cut every connection to the user's session before GTK loads."""
    if os.environ.get("PROOFREAD_SCREENSHOT_XVFB") != "1":
        sys.exit("Bitte in einem eigenen Xvfb starten, siehe --help.")
    for name in ("WAYLAND_DISPLAY", "WAYLAND_SOCKET", "NIRI_SOCKET", "SWAYSOCK", "HYPRLAND_INSTANCE_SIGNATURE", "DBUS_SESSION_BUS_ADDRESS"):
        os.environ.pop(name, None)
    os.environ.update(
        GDK_BACKEND="x11",
        GSK_RENDERER="cairo",
        GDK_DISABLE="vulkan,gl",
        GTK_A11Y="none",
        GSETTINGS_BACKEND="memory",
        XDG_RUNTIME_DIR=tempfile.mkdtemp(prefix="proofread-screenshots-"),
    )
    if not use_my_theme:
        os.environ["XDG_CONFIG_HOME"] = os.environ["XDG_RUNTIME_DIR"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=Path("proofread-screenshots"))
    parser.add_argument("--my-theme", action="store_true", help="use your own GTK theme instead of plain dark and light")
    args = parser.parse_args()
    isolate(args.my_theme)

    from proofread import popup_gtk as gtk
    from proofread.client import Progress, ProofreadClientError
    from proofread.desktop.windows import Window
    from proofread.desktop_cli import _copy_notice
    from proofread.diff_guard import build_plan
    from proofread.popup import PREVIEW_MODES
    from proofread.review import Checked

    Gtk, GLib = gtk.Gtk, gtk.GLib
    args.directory.mkdir(parents=True, exist_ok=True)

    def checked() -> Checked:
        return Checked(build_plan(ORIGINAL, MODEL_OUTPUT), "Gemma 4 E2B · 0,8 s")

    def loading(popup):
        popup.show_loading(Progress("writing", 0.45), 2.4)

    def review(popup):
        popup.show_checked(checked())

    def blocked(popup):
        popup.show_checked(checked())
        hunks = popup.state.hunks
        popup.state.select_index(next(i for i, h in enumerate(hunks) if not h.enabled))
        popup.refresh()

    def compare(popup):
        popup.show_checked(checked())
        popup._mode = PREVIEW_MODES.index("diff")
        popup.refresh()

    def clean(popup):
        popup.show_checked(Checked(build_plan(MODEL_OUTPUT, MODEL_OUTPUT), "Gemma 4 E2B · 0,5 s"))

    def error(kind, message):
        return lambda popup: popup.show_error(ProofreadClientError(message, kind=kind))

    terminal = {"copies": True, "notice": _copy_notice(Window(1, "foot"), "")}
    no_keys = "Automatisch ersetzen geht hier nicht: dotool ist nicht installiert; ydotool ist nicht installiert."
    clipboard_safe = {"copies": True, "notice": _copy_notice(Window(), no_keys)}
    states = [
        ("1-loading", loading, {}),
        ("2-review", review, {}),
        ("3-review-blocked", blocked, {}),
        ("4-inline-diff", compare, {}),
        ("5-no-changes", clean, {}),
        ("6-error-off", error("off", "local-proofread: ausgeschaltet"), {}),
        ("7-error-downloading", error("downloading", "local-proofread: Modell wird heruntergeladen (43 %)"), {}),
        ("8-terminal-copy", review, terminal),
        ("9-clipboard-safe", review, clipboard_safe),
    ]
    themes = [("mine", None)] if args.my_theme else [("dark", True), ("light", False)]

    def settle(milliseconds: int = 350) -> None:
        loop = GLib.MainLoop()
        GLib.timeout_add(milliseconds, loop.quit)
        loop.run()

    def paint(window, scale: int):
        snapshot = Gtk.Snapshot()
        snapshot.scale(scale, scale)
        Gtk.WidgetPaintable.new(window).snapshot(snapshot, window.get_width(), window.get_height())
        return snapshot.to_node()

    def save(window, path: Path, scale: int = 2) -> None:
        for _ in range(60):  # on a busy computer the window appears late
            node = paint(window, scale)
            if node is not None:
                break
            settle()
        else:
            raise TimeoutError("das Fenster wurde nicht gezeichnet")
        settle()  # let the first frame and animations finish
        texture = window.get_renderer().render_texture(paint(window, scale), None)
        if not texture.save_to_png(str(path)):
            raise OSError(f"konnte {path} nicht schreiben")

    failed = []

    def on_activate(app) -> None:
        try:
            render_all(app)
        except Exception as exc:  # GTK would only print it and wait forever
            print(f"Fehler: {exc}", file=sys.stderr)
            failed.append(exc)
            app.quit()

    def render_all(app) -> None:
        if "X11" not in type(gtk.Gdk.Display.get_default()).__name__:
            raise RuntimeError("kein privater X11-Server gefunden")
        for theme, prefers_dark in themes:
            if prefers_dark is not None:
                settings = Gtk.Settings.get_default()
                settings.set_property("gtk-application-prefer-dark-theme", prefers_dark)
                settings.set_property("gtk-font-name", "DejaVu Sans 10")  # the same on every computer
            for name, prepare, options in states:
                popup = gtk.ProofreadPopup(app, ORIGINAL, lambda *_: checked(), None, **options)
                popup.window.present()
                settle(150)
                prepare(popup)
                settle()
                path = args.directory / f"{name}-{theme}.png"
                save(popup.window, path)
                print(path)
                popup.window.destroy()

    app = gtk.make_app()
    app.connect("activate", on_activate)
    return app.run(None) or bool(failed)


if __name__ == "__main__":
    raise SystemExit(main())
