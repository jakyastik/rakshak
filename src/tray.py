import os
import sys
import ctypes
import threading
from PIL import Image
import pystray

# Set up preferred system tray backends for Linux/Wayland compatibility
if "PYSTRAY_BACKEND" not in os.environ:
    try:
        import gi
        gi.require_version('AppIndicator3', '0.1')
        os.environ["PYSTRAY_BACKEND"] = "appindicator"
    except Exception:
        os.environ["PYSTRAY_BACKEND"] = "gtk"

# UNIX Kernel-Level Parent Death Signal Registration (PR_SET_PDEATHSIG)
# This ensures the kernel automatically terminates this process with SIGTERM
# if the parent Python application crashes or exits.
try:
    libc = ctypes.CDLL("libc.so.6")
    # PR_SET_PDEATHSIG is 1, SIGTERM is 15
    libc.prctl(1, 15)
except Exception:
    pass

icon = None

def setup_tray_and_run():
    global icon
    
    def on_open(icon, item):
        print("open", flush=True)
        
    def on_sync(icon, item):
        print("sync", flush=True)
        
    def on_settings(icon, item):
        print("settings", flush=True)
        
    def on_logs(icon, item):
        print("logs", flush=True)
        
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
        pystray.MenuItem("Settings", on_settings),
        pystray.MenuItem("Logs", on_logs),
        pystray.MenuItem("Quit", on_quit)
    )
    
    icon = pystray.Icon("rakshak", icon_image, "Rakshak - Google Drive Sync", menu)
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
            # Stdin closed means parent process exited (broken pipe). Exit immediately!
            if icon:
                icon.stop()
            sys.exit(0)

    t = threading.Thread(target=read_stdin)
    t.daemon = True
    t.start()

    setup_tray_and_run()

if __name__ == "__main__":
    main()
