import os
import threading
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Gdk, GLib, Adw
from googleapiclient.discovery import build

from src import auth

class DriveFolderPicker(Gtk.Window):
    def __init__(self, parent_window, on_selected_callback):
        super().__init__(
            title="Select Google Drive Folder",
            transient_for=parent_window,
            modal=True,
            default_width=500,
            default_height=450,
            resizable=False
        )
        
        self.on_selected_callback = on_selected_callback
        self.current_folder_id = "root"
        self.history = [{"id": "root", "name": "My Drive"}]
        self.selected_folder = None # {"id", "name"}
        
        # Build UI
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.set_child(main_box)
        
        # 1. Header Bar
        header = Adw.HeaderBar(show_end_title_buttons=False)
        title_label = Gtk.Label()
        title_label.set_markup("<span weight='bold'>Select Google Drive Folder</span>")
        header.set_title_widget(title_label)
        
        # Close Button
        btn_close = Gtk.Button(icon_name="window-close-symbolic")
        btn_close.set_has_frame(False)
        btn_close.connect("clicked", lambda x: self.destroy())
        header.pack_end(btn_close)
        
        # Set custom header as window titlebar
        self.set_titlebar(header)
        
        # 2. Body Area
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_margin_start(16)
        body.set_margin_end(16)
        body.set_margin_top(12)
        body.set_margin_bottom(12)
        body.set_vexpand(True)
        main_box.append(body)
        
        # Breadcrumbs bar
        self.breadcrumbs_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.breadcrumbs_box.add_css_class("linked")
        body.append(self.breadcrumbs_box)
        
        # Scrolled List Box container
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)
        scroll.set_propagate_natural_height(True)
        scroll.add_css_class("card")
        body.append(scroll)
        
        # Directory ListBox
        self.list_box = Gtk.ListBox()
        self.list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list_box.connect("row-selected", self.on_row_selected)
        scroll.set_child(self.list_box)
        
        # Double Click Gestures
        click_gesture = Gtk.GestureClick()
        click_gesture.connect("released", self.on_row_double_click)
        self.list_box.add_controller(click_gesture)
        
        # Loader Spinner Overlay
        self.spinner = Gtk.Spinner()
        self.spinner.set_halign(Gtk.Align.CENTER)
        self.spinner.set_valign(Gtk.Align.CENTER)
        self.spinner.set_vexpand(True)
        
        # 3. Footer Bar
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        footer.set_halign(Gtk.Align.END)
        footer.set_margin_start(16)
        footer.set_margin_end(16)
        footer.set_margin_bottom(16)
        main_box.append(footer)
        
        btn_cancel = Gtk.Button(label="Cancel")
        btn_cancel.connect("clicked", lambda x: self.destroy())
        footer.append(btn_cancel)
        
        self.btn_select = Gtk.Button(label="Select Folder")
        self.btn_select.add_css_class("suggested-action")
        self.btn_select.set_sensitive(False)
        self.btn_select.connect("clicked", self.on_confirm)
        footer.append(self.btn_select)
        
        # Start Loading Root folders
        self.load_folders()

    def _clear_list_box(self):
        while True:
            child = self.list_box.get_first_child()
            if not child:
                break
            self.list_box.remove(child)

    def load_folders(self):
        """Loads folders in a background thread to keep GTK main thread responsive."""
        self._clear_list_box()
        
        # Display Spinner
        self.list_box.append(self.spinner)
        self.spinner.start()
        
        self.btn_select.set_sensitive(False)
        self.btn_select.set_label("Select Folder")
        self.selected_folder = None
        
        # Render Breadcrumbs
        self.render_breadcrumbs()
        
        t = threading.Thread(target=self._fetch_drive_folders_worker)
        t.daemon = True
        t.start()

    def _fetch_drive_folders_worker(self):
        creds = auth.get_credentials()
        if not creds:
            GLib.idle_add(self._on_fetch_error, "Authentication expired.")
            return
            
        try:
            drive = build("drive", "v3", credentials=creds)
            query = f"'{self.current_folder_id}' in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
            response = drive.files().list(
                q=query,
                fields="files(id, name)",
                orderBy="name",
                pageSize=1000
            ).execute()
            
            folders = response.get("files", [])
            GLib.idle_add(self._on_fetch_success, folders)
        except Exception as e:
            GLib.idle_add(self._on_fetch_error, str(e))

    def _on_fetch_success(self, folders):
        self.spinner.stop()
        self._clear_list_box()
        
        if not folders:
            # Empty state
            lbl = Gtk.Label(label="No subfolders found.")
            lbl.set_margin_top(40)
            lbl.set_margin_bottom(40)
            lbl.add_css_class("dim-label")
            self.list_box.append(lbl)
            return
            
        for folder in folders:
            row = Gtk.ListBoxRow()
            row.folder_data = folder
            
            row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row_box.set_margin_start(12)
            row_box.set_margin_end(12)
            row_box.set_margin_top(8)
            row_box.set_margin_bottom(8)
            row.set_child(row_box)
            
            icon = Gtk.Image(icon_name="folder-symbolic")
            icon.add_css_class("accent")
            row_box.append(icon)
            
            lbl = Gtk.Label(label=folder["name"])
            lbl.set_halign(Gtk.Align.START)
            row_box.append(lbl)
            
            self.list_box.append(row)

    def _on_fetch_error(self, err_msg):
        self.spinner.stop()
        self._clear_list_box()
        
        lbl = Gtk.Label(label=f"Error: {err_msg}")
        lbl.set_margin_top(40)
        lbl.set_margin_bottom(40)
        lbl.add_css_class("error")
        self.list_box.append(lbl)

    def render_breadcrumbs(self):
        """Redraws the navigation bar row based on history."""
        # Clear old items
        while True:
            child = self.breadcrumbs_box.get_first_child()
            if not child:
                break
            self.breadcrumbs_box.remove(child)
            
        for index, crumb in enumerate(self.history):
            btn = Gtk.Button(label=crumb["name"])
            btn.set_has_frame(False)
            btn.add_css_class("flat")
            
            if index == len(self.history) - 1:
                btn.set_sensitive(False)
                btn.add_css_class("bold")
            else:
                # Bind back-navigation click
                btn.connect("clicked", self.on_breadcrumb_click, index)
                
            self.breadcrumbs_box.append(btn)
            
            # Separator
            if index < len(self.history) - 1:
                sep = Gtk.Label(label="›")
                sep.add_css_class("dim-label")
                self.breadcrumbs_box.append(sep)

    def on_breadcrumb_click(self, btn, history_index):
        self.history = self.history[:history_index + 1]
        self.current_folder_id = self.history[-1]["id"]
        self.load_folders()

    def on_row_selected(self, list_box, row):
        if not row or not hasattr(row, "folder_data"):
            return
        
        folder = row.folder_data
        self.selected_folder = folder
        self.btn_select.set_sensitive(True)
        self.btn_select.set_label(f'Select "{folder["name"]}"')

    def on_row_double_click(self, gesture, n_press, x, y):
        # We only care about double clicks
        if n_press != 2:
            return
            
        row = self.list_box.get_selected_row()
        if not row or not hasattr(row, "folder_data"):
            return
            
        folder = row.folder_data
        self.history.append({"id": folder["id"], "name": folder["name"]})
        self.current_folder_id = folder["id"]
        self.load_folders()

    def on_confirm(self, btn):
        if self.selected_folder:
            self.on_selected_callback(self.selected_folder["id"], self.selected_folder["name"])
            self.destroy()
