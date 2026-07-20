import os
import time
import json
import threading
from datetime import datetime, timezone
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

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

def load_last_sync_map():
    """Loads baseline sync state snapshot for bidirectional comparison."""
    path = os.path.expanduser("~/.config/rakshak/last_local_map.json")
    if os.path.exists(path):
        try:
            with open(path, "r") as f:
                raw_maps = json.load(f)
            normalized_maps = {}
            for folder_path, mapping in raw_maps.items():
                folder_norm = {}
                for rel_path, item in mapping.items():
                    # Support legacy baseline format seamlessly
                    loc_size = item.get("local_size", item.get("size", 0))
                    loc_mtime = item.get("local_mtime", item.get("modifiedTime", 0))
                    rem_size = item.get("remote_size", item.get("size", 0))
                    rem_mtime = item.get("remote_mtime", item.get("modifiedTime", 0))
                    file_id = item.get("id", None)
                    is_folder = item.get("isFolder", False)
                    folder_norm[rel_path] = {
                        "local_size": loc_size,
                        "local_mtime": loc_mtime,
                        "remote_size": rem_size,
                        "remote_mtime": rem_mtime,
                        "id": file_id,
                        "isFolder": is_folder
                    }
                normalized_maps[folder_path] = folder_norm
            return normalized_maps
        except Exception:
            pass
    return {}

def load_last_local_map():
    """Alias for load_last_sync_map to maintain backward compatibility."""
    return load_last_sync_map()

def save_last_sync_map(all_maps):
    """Saves baseline sync snapshot to ~/.config/rakshak/last_local_map.json."""
    path = os.path.expanduser("~/.config/rakshak/last_local_map.json")
    try:
        with open(path, "w") as f:
            json.dump(all_maps, f, indent=2)
    except Exception:
        pass

def save_last_local_map(all_maps):
    """Alias for save_last_sync_map."""
    save_last_sync_map(all_maps)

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
        # Filter hidden / temporary directories
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("node_modules", "Cache", "Code Cache", ".rakshak_deleted")]
        for d in dirs:
            abs_dir = os.path.join(root, d)
            rel_dir = os.path.relpath(abs_dir, local_path)
            items[rel_dir] = {
                "size": 0,
                "modifiedTime": int(os.path.getmtime(abs_dir) * 1000),
                "absolutePath": abs_dir,
                "isFolder": True
            }
            
        for f in files:
            if f in (".rakshak_info", ".gitignore") or f.endswith("~") or f.endswith(".rakshak_tmp"):
                continue
            abs_file = os.path.join(root, f)
            rel_file = os.path.relpath(abs_file, local_path)
            try:
                items[rel_file] = {
                    "size": os.path.getsize(abs_file),
                    "modifiedTime": int(os.path.getmtime(abs_file) * 1000),
                    "absolutePath": abs_file,
                    "isFolder": False
                }
            except Exception:
                pass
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
                # Duplicate found! Keep the newest one and delete older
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

def download_drive_file(drive_service, file_id, local_abs_path, log_cb=None, progress_cb=None, rel_path="", current_op=0, total_ops=0):
    """Downloads a file from Google Drive to local_abs_path with atomic temp replacement and retries."""
    os.makedirs(os.path.dirname(local_abs_path), exist_ok=True)
    request = drive_service.files().get_media(fileId=file_id)
    tmp_path = local_abs_path + ".rakshak_tmp"
    
    retries = 5
    while True:
        try:
            with open(tmp_path, "wb") as fh:
                downloader = MediaIoBaseDownload(fh, request, chunksize=1024 * 1024)
                done = False
                while not done:
                    status, done = downloader.next_chunk()
                    if status and progress_cb:
                        percent = int(status.progress() * 100)
                        bytes_tf = int(status.resumable_progress)
                        progress_cb(rel_path, percent, bytes_tf, current_op, total_ops)
            os.replace(tmp_path, local_abs_path)
            break
        except Exception as e:
            retries -= 1
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except Exception:
                    pass
            if retries <= 0:
                raise e
            if log_cb:
                log_cb(f"Download interrupted: {e}. Retrying in 5s... ({retries} retries left)")
            time.sleep(5.0)

