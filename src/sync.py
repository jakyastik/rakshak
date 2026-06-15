import os
import time
import json
import threading
from datetime import datetime, timezone
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from src import config, auth

_is_sync_running = False
_sync_lock = threading.Lock()

def update_file_state(local_abs_path, state):
    """Updates state for a file in ~/.config/rakshak/file_states.json."""
    db_path = os.path.expanduser("~/.config/rakshak/file_states.json")
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    db = {}
    if os.path.exists(db_path):
        try:
            with open(db_path, "r") as f:
                db = json.load(f)
        except Exception:
            pass
    db[local_abs_path] = state
    try:
        with open(db_path, "w") as f:
            json.dump(db, f)
    except Exception:
        pass

def remove_file_state(local_abs_path):
    """Removes a file entry from ~/.config/rakshak/file_states.json."""
    db_path = os.path.expanduser("~/.config/rakshak/file_states.json")
    if os.path.exists(db_path):
        try:
            with open(db_path, "r") as f:
                db = json.load(f)
            if local_abs_path in db:
                del db[local_abs_path]
                with open(db_path, "w") as f:
                    json.dump(db, f)
        except Exception:
            pass

def load_last_local_map():
    path = os.path.expanduser("~/.config/rakshak/last_local_map.json")
    if os.path.exists(path):
        try:
            with open(path, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_last_local_map(all_maps):
    path = os.path.expanduser("~/.config/rakshak/last_local_map.json")
    try:
        with open(path, "w") as f:
            json.dump(all_maps, f)
    except Exception:
        pass

def remove_last_local_map(local_path):
    path = os.path.expanduser("~/.config/rakshak/last_local_map.json")
    if os.path.exists(path):
        try:
            with open(path, "r") as f:
                db = json.load(f)
            if local_path in db:
                del db[local_path]
                with open(path, "w") as f:
                    json.dump(db, f)
        except Exception:
            pass

def check_folder_synced_states(local_map):
    db_path = os.path.expanduser("~/.config/rakshak/file_states.json")
    if not os.path.exists(db_path):
        return False
    try:
        with open(db_path, "r") as f:
            db = json.load(f)
    except Exception:
        return False
        
    for rel_path, item in local_map.items():
        if not item["isFolder"]:
            abs_path = item["absolutePath"]
            if db.get(abs_path) != "synced":
                return False
    return True


def is_sync_running():
    global _is_sync_running
    return _is_sync_running

def scan_local_folder(local_path):
    """Scans the local folder recursively and returns relative_path -> { size, modifiedTime, absolutePath, isFolder }"""
    items = {}
    for root, dirs, files in os.walk(local_path):
        # Scan directories
        for d in dirs:
            abs_dir = os.path.join(root, d)
            rel_dir = os.path.relpath(abs_dir, local_path)
            items[rel_dir] = {
                "size": 0,
                "modifiedTime": int(os.path.getmtime(abs_dir) * 1000),
                "absolutePath": abs_dir,
                "isFolder": True
            }
            
        # Scan files
        for f in files:
            # Ignore special/hidden tracking files
            if f in (".rakshak_info", ".gitignore"):
                continue
            abs_file = os.path.join(root, f)
            rel_file = os.path.relpath(abs_file, local_path)
            items[rel_file] = {
                "size": os.path.getsize(abs_file),
                "modifiedTime": int(os.path.getmtime(abs_file) * 1000),
                "absolutePath": abs_file,
                "isFolder": False
            }
    return items

def scan_drive_folder(drive_service, folder_id, current_rel_path=""):
    """Scans the Google Drive folder recursively and returns relative_path -> { id, size, modifiedTime, isFolder }"""
    items = {}
    page_token = None
    
    while True:
        query = f"'{folder_id}' in parents and trashed = false"
        result = drive_service.files().list(
            q=query,
            fields="nextPageToken, files(id, name, mimeType, size, modifiedTime, createdTime)",
            pageToken=page_token,
            pageSize=1000
        ).execute()
        
        for file in result.get("files", []):
            name = file.get("name")
            rel_path = os.path.join(current_rel_path, name) if current_rel_path else name
            is_folder = file.get("mimeType") == "application/vnd.google-apps.folder"
            
            # Parse RFC3339 string to Unix timestamp in ms
            mtime_str = file.get("modifiedTime")
            mtime_ms = 0
            if mtime_str:
                if mtime_str.endswith("Z"):
                    mtime_str = mtime_str[:-1] + "+00:00"
                try:
                    dt = datetime.fromisoformat(mtime_str)
                    mtime_ms = int(dt.timestamp() * 1000)
                except Exception:
                    pass
                    
            size = int(file.get("size", 0)) if not is_folder else 0
            
            if rel_path in items:
                # Duplicate found! Keep the newest one and delete the older one
                existing = items[rel_path]
                if mtime_ms > existing["modifiedTime"]:
                    old_id = existing["id"]
                    items[rel_path] = {
                        "id": file.get("id"),
                        "size": size,
                        "modifiedTime": mtime_ms,
                        "isFolder": is_folder
                    }
                else:
                    old_id = file.get("id")
                try:
                    drive_service.files().delete(fileId=old_id).execute()
                except Exception:
                    pass
            else:
                items[rel_path] = {
                    "id": file.get("id"),
                    "size": size,
                    "modifiedTime": mtime_ms,
                    "isFolder": is_folder
                }
            
            if is_folder:
                # Recurse subfolders
                sub_items = scan_drive_folder(drive_service, file.get("id"), rel_path)
                items.update(sub_items)
                
        page_token = result.get("nextPageToken")
        if not page_token:
            break
            
    return items

def find_relocated_folder(drive_folder_id):
    """Searches recursively for a relocated folder containing a matching .rakshak_info file."""
    search_roots = [
        os.path.expanduser("~/Google Drive"),
        os.path.expanduser("~/")
    ]
    for root in search_roots:
        if not os.path.exists(root):
            continue
        base_depth = root.count(os.sep)
        max_depth = 4 if root == os.path.expanduser("~/") else 10
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("node_modules", "Cache", "Code Cache")]
            depth = dirpath.count(os.sep) - base_depth
            if depth > max_depth:
                dirnames[:] = []
                continue
            if ".rakshak_info" in filenames:
                info_path = os.path.join(dirpath, ".rakshak_info")
                try:
                    with open(info_path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                        if data.get("driveFolderId") == drive_folder_id:
                            return dirpath
                except Exception:
                    pass
    return None

def get_or_create_drive_folder(drive_service, name, parent_id="root"):
    """Finds or creates a folder with the given name under parent_id."""
    query = f"name = '{name}' and '{parent_id}' in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false"
    try:
        results = drive_service.files().list(q=query, fields="files(id)").execute()
        files = results.get("files", [])
        if files:
            return files[0]["id"]
            
        # Create it
        body = {
            "name": name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id]
        }
        folder = drive_service.files().create(body=body, fields="id").execute()
        return folder["id"]
    except Exception as e:
        raise Exception(f"Failed to resolve/create remote folder '{name}': {e}")

