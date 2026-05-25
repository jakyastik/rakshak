import os
import sys
import threading
from PIL import Image
import pystray

# Set up preferred system tray backends for Linux/Wayland compatibility
if "PYSTRAY_BACKEND" not in os.environ:
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        os.environ["PYSTRAY_BACKEND"] = "appindicator"

icon = None

def setup_tray_and_run():
    global icon
    
    def on_open(icon, item):
        print("open", flush=True)
        
    def on_sync(icon, item):
        print("sync", flush=True)
        
    def on_quit(icon, item):
        print("quit", flush=True)
        icon.stop()
        sys.exit(0)
        
    icon_path = os.path.expanduser("~/.config/rakshak/google-drive-icon.png")
    if os.path.exists(icon_path):
        try:
            icon_image = Image.open(icon_path)
        except Exception:
            icon_image = Image.new("RGBA", (64, 64), (255, 255, 255, 0))
    else:
        icon_image = Image.new("RGBA", (64, 64), (255, 255, 255, 0))
        
    menu = pystray.Menu(
        pystray.MenuItem("Open Rakshak", on_open, default=True),
        pystray.MenuItem("Sync Now", on_sync),
        pystray.MenuItem("Quit", on_quit)
    )
    
    icon = pystray.Icon("rakshak", icon_image, "Rakshak - Google Drive Sync", menu)
    
    # Run the icon main loop synchronously on the main thread for maximum GTK/GLib stability
    icon.run()

def main():
    # Start the stdin command reader in a background daemon thread
    def read_stdin():
        try:
            for line in sys.stdin:
                cmd = line.strip()
                if cmd == "quit":
                    if icon:
                        icon.stop()
                    sys.exit(0)
                elif cmd == "syncing":
                    if icon:
                        icon.title = "Rakshak - Syncing..."
                elif cmd == "idle":
                    if icon:
                        icon.title = "Rakshak - Google Drive Sync"
        except Exception:
            pass
        finally:
            if icon:
                icon.stop()
            sys.exit(0)

    t = threading.Thread(target=read_stdin)
    t.daemon = True
    t.start()

    setup_tray_and_run()

if __name__ == "__main__":
    main()
