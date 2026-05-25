import sys
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw, Gio

from src.window import RakshakWindow

class RakshakApplication(Adw.Application):
    def __init__(self):
        super().__init__(
            application_id="com.jakyastik.rakshak",
            flags=Gio.ApplicationFlags.FLAGS_NONE
        )

    def do_activate(self):
        if hasattr(self, "win") and self.win:
            self.win.present()
            return

        self.win = RakshakWindow(self)
        self.win.present()

def main():
    app = RakshakApplication()
    return app.run(sys.argv)

if __name__ == "__main__":
    sys.exit(main())