def ensure_drive_path(drive_service, root_folder_id, relative_dir_path, drive_folders_cache):
    """Ensures that a remote folder path exists under backup folder, creating subfolders on-demand."""
    parts = relative_dir_path.replace("\\", "/").split("/")
    current_parent_id = root_folder_id
    current_rel_path = ""
    for part in parts:
        if not part:
            continue
        current_rel_path = os.path.join(current_rel_path, part) if current_rel_path else part
        if current_rel_path in drive_folders_cache:
            current_parent_id = drive_folders_cache[current_rel_path]
        else:
            body = {
                "name": part,
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [current_parent_id]
            }
            folder = drive_service.files().create(body=body, fields="id").execute()
            current_parent_id = folder.get("id")
            drive_folders_cache[current_rel_path] = current_parent_id
    return current_parent_id

def sync_folder(folder_mapping, log_cb, progress_cb):
    """Performs one-way backup (Local -> Google Drive) with remote soft-deletions."""
    creds = auth.get_credentials()
    if not creds:
        raise Exception("Account not authenticated.")
        
    drive = build("drive", "v3", credentials=creds)
    
    local_path = folder_mapping["localPath"]
    backup_name = folder_mapping.get("backupName") or os.path.basename(local_path)
    
    log_cb(f"Starting backup for: {local_path} -> [Google Drive]/Rakshak/{backup_name}")
    
    if not os.path.exists(local_path):
        log_cb(f"Local path '{local_path}' is missing. Attempting automatic relocation detection...")
        new_path = find_relocated_folder(folder_mapping.get("driveFolderId", ""))
        if new_path:
            log_cb(f"Automatically relocated folder to new path: {new_path}")
            local_path = new_path
            folder_mapping["localPath"] = new_path
        else:
            raise Exception(f"Local path '{local_path}' does not exist.")
        
    # 1. Resolve Rakshak/ and Rakshak/Deleted/ folders
    rakshak_root_id = get_or_create_drive_folder(drive, "Rakshak", "root")
    deleted_folder_id = get_or_create_drive_folder(drive, "Deleted", rakshak_root_id)
    
    # 2. Resolve or create unique backup folder inside Rakshak/
    backup_folder_id = get_or_create_drive_folder(drive, backup_name, rakshak_root_id)
    folder_mapping["driveFolderId"] = backup_folder_id
    
    # Write local relocation tracker file
    info_path = os.path.join(local_path, ".rakshak_info")
    try:
        with open(info_path, "w", encoding="utf-8") as f:
            json.dump({"driveFolderId": backup_folder_id, "backupName": backup_name}, f, indent=2)
    except Exception as e:
        log_cb(f"Warning: Could not write relocation tracker file: {e}")
        
    log_cb("Scanning local files...")
    local_map = scan_local_folder(local_path)
    
    # Check if we can skip the sync based on local cache comparisons
    last_maps = load_last_local_map()
    last_map = last_maps.get(local_path)
    
    can_skip = False
    if last_map and check_folder_synced_states(local_map):
        if len(local_map) == len(last_map):
            match = True
            for rel_path, item in local_map.items():
                last_item = last_map.get(rel_path)
                if not last_item:
                    match = False
                    break
                if item["size"] != last_item["size"] or item["modifiedTime"] != last_item["modifiedTime"] or item["isFolder"] != last_item["isFolder"]:
                    match = False
                    break
            if match:
                can_skip = True
                
    if can_skip:
        log_cb("No local changes detected and all files are already synced. Skipping backup.")
        return 0, 0, 0, 0
        
    # Mark local files as syncing
    for rel_path, item in local_map.items():
        if not item["isFolder"]:
            update_file_state(item["absolutePath"], "syncing")
            
    log_cb("Scanning remote backup folder...")
    drive_map = scan_drive_folder(drive, backup_folder_id)
    
    uploads = []
    soft_deletions = []
    dirs_to_create = []
    
    # A. Determine uploads, updates, and folders to create
    for rel_path, local_item in local_map.items():
        remote_item = drive_map.get(rel_path)
        
        if local_item["isFolder"]:
            if not remote_item:
                dirs_to_create.append(rel_path)
            continue
            
        if not remote_item:
            uploads.append({"relPath": rel_path, **local_item, "type": "new"})
        else:
            T_local = local_item["modifiedTime"]
            T_remote = remote_item["modifiedTime"]
            if abs(T_local - T_remote) > 2000 or local_item["size"] != remote_item["size"]:
                uploads.append({"relPath": rel_path, **local_item, "type": "update", "fileId": remote_item["id"]})
            else:
                update_file_state(local_item["absolutePath"], "synced")
                
    # B. Determine soft deletions (Drive items missing locally)
    # Deduplicate: only soft-delete the top-most missing items (parent exists locally)
    for rel_path, remote_item in drive_map.items():
        if rel_path not in local_map:
            parent_dir = os.path.dirname(rel_path)
            if parent_dir == "." or parent_dir == "" or parent_dir in local_map:
                soft_deletions.append({"relPath": rel_path, **remote_item})
            
    total_ops = len(uploads) + len(soft_deletions) + len(dirs_to_create)
    log_cb(f"Backup calculation complete: {len(uploads)} uploads/updates, {len(dirs_to_create)} directory creations, {len(soft_deletions)} soft deletions")
    
    if total_ops == 0:
        log_cb("Backup is already perfectly up-to-date!")
        try:
            last_maps = load_last_local_map()
            serializable_map = {}
            for rel_path, item in local_map.items():
                serializable_map[rel_path] = {
                    "size": item["size"],
                    "modifiedTime": item["modifiedTime"],
                    "isFolder": item["isFolder"]
                }
            last_maps[local_path] = serializable_map
            save_last_local_map(last_maps)
        except Exception as e:
            log_cb(f"Warning: Could not save local map cache: {e}")
        return 0, 0, 0, 0
        
    up_count, del_count = 0, 0
    current_op = 0
    
    # C. Execute Soft Deletions (Move to Rakshak/Deleted/)
    for item in soft_deletions:
        current_op += 1
        log_cb(f"[Archiving Deletion] {item['relPath']} -> Deleted/")
        try:
            file_meta = drive.files().get(fileId=item["id"], fields="parents").execute()
            parents = file_meta.get("parents", [])
            previous_parents = ",".join(parents)
            
            # Format timestamped trace name
            file_name = os.path.basename(item["relPath"])
            timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            new_name = f"[{backup_name}] {item['relPath'].replace(os.sep, '_')}_{timestamp_str}_{file_name}"
            
            drive.files().update(
                fileId=item["id"],
                body={"name": new_name},
                addParents=deleted_folder_id,
                removeParents=previous_parents,
                fields="id"
            ).execute()
            del_count += 1
        except Exception as e:
            log_cb(f"[Error Archiving] {item['relPath']}: {e}")
            
    # D. Execute Directory Creations & Uploads
    drive_folders_cache = {}
    for r_path, r_item in drive_map.items():
        if r_item["isFolder"]:
            drive_folders_cache[r_path] = r_item["id"]
            
    # Ensure missing local subdirectories exist on Google Drive first
    if dirs_to_create:
        log_cb(f"Ensuring {len(dirs_to_create)} local subdirectories exist on Google Drive...")
        # Sort by path length to ensure parent directories are created first
        dirs_to_create.sort(key=len)
        for d_path in dirs_to_create:
            try:
                ensure_drive_path(drive, backup_folder_id, d_path, drive_folders_cache)
            except Exception as e:
                log_cb(f"Error ensuring remote directory path '{d_path}': {e}")
            
    for file in uploads:
        current_op += 1
        parent_dir = os.path.dirname(file["relPath"])
        parent_id = backup_folder_id
        if parent_dir and parent_dir != ".":
            parent_id = ensure_drive_path(drive, backup_folder_id, parent_dir, drive_folders_cache)
            
        file_name = os.path.basename(file["relPath"])
        log_cb(f"[Uploading] {file['relPath']} ({(file['size']/(1024*1024)):.2f} MB)...")
        
        try:
            media = MediaFileUpload(file["absolutePath"], chunksize=1024 * 1024, resumable=True)
            if file["type"] == "new":
                body = {
                    "name": file_name,
                    "parents": [parent_id]
                }
                request = drive.files().create(body=body, media_body=media, fields="id, modifiedTime")
            else:
                request = drive.files().update(fileId=file["fileId"], media_body=media, fields="id, modifiedTime")
                
            response = None
            retries = 5
            while response is None:
                try:
                    status, response = request.next_chunk()
                    if status:
                        percent = int(status.progress() * 100)
                        bytes_tf = int(status.resumable_progress)
                        progress_cb(file["relPath"], percent, bytes_tf, current_op, total_ops)
                    # Reset retries on successful chunk progress
                    retries = 5
                except Exception as e:
                    retries -= 1
                    if retries <= 0:
                        raise e
                    log_cb(f"Upload paused or interrupted: {e}. Retrying in 5 seconds... ({retries} retries left)")
                    time.sleep(5.0)
                    
            mtime_str = response.get("modifiedTime")
            if mtime_str:
                if mtime_str.endswith("Z"):
                    mtime_str = mtime_str[:-1] + "+00:00"
                remote_mtime = datetime.fromisoformat(mtime_str).timestamp()
                os.utime(file["absolutePath"], (remote_mtime, remote_mtime))
                
            up_count += 1
            update_file_state(file["absolutePath"], "synced")
            log_cb(f"[Success] Uploaded: {file['relPath']}")
        except Exception as e:
            update_file_state(file["absolutePath"], "error")
            log_cb(f"[Error Uploading] {file['relPath']}: {e}")
            
    # Update last local map cache if the sync completed
    try:
        last_maps = load_last_local_map()
        serializable_map = {}
        for rel_path, item in local_map.items():
            serializable_map[rel_path] = {
                "size": item["size"],
                "modifiedTime": item["modifiedTime"],
                "isFolder": item["isFolder"]
            }
        last_maps[local_path] = serializable_map
        save_last_local_map(last_maps)
    except Exception as e:
        log_cb(f"Warning: Could not save local map cache: {e}")
        
    return 0, up_count, 0, del_count