def sync_folder(folder_mapping, log_cb, progress_cb):
    """Performs bidirectional 2-way sync (Local <-> Google Drive) with conflict resolution."""
    creds = auth.get_credentials()
    if not creds:
        raise Exception("Account not authenticated.")
        
    drive = build("drive", "v3", credentials=creds)
    
    local_path = folder_mapping["localPath"]
    backup_name = folder_mapping.get("backupName") or os.path.basename(local_path)
    
    log_cb(f"Starting bidirectional 2-way sync for: {local_path} <-> [Google Drive]/Rakshak/{backup_name}")
    
    if not os.path.exists(local_path):
        log_cb(f"Local path '{local_path}' is missing. Attempting automatic relocation detection...")
        new_path = find_relocated_folder(folder_mapping.get("driveFolderId", ""))
        if new_path:
            log_cb(f"Automatically relocated folder to new path: {new_path}")
            local_path = new_path
            folder_mapping["localPath"] = new_path
        else:
            os.makedirs(local_path, exist_ok=True)
            log_cb(f"Created missing local directory: {local_path}")
        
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
    
    log_cb("Scanning remote Google Drive folder...")
    drive_map = scan_drive_folder(drive, backup_folder_id)
    
    all_baseline = load_last_sync_map()
    baseline_map = all_baseline.get(local_path, {})
    
    # Check if we can skip sync based on tri-party cache comparison
    can_skip = False
    if baseline_map and check_folder_synced_states(local_map):
        if len(local_map) == len(baseline_map) == len(drive_map):
            match = True
            for rel_path, l_item in local_map.items():
                b_item = baseline_map.get(rel_path)
                d_item = drive_map.get(rel_path)
                if not b_item or not d_item:
                    match = False
                    break
                if (l_item["size"] != b_item["local_size"] or
                    abs(l_item["modifiedTime"] - b_item["local_mtime"]) > 2000 or
                    d_item["size"] != b_item["remote_size"] or
                    abs(d_item["modifiedTime"] - b_item["remote_mtime"]) > 2000):
                    match = False
                    break
            if match:
                can_skip = True
                
    if can_skip:
        log_cb("No local or remote changes detected. Folders are perfectly in sync.")
        return 0, 0, 0, 0
        
    # Categorize changes
    uploads = []
    downloads = []
    soft_deletions_remote = []
    deletions_local = []
    dirs_to_create_remote = []
    dirs_to_create_local = []
    
    all_paths = set(local_map.keys()) | set(drive_map.keys()) | set(baseline_map.keys())
    
    for rel_path in sorted(all_paths):
        L = local_map.get(rel_path)
        R = drive_map.get(rel_path)
        B = baseline_map.get(rel_path)
        
        is_folder = (L and L["isFolder"]) or (R and R["isFolder"]) or (B and B["isFolder"])
        
        if is_folder:
            if L and not R:
                if B:
                    deletions_local.append(rel_path)
                else:
                    dirs_to_create_remote.append(rel_path)
            elif R and not L:
                if B:
                    parent_dir = os.path.dirname(rel_path)
                    if parent_dir == "." or parent_dir == "" or parent_dir in local_map:
                        soft_deletions_remote.append({"relPath": rel_path, **R})
                else:
                    dirs_to_create_local.append(rel_path)
            continue
            
        # File operations logic
        if L and R:
            if not B:
                # No baseline: initial sync or newly added on both
                t_loc = L["modifiedTime"]
                t_rem = R["modifiedTime"]
                diff = abs(t_loc - t_rem)
                if diff <= 2000 and L["size"] == R["size"]:
                    update_file_state(L["absolutePath"], "synced")
                elif t_loc > t_rem:
                    uploads.append({"relPath": rel_path, **L, "type": "update", "fileId": R["id"]})
                else:
                    downloads.append({"relPath": rel_path, **R, "type": "update", "localAbsPath": L["absolutePath"]})
            else:
                loc_chg = (L["size"] != B.get("local_size", -1) or abs(L["modifiedTime"] - B.get("local_mtime", 0)) > 2000)
                rem_chg = (R["size"] != B.get("remote_size", -1) or abs(R["modifiedTime"] - B.get("remote_mtime", 0)) > 2000)
                
                if not loc_chg and not rem_chg:
                    update_file_state(L["absolutePath"], "synced")
                elif loc_chg and not rem_chg:
                    uploads.append({"relPath": rel_path, **L, "type": "update", "fileId": R["id"]})
                elif rem_chg and not loc_chg:
                    downloads.append({"relPath": rel_path, **R, "type": "update", "localAbsPath": L["absolutePath"]})
                else:
                    # Conflict! Concurrent modifications on both sides
                    t_loc = L["modifiedTime"]
                    t_rem = R["modifiedTime"]
                    timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
                    if t_rem > t_loc:
                        # Remote is newer. Archive local copy, download remote
                        dir_name, file_name = os.path.split(L["absolutePath"])
                        name_part, ext_part = os.path.splitext(file_name)
                        conflict_local_name = f"{name_part} (Local Conflict {timestamp_str}){ext_part}"
                        conflict_local_path = os.path.join(dir_name, conflict_local_name)
                        try:
                            os.rename(L["absolutePath"], conflict_local_path)
                            log_cb(f"[Conflict Resolved] Preserved local copy as '{conflict_local_name}'")
                        except Exception as e:
                            log_cb(f"Warning preserving conflict file: {e}")
                        downloads.append({"relPath": rel_path, **R, "type": "update", "localAbsPath": L["absolutePath"]})
                    else:
                        # Local is newer. Upload local copy, download remote copy as conflict file
                        dir_name, file_name = os.path.split(L["absolutePath"])
                        name_part, ext_part = os.path.splitext(file_name)
                        conflict_remote_rel = os.path.join(os.path.dirname(rel_path), f"{name_part} (Drive Conflict {timestamp_str}){ext_part}")
                        conflict_remote_abs = os.path.join(local_path, conflict_remote_rel)
                        downloads.append({"relPath": conflict_remote_rel, "id": R["id"], "size": R["size"], "modifiedTime": R["modifiedTime"], "type": "new", "localAbsPath": conflict_remote_abs})
                        uploads.append({"relPath": rel_path, **L, "type": "update", "fileId": R["id"]})
        elif L and not R:
            if B:
                deletions_local.append(rel_path)
            else:
                uploads.append({"relPath": rel_path, **L, "type": "new"})
        elif R and not L:
            if B:
                parent_dir = os.path.dirname(rel_path)
                if parent_dir == "." or parent_dir == "" or parent_dir in local_map:
                    soft_deletions_remote.append({"relPath": rel_path, **R})
            else:
                local_abs = os.path.join(local_path, rel_path)
                downloads.append({"relPath": rel_path, **R, "type": "new", "localAbsPath": local_abs})
                
    total_ops = (len(uploads) + len(downloads) + len(dirs_to_create_remote) +
                 len(dirs_to_create_local) + len(soft_deletions_remote) + len(deletions_local))
                 
    log_cb(f"Sync calculation complete: {len(downloads)} downloads, {len(uploads)} uploads, "
           f"{len(dirs_to_create_local)} local dirs, {len(dirs_to_create_remote)} remote dirs, "
           f"{len(deletions_local)} local deletions, {len(soft_deletions_remote)} remote soft-deletions.")
           
    if total_ops == 0:
        log_cb("Folders are already perfectly up-to-date!")
        # Save baseline map
        try:
            baseline_entry = {}
            for rel_p, l_item in local_map.items():
                r_item = drive_map.get(rel_p)
                baseline_entry[rel_p] = {
                    "local_size": l_item["size"],
                    "local_mtime": l_item["modifiedTime"],
                    "remote_size": r_item["size"] if r_item else l_item["size"],
                    "remote_mtime": r_item["modifiedTime"] if r_item else l_item["modifiedTime"],
                    "id": r_item["id"] if r_item else None,
                    "isFolder": l_item["isFolder"]
                }
            all_baseline[local_path] = baseline_entry
            save_last_sync_map(all_baseline)
        except Exception as e:
            log_cb(f"Warning saving sync baseline: {e}")
        return 0, 0, 0, 0
        
    down_count, up_count, loc_del_count, rem_del_count = 0, 0, 0, 0
    current_op = 0
    
    # 1. Create missing local directories
    if dirs_to_create_local:
        log_cb(f"Creating {len(dirs_to_create_local)} missing local subdirectories...")
        for d_rel in sorted(dirs_to_create_local, key=len):
            d_abs = os.path.join(local_path, d_rel)
            os.makedirs(d_abs, exist_ok=True)
            log_cb(f"[Directory Created] Local: {d_rel}")
            
    # 2. Execute Local Deletions (Remote Deletions applied locally)
    app_config = config.get_config()
    delete_policy = app_config.get("settings", {}).get("deletePolicy", "clean")
    
    for rel_p in deletions_local:
        current_op += 1
        abs_p = os.path.join(local_path, rel_p)
        if os.path.exists(abs_p):
            log_cb(f"[Deleting Local Item] {rel_p} (Policy: {delete_policy})")
            try:
                if delete_policy == "archive":
                    trash_dir = os.path.join(local_path, ".rakshak_deleted")
                    os.makedirs(trash_dir, exist_ok=True)
                    target_name = f"{rel_p.replace(os.sep, '_')}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
                    os.rename(abs_p, os.path.join(trash_dir, target_name))
                else:
                    if os.path.isdir(abs_p):
                        import shutil
                        shutil.rmtree(abs_p, ignore_errors=True)
                    else:
                        os.remove(abs_p)
                remove_file_state(abs_p)
                loc_del_count += 1
            except Exception as e:
                log_cb(f"[Error Deleting Local] {rel_p}: {e}")
                
    # 3. Execute Remote Soft Deletions (Local Deletions applied remotely)
    for item in soft_deletions_remote:
        current_op += 1
        log_cb(f"[Archiving Remote Deletion] {item['relPath']} -> Deleted/")
        try:
            file_meta = drive.files().get(fileId=item["id"], fields="parents").execute()
            parents = file_meta.get("parents", [])
            previous_parents = ",".join(parents)
            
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
            rem_del_count += 1
        except Exception as e:
            log_cb(f"[Error Archiving Remote] {item['relPath']}: {e}")
            
    # 4. Create missing remote subdirectories on Google Drive
    drive_folders_cache = {}
    for r_path, r_item in drive_map.items():
        if r_item["isFolder"]:
            drive_folders_cache[r_path] = r_item["id"]
            
    if dirs_to_create_remote:
        log_cb(f"Ensuring {len(dirs_to_create_remote)} subdirectories exist on Google Drive...")
        dirs_to_create_remote.sort(key=len)
        for d_path in dirs_to_create_remote:
            try:
                ensure_drive_path(drive, backup_folder_id, d_path, drive_folders_cache)
            except Exception as e:
                log_cb(f"Error ensuring remote directory path '{d_path}': {e}")
                
    # 5. Execute Downloads (Google Drive -> Local)
    for file in downloads:
        current_op += 1
        abs_path = file["localAbsPath"]
        log_cb(f"[Downloading] {file['relPath']} ({(file['size']/(1024*1024)):.2f} MB)...")
        try:
            update_file_state(abs_path, "syncing")
            download_drive_file(
                drive, file["id"], abs_path,
                log_cb=log_cb, progress_cb=progress_cb,
                rel_path=file["relPath"], current_op=current_op, total_ops=total_ops
            )
            mtime_ms = file["modifiedTime"]
            if mtime_ms > 0:
                mtime_sec = mtime_ms / 1000.0
                os.utime(abs_path, (mtime_sec, mtime_sec))
            update_file_state(abs_path, "synced")
            down_count += 1
            log_cb(f"[Success] Downloaded: {file['relPath']}")
        except Exception as e:
            update_file_state(abs_path, "error")
            log_cb(f"[Error Downloading] {file['relPath']}: {e}")
            
    # 6. Execute Uploads (Local -> Google Drive)
    for file in uploads:
        current_op += 1
        parent_dir = os.path.dirname(file["relPath"])
        parent_id = backup_folder_id
        if parent_dir and parent_dir != ".":
            parent_id = ensure_drive_path(drive, backup_folder_id, parent_dir, drive_folders_cache)
            
        file_name = os.path.basename(file["relPath"])
        log_cb(f"[Uploading] {file['relPath']} ({(file['size']/(1024*1024)):.2f} MB)...")
        
        try:
            update_file_state(file["absolutePath"], "syncing")
            media = MediaFileUpload(file["absolutePath"], chunksize=1024 * 1024, resumable=True)
            if file["type"] == "new":
                body = {"name": file_name, "parents": [parent_id]}
                request = drive.files().create(body=body, media_body=media, fields="id, modifiedTime")
            else:
                request = drive.files().update(fileId=file["fileId"], media_body=media, fields="id, modifiedTime")
                
            response = None
            retries = 5
            while response is None:
                try:
                    status, response = request.next_chunk()
                    if status and progress_cb:
                        percent = int(status.progress() * 100)
                        bytes_tf = int(status.resumable_progress)
                        progress_cb(file["relPath"], percent, bytes_tf, current_op, total_ops)
                    retries = 5
                except Exception as e:
                    retries -= 1
                    if retries <= 0:
                        raise e
                    log_cb(f"Upload interrupted: {e}. Retrying in 5s... ({retries} retries left)")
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
            
    # 7. Save baseline sync map snapshot
    try:
        final_local = scan_local_folder(local_path)
        final_drive = scan_drive_folder(drive, backup_folder_id)
        baseline_entry = {}
        for rel_p, l_item in final_local.items():
            r_item = final_drive.get(rel_p)
            baseline_entry[rel_p] = {
                "local_size": l_item["size"],
                "local_mtime": l_item["modifiedTime"],
                "remote_size": r_item["size"] if r_item else l_item["size"],
                "remote_mtime": r_item["modifiedTime"] if r_item else l_item["modifiedTime"],
                "id": r_item["id"] if r_item else None,
                "isFolder": l_item["isFolder"]
            }
        all_baseline[local_path] = baseline_entry
        save_last_sync_map(all_baseline)
    except Exception as e:
        log_cb(f"Warning saving sync baseline: {e}")
        
    return down_count, up_count, loc_del_count, rem_del_count

