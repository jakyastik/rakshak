#!/usr/bin/env python3
import sys
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, Gio, GLib

from src.window import RakshakWindow

class RakshakApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="com.jakyastik.rakshak",
            flags=Gio.ApplicationFlags.FLAGS_NONE
        )
        self.add_main_option(
            "background",
            ord("b"),
            GLib.OptionFlags.NONE,
            GLib.OptionArg.NONE,
            "Start the application in the background (minimized)",
            None
        )
        self.start_in_background = False

    def do_handle_local_options(self, options):
        if options.contains("background"):
            self.start_in_background = True
        return -1

    def do_activate(self):
        if hasattr(self, "win") and self.win:
            self.win.present()
            return

        self.win = RakshakWindow(self)
        if not self.start_in_background:
            self.win.present()
        else:
            self.start_in_background = False

def main():
    GLib.set_prgname("com.jakyastik.rakshak")
    app = RakshakApplication()
    return app.run(sys.argv)

if __name__ == "__main__":
    sys.exit(main())