def _sync_worker(log_cb, progress_cb, completion_cb):
    global _is_sync_running
    app_config = config.get_config()
    folders = app_config.get("folders", [])
    if not folders:
        log_cb("No backup folders configured. Skip.")
        _is_sync_running = False
        completion_cb(False, "No backup folders configured.")
        return
        
    log_cb(f"Starting global backup on {len(folders)} folders...")
    updated_folders = []
    has_errors = False
    error_msg = ""
    for f in folders:
        try:
            _, up, _, rdel = sync_folder(f, log_cb, progress_cb)
            updated_folders.append({
                **f,
                "lastSynced": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            })
        except Exception as e:
            log_cb(f"Error backing up {f['localPath']}: {e}")
            updated_folders.append(f)
            has_errors = True
            error_msg = str(e)
            
    config.update_config({"folders": updated_folders})
    _is_sync_running = False
    completion_cb(not has_errors, error_msg if has_errors else "All folders backed up successfully!")

def start_sync(log_cb, progress_cb, completion_cb):
    """Triggers global sync in a background thread."""
    global _is_sync_running, _sync_lock
    with _sync_lock:
        if _is_sync_running:
            log_cb("Backup already in progress. Skipping.")
            return False
        _is_sync_running = True
        
    t = threading.Thread(target=_sync_worker, args=(log_cb, progress_cb, completion_cb))
    t.daemon = True
    t.start()
    return True