def _sync_worker(log_cb, progress_cb, completion_cb):
    global _is_sync_running
    app_config = config.get_config()
    folders = app_config.get("folders", [])
    if not folders:
        log_cb("No backup folders configured. Skip.")
        _is_sync_running = False
        completion_cb(False, "No backup folders configured.")
        return
        
    log_cb(f"Starting global 2-way sync on {len(folders)} folders...")
    updated_folders = []
    has_errors = False
    error_msg = ""
    for f in folders:
        try:
            down, up, ldel, rdel = sync_folder(f, log_cb, progress_cb)
            log_cb(f"Folder '{f['localPath']}' sync complete: {up} uploaded, {down} downloaded, {ldel} deleted locally, {rdel} archived remotely.")
            updated_folders.append({
                **f,
                "lastSynced": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            })
        except Exception as e:
            log_cb(f"Error syncing {f['localPath']}: {e}")
            updated_folders.append(f)
            has_errors = True
            error_msg = str(e)
            
    config.update_config({"folders": updated_folders})
    _is_sync_running = False
    completion_cb(not has_errors, error_msg if has_errors else "All folders synchronized successfully!")

def start_sync(log_cb, progress_cb, completion_cb):
    """Triggers global sync in a background thread."""
    global _is_sync_running, _sync_lock
    with _sync_lock:
        if _is_sync_running:
            log_cb("Sync already in progress. Skipping.")
            return False
        _is_sync_running = True
        
    t = threading.Thread(target=_sync_worker, args=(log_cb, progress_cb, completion_cb))
    t.daemon = True
    t.start()
    return True

