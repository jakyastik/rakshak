import os
import sys
from datetime import datetime
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Gdk, GLib, Adw, Pango, Gio

from src import config, auth, sync
from src.picker import DriveFolderPicker
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler
import math
import cairo
import threading
import time

class StorageChart(Gtk.DrawingArea):
    def __init__(self):
        super().__init__()
        self.set_content_width(90)
        self.set_content_height(90)
        self.set_draw_func(self.draw)
        self.fraction = 0.0
        
    def set_fraction(self, fraction):
        self.fraction = max(0.0, min(1.0, fraction))
        self.queue_draw()
        
    def draw(self, drawing_area, cr, width, height, user_data=None):
        cx = width / 2.0
        cy = height / 2.0
        radius = min(width, height) / 2.0 - 8
        
        cr.save()
        
        # Draw background track
        cr.set_source_rgba(0.5, 0.5, 0.5, 0.15)
        cr.set_line_width(8)
        cr.arc(cx, cy, radius, 0, 2 * math.pi)
        cr.stroke()
        
        # Draw progress arc
        cr.set_source_rgba(0.2, 0.55, 0.9, 1.0)
        cr.set_line_width(8)
        cr.set_line_cap(cairo.LineCap.ROUND)
        
        angle = self.fraction * 2 * math.pi
        cr.arc(cx, cy, radius, -math.pi/2.0, -math.pi/2.0 + angle)
        cr.stroke()
        
        # Draw percentage text in center
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(14)
        percent_str = f"{int(self.fraction * 100)}%"
        extents = cr.text_extents(percent_str)
        
        tx = cx - extents.x_bearing - extents.width / 2.0
        ty = cy - extents.y_bearing - extents.height / 2.0
        
        cr.set_source_rgba(0.9, 0.9, 0.9, 1.0)
        cr.move_to(tx, ty)
        cr.show_text(percent_str)
        
        cr.restore()

class RakshakWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(
            application=app,
            title="Rakshak - Google Drive Sync",
            default_width=860,
            default_height=580
        )
        
        self.app = app
        
        # UI Core Layout
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_content(main_box)
        
        # 1. Top Header Bar
        header = Adw.HeaderBar()
        main_box.append(header)
        
        # Add Sync Button to the right of Header Bar
        self.btn_header_sync = Gtk.Button(icon_name="view-refresh-symbolic")
        self.btn_header_sync.add_css_class("flat")
        self.btn_header_sync.connect("clicked", self.on_sync_clicked)
        header.pack_end(self.btn_header_sync)
        
        # 2. View Stack
        self.view_stack = Adw.ViewStack()
        self.view_stack.set_vexpand(True)
        main_box.append(self.view_stack)
        
        # 3. View Switcher Tabs in Header Bar
        self.switcher = Adw.ViewSwitcher()
        self.switcher.set_stack(self.view_stack)
        self.switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
        self.switcher.set_halign(Gtk.Align.CENTER)
        header.set_title_widget(self.switcher)
        
        # Define Pages
        self._init_dashboard_page()
        self._init_folders_page()
        self._init_logs_page()
        self._init_settings_page()
        
        # Initial Render
        self.update_account_info()
        self.render_mapped_folders()
        self.load_settings_into_ui()
        self.add_nautilus_bookmark()
        self.check_and_prompt_dependencies()
        
        # Connect active watch/periodic intervals
        self.setup_auto_sync_timer()
        self.connect("close-request", self.on_close_request)
        self.init_watcher()
        self.setup_tray()

    # ==========================================================================
    # Page Initializers
    # ==========================================================================
    
    def _init_dashboard_page(self):
        page = Adw.PreferencesPage()
        
        # 1. System Status Group
        status_group = Adw.PreferencesGroup(title="System Status")
        page.add(status_group)
        
        self.lbl_auth_status = Adw.ActionRow(title="Google Drive Connection")
        self.lbl_auth_status.set_subtitle("Not Connected")
        status_group.add(self.lbl_auth_status)
        
        # 2. Cloud Storage Group
        self.quota_group = Adw.PreferencesGroup(title="Cloud Storage Usage")
        page.add(self.quota_group)
        
        quota_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        quota_box.set_margin_top(8)
        quota_box.set_margin_bottom(8)
        quota_box.set_margin_start(12)
        quota_box.set_margin_end(12)
        self.quota_group.add(quota_box)
        
        # Left side: Donut Chart
        self.storage_chart = StorageChart()
        quota_box.append(self.storage_chart)
        
        # Right side: Quota Details
        details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        details_box.set_valign(Gtk.Align.CENTER)
        quota_box.append(details_box)
        
        self.lbl_quota_title = Gtk.Label()
        self.lbl_quota_title.set_markup("<span weight='bold' size='large'>Calculating...</span>")
        self.lbl_quota_title.set_halign(Gtk.Align.START)
        details_box.append(self.lbl_quota_title)
        
        self.lbl_quota_sub = Gtk.Label(label="0 Bytes of 0 Bytes used")
        self.lbl_quota_sub.add_css_class("dim-label")
        self.lbl_quota_sub.set_halign(Gtk.Align.START)
        details_box.append(self.lbl_quota_sub)
        
        # 3. Actions Group
        action_group = Adw.PreferencesGroup(title="Sync Controls")
        page.add(action_group)
        
        action_row = Adw.ActionRow(title="Start Synchronization", subtitle="Perform immediate bidirectional sync")
        action_group.add(action_row)
        
        self.btn_sync = Gtk.Button(label="Sync Now")
        self.btn_sync.add_css_class("pill")
        self.btn_sync.add_css_class("suggested-action")
        self.btn_sync.set_valign(Gtk.Align.CENTER)
        self.btn_sync.connect("clicked", self.on_sync_clicked)
        action_row.add_suffix(self.btn_sync)
        
        # 4. Active progress tracking (hidden initially)
        self.sync_details_group = Adw.PreferencesGroup(title="Active Synchronization Process")
        page.add(self.sync_details_group)
        self.sync_details_group.set_visible(False)
        
        progress_details_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        progress_details_box.set_margin_top(8)
        progress_details_box.set_margin_bottom(8)
        
        self.lbl_active_file = Gtk.Label(label="Syncing file...")
        self.lbl_active_file.add_css_class("dim-label")
        self.lbl_active_file.set_halign(Gtk.Align.START)
        self.lbl_active_file.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.lbl_active_file.set_max_width_chars(50)
        progress_details_box.append(self.lbl_active_file)
        
        self.progressbar_active_sync = Gtk.ProgressBar()
        progress_details_box.append(self.progressbar_active_sync)
        
        self.lbl_active_bytes = Gtk.Label(label="0% (0 Bytes)")
        self.lbl_active_bytes.add_css_class("caption")
        self.lbl_active_bytes.set_halign(Gtk.Align.START)
        progress_details_box.append(self.lbl_active_bytes)
        
        self.sync_details_group.add(progress_details_box)
        
        stack_page = self.view_stack.add_titled(page, "dashboard", "Dash")
        stack_page.set_icon_name("user-home-symbolic")

    def _init_folders_page(self):
        page = Adw.PreferencesPage()
        
        # Mapping Group
        mapping_group = Adw.PreferencesGroup(
            title="Sync Google Drive Folders",
            description="Map local folders inside ~/Google Drive/ with folders in your Google Drive cloud storage."
        )
        page.add(mapping_group)
        
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btn_box.set_valign(Gtk.Align.CENTER)
        
        btn_map_cloud = Gtk.Button(label="Choose Cloud Folder")
        btn_map_cloud.add_css_class("suggested-action")
        btn_map_cloud.connect("clicked", self.on_map_cloud_folder_clicked)
        btn_box.append(btn_map_cloud)
        
        btn_map_folder = Gtk.Button(label="Map Local Folder")
        btn_map_folder.connect("clicked", self.on_map_folder_clicked)
        btn_box.append(btn_map_folder)
        
        mapping_group.set_header_suffix(btn_box)
        
        # Mapped Folders Group
        self.folders_list_group = Adw.PreferencesGroup(title="Currently Mapped Folders")
        page.add(self.folders_list_group)
        
        self.folders_listbox = Gtk.ListBox()
        self.folders_listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        self.folders_listbox.add_css_class("boxed-list")
        self.folders_listbox.connect("row-activated", self.on_folder_row_activated)
        self.folders_list_group.add(self.folders_listbox)
        
        stack_page = self.view_stack.add_titled(page, "folders", "Folders")
        stack_page.set_icon_name("folder-symbolic")

    def _init_logs_page(self):
        page = Adw.PreferencesPage()
        
        logs_group = Adw.PreferencesGroup(title="Sync Activity Logs")
        page.add(logs_group)
        
        btn_clear = Gtk.Button(label="Clear Logs")
        btn_clear.set_valign(Gtk.Align.CENTER)
        btn_clear.connect("clicked", self.on_clear_logs)
        logs_group.set_header_suffix(btn_clear)
        
        # Monospace Text display scroll card
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_size_request(-1, 350)
        scroll.add_css_class("card")
        logs_group.add(scroll)
        
        self.log_buffer = Gtk.TextBuffer()
        self.log_view = Gtk.TextView(buffer=self.log_buffer)
        self.log_view.set_editable(False)
        self.log_view.set_cursor_visible(False)
        self.log_view.set_monospace(True)
        self.log_view.set_margin_start(8)
        self.log_view.set_margin_end(8)
        self.log_view.set_margin_top(8)
        self.log_view.set_margin_bottom(8)
        scroll.set_child(self.log_view)
        
        stack_page = self.view_stack.add_titled(page, "logs", "Logs")
        stack_page.set_icon_name("utilities-terminal-symbolic")

    def _init_settings_page(self):
        page = Adw.PreferencesPage()
        
        # 1. Preferences Group
        pref_group = Adw.PreferencesGroup(title="Sync Behavior Preferences")
        page.add(pref_group)
        
        # Auto Sync Switch
        self.switch_auto = Adw.ActionRow(title="Automatic Interval Syncing")
        self.switch_auto.set_subtitle("Sync folders periodically in the background")
        self.widget_auto_switch = Gtk.Switch()
        self.widget_auto_switch.set_valign(Gtk.Align.CENTER)
        self.switch_auto.add_suffix(self.widget_auto_switch)
        pref_group.add(self.switch_auto)
        
        # Interval Spin Button
        self.row_interval = Adw.ActionRow(title="Sync Interval (Minutes)")
        self.row_interval.set_subtitle("Minutes between automated synchronizations")
        self.widget_interval = Gtk.SpinButton.new_with_range(5, 1440, 5)
        self.widget_interval.set_valign(Gtk.Align.CENTER)
        self.row_interval.add_suffix(self.widget_interval)
        pref_group.add(self.row_interval)
        
        # Delete Policy Dropdown
        self.row_policy = Adw.ActionRow(title="File Conflict Delete Policy")
        self.row_policy.set_subtitle("Delete mismatched items vs Archive in both")
        self.widget_policy = Gtk.ComboBoxText()
        self.widget_policy.append("archive", "Archive Policy (Keep files in both)")
        self.widget_policy.append("clean", "Clean Policy (Delete mismatched files)")
        self.widget_policy.set_active(0)
        self.widget_policy.set_valign(Gtk.Align.CENTER)
        self.row_policy.add_suffix(self.widget_policy)
        pref_group.add(self.row_policy)
        
        # Save Preferences Button Row
        btn_save_row = Adw.ActionRow(title="Save All Behavior Preferences")
        btn_save_row.set_subtitle("Apply changes to the local service runner")
        pref_group.add(btn_save_row)
        
        btn_save_pref = Gtk.Button(label="Save Preferences")
        btn_save_pref.add_css_class("suggested-action")
        btn_save_pref.set_valign(Gtk.Align.CENTER)
        btn_save_pref.connect("clicked", self.on_save_preferences)
        btn_save_row.add_suffix(btn_save_pref)
        
        # 2. Account Connection Group
        self.gcp_group = Adw.PreferencesGroup(title="Google Account & Credentials")
        page.add(self.gcp_group)

        # Import JSON File Row
        row_import = Adw.ActionRow(title="OAuth Credentials File", subtitle="Import client_secret.json downloaded from Google Cloud Console")
        btn_import = Gtk.Button(label="Import credentials.json")
        btn_import.set_valign(Gtk.Align.CENTER)
        btn_import.connect("clicked", self.on_import_credentials_file)
        row_import.add_suffix(btn_import)
        self.gcp_group.add(row_import)

        # Client ID Input Row
        self.row_client_id = Adw.ActionRow(title="Google Client ID")
        self.input_client_id = Gtk.Entry()
        self.input_client_id.set_valign(Gtk.Align.CENTER)
        self.input_client_id.set_size_request(300, -1)
        self.row_client_id.add_suffix(self.input_client_id)
        self.gcp_group.add(self.row_client_id)
        
        # Client Secret Input Row
        self.row_client_secret = Adw.ActionRow(title="Google Client Secret")
        self.input_client_secret = Gtk.Entry()
        self.input_client_secret.set_visibility(False)
        self.input_client_secret.set_valign(Gtk.Align.CENTER)
        self.input_client_secret.set_size_request(300, -1)
        self.row_client_secret.add_suffix(self.input_client_secret)
        self.gcp_group.add(self.row_client_secret)
        
        btn_row = Adw.ActionRow(title="Account Connection", subtitle="Sign in to your Google Account using your web browser")
        self.gcp_group.add(btn_row)
        
        self.btn_link_auth = Gtk.Button(label="Link Google Account")
        self.btn_link_auth.add_css_class("suggested-action")
        self.btn_link_auth.set_valign(Gtk.Align.CENTER)
        self.btn_link_auth.connect("clicked", self.on_link_account)
        btn_row.add_suffix(self.btn_link_auth)
        
        self.btn_logout = Gtk.Button(label="Logout Account")
        self.btn_logout.add_css_class("destructive-action")
        self.btn_logout.set_valign(Gtk.Align.CENTER)
        self.btn_logout.connect("clicked", self.on_logout_account)
        btn_row.add_suffix(self.btn_logout)
        
        # 3. Application State Group
        app_state_group = Adw.PreferencesGroup(title="Application Status and Control")
        page.add(app_state_group)
        
        row_app_ctrl = Adw.ActionRow(title="Quit Application", subtitle="Exit the background service and stop backups completely")
        app_state_group.add(row_app_ctrl)
        
        btn_app_quit = Gtk.Button(label="Quit Rakshak")
        btn_app_quit.add_css_class("destructive-action")
        btn_app_quit.set_valign(Gtk.Align.CENTER)
        btn_app_quit.connect("clicked", lambda b: self.force_quit())
        row_app_ctrl.add_suffix(btn_app_quit)
        
        stack_page = self.view_stack.add_titled(page, "settings", "Settings")
        stack_page.set_icon_name("preferences-system-symbolic")

    # ==========================================================================
    # Logic / Reactive Event Handlers
    # ==========================================================================
    
    def update_account_info(self):
        """Requests account details asynchronously to prevent blocking the main thread."""
        token_path = os.path.expanduser("~/.config/rakshak/token.json")
        has_token_file = os.path.exists(token_path)
        
        if has_token_file:
            self.btn_link_auth.set_visible(False)
            self.btn_logout.set_visible(True)
            self.lbl_auth_status.set_title("Connecting...")
            self.lbl_auth_status.set_subtitle("Fetching account information from Google Drive...")
        else:
            self.btn_link_auth.set_visible(True)
            self.btn_logout.set_visible(False)
            self.lbl_auth_status.set_title("Google Drive Connection")
            self.lbl_auth_status.set_subtitle("Not Connected. Click 'Link Google Account' in Settings to sign in.")
            self.lbl_quota_title.set_markup("<span weight='bold' size='large'>Storage Usage Not Available</span>")
            self.lbl_quota_sub.set_label("Connect your account first.")
            self.storage_chart.set_fraction(0)
            return

        t = threading.Thread(target=self._fetch_account_info_worker)
        t.daemon = True
        t.start()

    def _fetch_account_info_worker(self):
        try:
            is_authed = auth.is_authenticated()
            if not is_authed:
                GLib.idle_add(self._apply_offline_or_not_connected_state)
                return
                
            info = auth.get_account_info()
            if info:
                GLib.idle_add(self._apply_account_info_ui, info)
            else:
                GLib.idle_add(self._apply_offline_or_not_connected_state, True)
        except Exception as e:
            print(f"Error checking credentials or updating UI: {e}")
            GLib.idle_add(self._apply_offline_or_not_connected_state, True)

    def _apply_account_info_ui(self, info):
        self.btn_link_auth.set_visible(False)
        self.btn_logout.set_visible(True)
        self.lbl_auth_status.set_title(f"Connected: {info['name']}")
        self.lbl_auth_status.set_subtitle(info["email"])
        self.lbl_quota_title.set_markup(f"<span weight='bold' size='large'>Google Drive: {info['percent']}% Used</span>")
        self.lbl_quota_sub.set_label(f"{(info['usage']/(1024*1024*1024)):.2f} GB of {(info['limit']/(1024*1024*1024)):.2f} GB used")
        self.storage_chart.set_fraction(info["percent"] / 100)

    def _apply_offline_or_not_connected_state(self, offline=False):
        if offline:
            self.btn_link_auth.set_visible(False)
            self.btn_logout.set_visible(True)
            self.lbl_auth_status.set_title("Offline Status")
            self.lbl_auth_status.set_subtitle("Unable to refresh Google token (offline or temporary DNS failure).")
            self.lbl_quota_title.set_markup("<span weight='bold' size='large'>Storage Usage Offline</span>")
            self.lbl_quota_sub.set_label("Continuous backup is pending network reconnect.")
            self.storage_chart.set_fraction(0)
        else:
            self.btn_link_auth.set_visible(True)
            self.btn_logout.set_visible(False)
            self.lbl_auth_status.set_title("Google Drive Connection")
            self.lbl_auth_status.set_subtitle("Not Connected. Click 'Link Google Account' in Settings to sign in.")
            self.lbl_quota_title.set_markup("<span weight='bold' size='large'>Storage Usage Not Available</span>")
            self.lbl_quota_sub.set_label("Connect your account first.")
            self.storage_chart.set_fraction(0)

    def render_mapped_folders(self):
        """Redraws the mapped folders list box."""
        # Clear items
        while True:
            child = self.folders_listbox.get_first_child()
            if not child:
                break
            self.folders_listbox.remove(child)
            
        app_config = config.get_config()
        folders = app_config.get("folders", [])
        
        if not folders:
            # Empty state
            lbl = Gtk.Label(label="No folders mapped yet.")
            lbl.set_margin_top(60)
            lbl.set_margin_bottom(60)
            lbl.add_css_class("dim-label")
            self.folders_listbox.append(lbl)
            return
            
        for index, folder in enumerate(folders):
            row = Adw.ActionRow()
            backup_name = folder.get("backupName") or os.path.basename(folder["localPath"])
            row.set_title(backup_name)
            row.set_activatable(True)
            row.folder_path = folder["localPath"]
            
            last_synced = folder.get("lastSynced")
            subtitle = f"{folder['localPath']} | Last Backup: {last_synced if last_synced else 'Pending Sync'}"
            row.set_subtitle(subtitle)
            
            # Remove Button
            btn_remove = Gtk.Button(icon_name="user-trash-symbolic")
            btn_remove.add_css_class("destructive-action")
            btn_remove.set_valign(Gtk.Align.CENTER)
            btn_remove.set_has_frame(False)
            btn_remove.connect("clicked", self.on_remove_folder, index)
            row.add_suffix(btn_remove)
            
            self.folders_listbox.append(row)

    def load_settings_into_ui(self):
        """Populates UI options from config.json values."""
        app_config = config.get_config()
        settings = app_config.get("settings", {})
        
        self.widget_auto_switch.set_active(settings.get("autoSync", False))
        self.widget_interval.set_value(settings.get("syncInterval", 30))
        
        policy = settings.get("deletePolicy", "archive")
        self.widget_policy.set_active_id(policy)

        # Credentials inputs
        self.input_client_id.set_text(settings.get("client_id", ""))
        self.input_client_secret.set_text(settings.get("client_secret", ""))

    # ==========================================================================
    # Actions & Interactions Callback Listeners
    # ==========================================================================
    
    def on_import_credentials_file(self, btn):
        dialog = Gtk.FileChooserNative(
            title="Select Google OAuth credentials.json",
            transient_for=self,
            action=Gtk.FileChooserAction.OPEN
        )
        filter_json = Gtk.FileFilter()
        filter_json.set_name("JSON Files (*.json)")
        filter_json.add_pattern("*.json")
        dialog.add_filter(filter_json)
        dialog.connect("response", self._on_credentials_file_picked)
        dialog.show()

    def _on_credentials_file_picked(self, dialog, response_id):
        if response_id == Gtk.ResponseType.ACCEPT:
            gfile = dialog.get_file()
            file_path = gfile.get_path()
            if file_path and os.path.exists(file_path):
                try:
                    with open(file_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    cfg = data.get("installed") or data.get("web") or data
                    cid = cfg.get("client_id", "").strip()
                    csec = cfg.get("client_secret", "").strip()
                    if cid and csec:
                        self.input_client_id.set_text(cid)
                        self.input_client_secret.set_text(csec)
                        config.update_config({"settings": {"client_id": cid, "client_secret": csec}})
                        self.append_log_message(f"Imported credentials from '{os.path.basename(file_path)}'")
                    else:
                        raise ValueError("File does not contain valid client_id and client_secret keys.")
                except Exception as e:
                    self.append_log_message(f"Failed to import credentials: {e}")
                    err_dialog = Adw.MessageDialog(
                        transient_for=self,
                        heading="Invalid Credentials File",
                        body=f"Could not parse OAuth credentials file: {e}"
                    )
                    err_dialog.add_response("ok", "OK")
                    err_dialog.present()
        dialog.destroy()

    def on_save_preferences(self, btn):
        updates = {
            "settings": {
                "autoSync": self.widget_auto_switch.get_active(),
                "syncInterval": int(self.widget_interval.get_value()),
                "deletePolicy": self.widget_policy.get_active_id(),
                "client_id": self.input_client_id.get_text().strip(),
                "client_secret": self.input_client_secret.get_text().strip()
            }
        }
        config.update_config(updates)
        self.append_log_message("Preferences updated and saved to disk.")
        self.setup_auto_sync_timer()

    def on_link_account(self, btn):
        cid = self.input_client_id.get_text().strip()
        csec = self.input_client_secret.get_text().strip()
        
        app_config = config.get_config()
        current_id = cid or app_config["settings"].get("client_id")
        current_secret = csec or app_config["settings"].get("client_secret")
        
        if not current_id or not current_secret:
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading="Google OAuth Credentials Required",
                body="Google OAuth requires a registered Client ID to open sign-in in your browser.\n\nPlease enter your Client ID and Client Secret or click 'Import credentials.json' in Settings, then click 'Link Google Account'."
            )
            dialog.add_response("ok", "OK")
            dialog.present()
            return
            
        config.update_config({
            "settings": {
                "client_id": current_id,
                "client_secret": current_secret
            }
        })
        
        try:
            self.append_log_message("Launching Google OAuth sign-in flow in your browser...")
            auth.start_auth_server(on_success_callback=lambda: GLib.idle_add(self.on_auth_success))
        except Exception as e:
            self.append_log_message(f"Error starting auth flow: {e}")
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading="Authentication Error",
                body=f"Failed to start authentication: {e}"
            )
            dialog.add_response("ok", "OK")
            dialog.present()
            
    def on_auth_success(self):
        self.append_log_message("Authentication successful! Loading your quota info...")
        self.update_account_info()
        self.render_mapped_folders()
        self.load_settings_into_ui()
        
    def on_logout_account(self, btn):
        auth.logout()
        self.append_log_message("Logged out from your Google account. Configuration remains intact.")
        self.update_account_info()

    def on_remove_folder(self, btn, index):
        app_config = config.get_config()
        folders = app_config.get("folders", [])
        
        if 0 <= index < len(folders):
            removed = folders.pop(index)
            config.update_config({"folders": folders})
            self.append_log_message(f"Removed folder mapping: {removed['localPath']}")
            try:
                sync.remove_last_local_map(removed["localPath"])
            except Exception:
                pass
            self.render_mapped_folders()
            self.init_watcher()

    def on_folder_row_activated(self, listbox, row):
        if hasattr(row, "folder_path") and row.folder_path:
            self.append_log_message(f"Opening local path in GNOME Files: {row.folder_path}")
            import subprocess
            subprocess.run(["xdg-open", row.folder_path])

    def on_map_cloud_folder_clicked(self, btn):
        """Opens Drive Folder Picker dialog to select a folder from Google Drive."""
        if not auth.is_authenticated():
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading="Connection Required",
                body="Please connect your Google Account in Settings first before mapping folders."
            )
            dialog.add_response("ok", "OK")
            dialog.present()
            return
            
        picker = DriveFolderPicker(parent_window=self, on_selected_callback=self._on_cloud_folder_selected)
        picker.present()

    def _on_cloud_folder_selected(self, folder_id, folder_name):
        google_drive_root = os.path.expanduser("~/Google Drive")
        local_path = os.path.join(google_drive_root, folder_name)
        os.makedirs(local_path, exist_ok=True)

        app_config = config.get_config()
        folders = app_config.get("folders", [])
        
        # Check uniqueness
        for f in folders:
            if f.get("driveFolderId") == folder_id or f["localPath"] == local_path:
                dialog = Adw.MessageDialog(
                    transient_for=self,
                    heading="Already Mapped",
                    body=f"The cloud folder '{folder_name}' is already configured for sync."
                )
                dialog.add_response("ok", "OK")
                dialog.present()
                return

        new_mapping = {
            "localPath": local_path,
            "backupName": folder_name,
            "driveFolderId": folder_id,
            "lastSynced": None
        }

        updated = [*folders, new_mapping]
        config.update_config({"folders": updated})
        self.append_log_message(f"Added cloud sync folder: Google Drive '{folder_name}' -> Local '{local_path}'")
        self.render_mapped_folders()
        self.init_watcher()

    def on_map_folder_clicked(self, btn):
        """Opens native Local Folder Chooser Dialog."""
        if not auth.is_authenticated():
            dialog = Adw.MessageDialog(
                transient_for=self,
                heading="Connection Required",
                body="Please connect your Google Account in Settings first before mapping folders."
            )
            dialog.add_response("ok", "OK")
            dialog.present()
            return
            
        dialog = Gtk.FileChooserNative(
            title="Select Folder for 2-Way Sync",
            transient_for=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER
        )
        dialog.connect("response", self._on_local_folder_picked)
        dialog.show()

    def _on_local_folder_picked(self, dialog, response_id):
        if response_id == Gtk.ResponseType.ACCEPT:
            gfile = dialog.get_file()
            local_path = gfile.get_path()
            if local_path:
                self._add_backup_folder(local_path)
        dialog.destroy()

    def _add_backup_folder(self, local_path):
        app_config = config.get_config()
        folders = app_config.get("folders", [])
        
        # Check uniqueness
        for f in folders:
            if f["localPath"] == local_path:
                dialog = Adw.MessageDialog(
                    transient_for=self,
                    heading="Already Mapped",
                    body=f"The folder '{local_path}' is already configured for sync."
                )
                dialog.add_response("ok", "OK")
                dialog.present()
                return
                
        backup_name = os.path.basename(local_path)
        candidate_name = backup_name
        counter = 1
        while any(f.get("backupName") == candidate_name for f in folders):
            candidate_name = f"{backup_name} ({counter})"
            counter += 1
            
        new_mapping = {
            "localPath": local_path,
            "backupName": candidate_name,
            "driveFolderId": "",
            "lastSynced": None
        }
        
        updated = [*folders, new_mapping]
        config.update_config({"folders": updated})
        self.append_log_message(f"Added local sync folder: {local_path} -> UniqueName: '{candidate_name}'")
        self.render_mapped_folders()
        self.init_watcher()

    def on_clear_logs(self, btn):
        self.log_buffer.set_text("")

    # ==========================================================================
    # Background Thread Sync Progress Interfaces
    # ==========================================================================
    
    def on_sync_clicked(self, btn):
        if sync.is_sync_running():
            return
            
        self.btn_sync.set_sensitive(False)
        self.btn_sync.set_label("Syncing...")
        self.btn_header_sync.set_sensitive(False)
        self.sync_details_group.set_visible(True)
        
        if hasattr(self, "tray_process") and self.tray_process:
            try:
                self.tray_process.stdin.write("syncing\n")
                self.tray_process.stdin.flush()
            except Exception:
                pass
                
        # Start Sync in thread
        started = sync.start_sync(
            log_cb=lambda text: GLib.idle_add(self.append_log_message, text),
            progress_cb=lambda f, p, b, op, t: GLib.idle_add(self.update_active_progress, f, p, b, op, t),
            completion_cb=lambda success, msg: GLib.idle_add(self.on_sync_finished, success, msg)
        )
        
        if not started:
            self.on_sync_finished(False, "Sync already running.")

    def append_log_message(self, message):
        """Appends line to logs window buffer (Monospaced style)."""
        end_iter = self.log_buffer.get_end_iter()
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_buffer.insert(end_iter, f"[{timestamp}] {message}\n")
        
        # Scroll to bottom
        mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
        self.log_view.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)

    def update_active_progress(self, file_path, percent, bytes_transferred, current_op, total_ops):
        """Updates UI status progress values during active sync transfers."""
        self.lbl_active_file.set_label(f"[{current_op}/{total_ops}] Syncing: {os.path.basename(file_path)}")
        self.progressbar_active_sync.set_fraction(percent / 100)
        
        # Format bytes
        mb = bytes_transferred / (1024 * 1024)
        self.lbl_active_bytes.set_label(f"{percent}% ({mb:.2f} MB transferred)")

    def on_sync_finished(self, success, message):
        """Resets dashboard indicators and updates folder listings when sync stops."""
        self.btn_sync.set_sensitive(True)
        self.btn_sync.set_label("Sync Now")
        self.btn_header_sync.set_sensitive(True)
        self.sync_details_group.set_visible(False)
        
        if hasattr(self, "tray_process") and self.tray_process:
            try:
                self.tray_process.stdin.write("idle\n")
                self.tray_process.stdin.flush()
            except Exception:
                pass
                
        self.append_log_message(f"Sync complete. Status: {message}")
        
        self.update_account_info()
        self.render_mapped_folders()

    # ==========================================================================
    # Auto-Sync Intervals Mappings
    # ==========================================================================
    
    def setup_auto_sync_timer(self):
        """Toggles a GLib background timer to run background syncs periodically."""
        # Clean old timer if running
        if hasattr(self, "_timer_id") and self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
            
        app_config = config.get_config()
        settings = app_config.get("settings", {})
        
        if settings.get("autoSync", False):
            interval_mins = settings.get("syncInterval", 30)
            interval_ms = interval_mins * 60 * 1000
            
            # Start timer
            self._timer_id = GLib.timeout_add(interval_ms, self._on_auto_sync_trigger)
            self.append_log_message(f"Automatic Sync timer scheduled to run every {interval_mins} minutes.")

    def _on_auto_sync_trigger(self):
        if not sync.is_sync_running():
            self.append_log_message("[Timer] Auto-sync interval reached. Running synchronization in background...")
            self.on_sync_clicked(None)
        return True # Return True to keep the periodic timer repeating

    # ==========================================================================
    # FileSystem Watcher (Watchdog) Dynamic Observers
    # ==========================================================================
    
    def init_watcher(self):
        """Initializes Watchdog file system observer on all mapped folders."""
        self.stop_watcher()
        
        app_config = config.get_config()
        folders = app_config.get("folders", [])
        
        if not folders:
            return
            
        self.watcher_observer = Observer()
        handler = LocalFolderChangeHandler(self.on_local_change_detected)
        
        active_watches = 0
        for f in folders:
            local_path = f["localPath"]
            if os.path.exists(local_path):
                self.watcher_observer.schedule(handler, local_path, recursive=True)
                active_watches += 1
                
        if active_watches > 0:
            self.watcher_observer.start()
            self.append_log_message(f"FileSystem Watcher active on {active_watches} folders.")
            
    def stop_watcher(self):
        """Stops active Watchdog file system observer cleanly."""
        if hasattr(self, "watcher_observer") and self.watcher_observer:
            try:
                self.watcher_observer.stop()
                self.watcher_observer.join(timeout=1.0)
            except Exception:
                pass
            self.watcher_observer = None
            
    def on_local_change_detected(self, src_path):
        """Callback triggered when a local file creation/modification/deletion event occurs."""
        if not src_path:
            return
        # Filter first in the watchdog background thread to avoid waking up GLib main loop unnecessarily
        parts = src_path.split(os.sep)
        if any(p.startswith(".") for p in parts if p) or any(p in ("node_modules", "Cache", "Code Cache") for p in parts):
            return
            
        basename = os.path.basename(src_path)
        if basename.endswith("~") or ".gdoc" in basename or "goutputstream" in basename:
            return

        # Safely dispatch to the main thread to ensure GLib thread safety
        GLib.idle_add(self._handle_local_change_safe, src_path)
        # Force the main GLib context to wake up instantly to process queue
        GLib.main_context_default().wakeup()
        
    def _handle_local_change_safe(self, src_path):
        if sync.is_sync_running():
            return
            
        # Double check filters in main thread to ensure consistency
        parts = src_path.split(os.sep)
        if any(p.startswith(".") for p in parts if p) or any(p in ("node_modules", "Cache", "Code Cache") for p in parts):
            return
            
        basename = os.path.basename(src_path)
        if basename.endswith("~") or ".gdoc" in basename or "goutputstream" in basename:
            return
            
        # Debounce the sync execution using GLib.timeout_add
        if hasattr(self, "_debounce_timer_id") and self._debounce_timer_id:
            GLib.source_remove(self._debounce_timer_id)
            self._debounce_timer_id = None
            
        # Wait 2.5 seconds (2500ms) after last change before starting sync (to let large writes finish)
        self._debounce_timer_id = GLib.timeout_add(2500, self._trigger_watcher_sync, src_path)
        
    def _trigger_watcher_sync(self, src_path):
        self._debounce_timer_id = None
        if not sync.is_sync_running():
            self.append_log_message(f"Local filesystem change detected in '{os.path.basename(src_path)}'. Starting sync...")
            GLib.idle_add(self.on_sync_clicked, None)
            GLib.main_context_default().wakeup()
        return False # Return False to execute exactly once


    def add_nautilus_bookmark(self):
        """Creates the local Google Drive path and links it directly to the Nautilus sidebar bookmarks."""
        google_drive_root = os.path.expanduser("~/Google Drive")
        os.makedirs(google_drive_root, exist_ok=True)
        
        bookmark_file = os.path.expanduser("~/.config/gtk-3.0/bookmarks")
        correct_uri = f"file://{google_drive_root.replace(' ', '%20')}"
        correct_entry = f"{correct_uri} Google Drive\n"
        
        lines_to_keep = []
        exists = False
        
        if os.path.exists(bookmark_file):
            try:
                with open(bookmark_file, "r") as f:
                    for line in f:
                        line_strip = line.strip()
                        if not line_strip:
                            continue
                        # If this line is a bad bookmark, skip it (filter it out)
                        if "Google Drive" in line or "file:///home/jakyastik/Google" in line:
                            # Keep only if it is exactly correct
                            if line_strip == correct_entry.strip():
                                exists = True
                                lines_to_keep.append(line)
                        else:
                            lines_to_keep.append(line)
            except Exception:
                pass
                
        if not exists:
            lines_to_keep.append(correct_entry)
            
        try:
            with open(bookmark_file, "w") as f:
                f.writelines(lines_to_keep)
            self.append_log_message("Configured correct 'Google Drive' bookmark in file-explorer sidebar.")
        except Exception as e:
            self.append_log_message(f"Error writing sidebar bookmark: {e}")

    def check_and_prompt_dependencies(self):
        """Checks if required packages (nautilus-python, gnome-shell-extension-appindicator) are installed and prompts."""
        import subprocess
        missing = []
        try:
            # Check nautilus-python
            res = subprocess.run(["rpm", "-q", "nautilus-python"], capture_output=True, text=True)
            if res.returncode != 0:
                missing.append("nautilus-python")
        except Exception:
            pass
            
        try:
            # Check appindicator extension
            res = subprocess.run(["rpm", "-q", "gnome-shell-extension-appindicator"], capture_output=True, text=True)
            if res.returncode != 0:
                missing.append("gnome-shell-extension-appindicator")
        except Exception:
            pass
            
        if not missing:
            return # Everything is already set up!
            
        # Missing! Show a beautiful message dialog in Libadwaita
        body_text = "To enable premium native GNOME features, some system extensions are required:\n"
        if "nautilus-python" in missing:
            body_text += "\n• File Sync Badges (Green checks/spinners in Nautilus)"
        if "gnome-shell-extension-appindicator" in missing:
            body_text += "\n• Top Bar Status Tray Icon (App icon next to the WiFi menu)"
            
        body_text += "\n\nWould you like to install them automatically?"
        
        dialog = Adw.MessageDialog(
            transient_for=self,
            heading="Install GNOME System Extensions",
            body=body_text
        )
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("install", "Install Extensions")
        dialog.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)
        
        def on_response(d, response_id):
            if response_id == "install":
                self.append_log_message("Requesting system permission to install GNOME extensions...")
                import threading
                def installer_thread():
                    try:
                        # 1. Install packages
                        cmd = ["pkexec", "dnf", "install", "-y"] + missing
                        proc = subprocess.run(cmd, capture_output=True, text=True)
                        if proc.returncode == 0:
                            GLib.idle_add(self.append_log_message, f"Successfully installed dependencies: {', '.join(missing)}")
                            
                            # 2. Restart Nautilus if it was updated
                            if "nautilus-python" in missing:
                                subprocess.run(["nautilus", "-q"], capture_output=True)
                                GLib.idle_add(self.append_log_message, "Restarted Nautilus file explorer.")
                                
                            # 3. Enable GNOME Extension if it was installed
                            if "gnome-shell-extension-appindicator" in missing:
                                subprocess.run(["gnome-extensions", "enable", "appindicatorsupport@rgcjonas.gmail.com"], capture_output=True)
                                GLib.idle_add(self.append_log_message, "Enabled GNOME AppIndicator Shell Extension.")
                                GLib.idle_add(self.append_log_message, "Note: Please restart your GNOME session (log out & log in) if the WiFi status icon does not appear immediately.")
                        else:
                            GLib.idle_add(self.append_log_message, f"Installation failed: {proc.stderr}")
                    except Exception as e:
                        GLib.idle_add(self.append_log_message, f"Error during installation: {e}")
                t = threading.Thread(target=installer_thread)
                t.daemon = True
                t.start()
                
        dialog.connect("response", on_response)
        dialog.present()

    def on_close_request(self, window):
        """Hides the window instead of closing it to keep running in the background."""
        self.hide()
        self.append_log_message("Rakshak minimized to the background. Relaunch it anytime to wake it up!")
        
        # Send a standard GNOME desktop notification bubble!
        try:
            notification = Gio.Notification.new("Rakshak Running in Background")
            notification.set_body("Rakshak continues to watch your folders. Restore it by relaunching the app!")
            self.app.send_notification("rakshak-bg-notify", notification)
        except Exception as e:
            self.append_log_message(f"Error sending background notification: {e}")
            
        return True # Intercept close request to prevent window destruction

    def setup_tray(self):
        """Launches the background system tray process and sets up communication pipes."""
        import subprocess
        import threading
        
        tray_script = os.path.join(os.path.dirname(__file__), "tray.py")
        try:
            # Launch src/tray.py in a separate Python process
            self.tray_process = subprocess.Popen(
                [sys.executable, tray_script],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1
            )
            
            # Start a background thread to read messages from the tray process
            def read_tray_stdout():
                try:
                    for line in self.tray_process.stdout:
                        msg = line.strip()
                        if msg == "open":
                            GLib.idle_add(self.present)
                        elif msg == "sync":
                            GLib.idle_add(self.on_sync_clicked, None)
                        elif msg == "settings":
                            def show_settings():
                                self.view_stack.set_visible_child_name("settings")
                                self.present()
                            GLib.idle_add(show_settings)
                        elif msg == "logs":
                            def show_logs():
                                self.view_stack.set_visible_child_name("logs")
                                self.present()
                            GLib.idle_add(show_logs)
                        elif msg == "quit":
                            GLib.idle_add(self.force_quit)
                except Exception as e:
                    GLib.idle_add(self.append_log_message, f"Tray communication lost: {e}")
            
            t = threading.Thread(target=read_tray_stdout)
            t.daemon = True
            t.start()
            
            self.append_log_message("System Tray process launched successfully.")
        except Exception as e:
            self.append_log_message(f"Could not launch tray process: {e}")
            
    def force_quit(self):
        """Cleanly stops the watchers, removes timers, stops tray icon process, and exits Gtk."""
        self.stop_watcher()
        self.poller_active = False
        if hasattr(self, "_timer_id") and self._timer_id:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        if hasattr(self, "tray_process") and self.tray_process:
            try:
                self.tray_process.stdin.write("quit\n")
                self.tray_process.stdin.flush()
                self.tray_process.terminate()
            except Exception:
                pass
            self.tray_process = None
        self.app.quit()

class LocalFolderChangeHandler(FileSystemEventHandler):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        
    def on_created(self, event):
        self.callback(event.src_path)
        
    def on_deleted(self, event):
        self.callback(event.src_path)
        
    def on_modified(self, event):
        self.callback(event.src_path)
        
    def on_moved(self, event):
        self.callback(event.dest_path)
