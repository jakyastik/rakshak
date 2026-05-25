import os
import time
from datetime import datetime, timezone
import threading
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload

from src import config, auth

import json

_is_sync_running = False
_sync_lock = threading.Lock()

def update_file_state(local_abs_path, state):
    """Updates state for a file in ~/.config/rakshak/file_states.json.
    States: 'synced', 'syncing', 'error', 'not_synced'"""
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

def is_sync_running():
    global _is_sync_running
    return _is_sync_running

def scan_local_folder(local_path):
    """Scans the local folder recursively and returns relative_path -> { size, modifiedTime, absolutePath, isFolder }"""
    items = {}
    
    for root, dirs, files in os.walk(local_path):
        # Scan directories (as folders)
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
                    
            created_str = file.get("createdTime")
            created_ms = mtime_ms
            if created_str:
                if created_str.endswith("Z"):
                    created_str = created_str[:-1] + "+00:00"
                try:
                    dt = datetime.fromisoformat(created_str)
                    created_ms = int(dt.timestamp() * 1000)
                except Exception:
                    pass
            
            size = int(file.get("size", 0)) if not is_folder else 0
            
            items[rel_path] = {
                "id": file.get("id"),
                "size": size,
                "modifiedTime": mtime_ms,
                "createdTime": created_ms,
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

def ensure_drive_path(drive_service, root_folder_id, relative_dir_path, drive_folders_cache):
    """Ensures that a remote folder path exists, creating subfolders on-demand. Returns parent ID."""
    parts = relative_dir_path.replace("\\", "/").split("/")
    current_parent_id = root_folder_id
    current_rel_path = ""
    
    for part in parts:
        if not part:
            continue
        current_rel_path = os.path.join(current_rel_path, part) if current_rel_path else part
        
        # Check cache
        if current_rel_path in drive_folders_cache:
            current_parent_id = drive_folders_cache[current_rel_path]
        else:
            # Create remote directory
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
    """Performs bidirectional sync on a single folder mapping."""
    creds = auth.get_credentials()
    if not creds:
        raise Exception("Account not authenticated.")
        
    drive = build("drive", "v3", credentials=creds)
    
    local_path = folder_mapping["localPath"]
    drive_folder_id = folder_mapping["driveFolderId"]
    last_synced = folder_mapping.get("lastSynced")
    
    log_cb(f"Starting bidirectional sync for: {local_path}")
    
    if not os.path.exists(local_path):
        log_cb(f"Creating local directory: {local_path}")
        os.makedirs(local_path, exist_ok=True)
        
    log_cb(f"Scanning local files...")
    local_map = scan_local_folder(local_path)
    
    # Mark local files as syncing initially
    for rel_path, item in local_map.items():
        if not item["isFolder"]:
            update_file_state(item["absolutePath"], "syncing")
    
    log_cb(f"Scanning remote Google Drive folder...")
    drive_map = scan_drive_folder(drive, drive_folder_id)
    
    T_last = 0
    if last_synced:
        try:
            # '2026-05-25T05:03:00.000Z'
            iso_str = last_synced.replace("Z", "+00:00")
            T_last = int(datetime.fromisoformat(iso_str).timestamp() * 1000)
        except Exception:
            pass
            
    log_cb(f"Last sync marker: {datetime.fromtimestamp(T_last/1000).strftime('%Y-%m-%d %H:%M:%S') if T_last > 0 else 'Never'}")
    
    drive_folders_cache = {}
    for rel_path, item in drive_map.items():
        if item["isFolder"]:
            drive_folders_cache[rel_path] = item["id"]
            
    # Detect and process local moves/renames before comparison!
    if T_last > 0:
        # Find items that exist on Google Drive but are missing locally
        missing_local_items = {}
        for rel_path, remote_item in drive_map.items():
            if rel_path not in local_map:
                key = (remote_item["isFolder"], os.path.basename(rel_path), remote_item["size"])
                missing_local_items[key] = (rel_path, remote_item)
                
        # Find new items locally that are missing on Google Drive
        new_local_items = {}
        for rel_path, local_item in local_map.items():
            if rel_path not in drive_map:
                key = (local_item["isFolder"], os.path.basename(rel_path), local_item["size"])
                new_local_items[key] = (rel_path, local_item)
                
        # Match moves!
        moves_to_execute = []
        for key, (old_rel_path, remote_item) in missing_local_items.items():
            if key in new_local_items:
                new_rel_path, local_item = new_local_items[key]
                moves_to_execute.append((old_rel_path, new_rel_path, remote_item["id"], remote_item["isFolder"], key[1]))
                
        # Sort moves so folders are processed first, and filter out descendants of moved folders!
        moves_to_execute.sort(key=lambda x: x[0].count("/"))
        final_moves = []
        moved_prefixes = []
        
        for old_rel, new_rel, remote_id, is_folder, name in moves_to_execute:
            is_descendant = False
            for prefix in moved_prefixes:
                if old_rel.startswith(prefix):
                    is_descendant = True
                    break
            if is_descendant:
                continue
                
            final_moves.append((old_rel, new_rel, remote_id, is_folder, name))
            if is_folder:
                moved_prefixes.append(old_rel + "/")
                
        # Execute moves on Google Drive instantly!
        for old_rel, new_rel, remote_id, is_folder, name in final_moves:
            log_cb(f"[Moving {'Folder' if is_folder else 'File'} on Drive] {old_rel} -> {new_rel}...")
            try:
                # 1. Update parent on Google Drive
                new_parent_dir = os.path.dirname(new_rel)
                new_parent_id = drive_folder_id
                if new_parent_dir and new_parent_dir != ".":
                    new_parent_id = ensure_drive_path(drive, drive_folder_id, new_parent_dir, drive_folders_cache)
                    
                # Get current parents
                file_info = drive.files().get(fileId=remote_id, fields='parents').execute()
                previous_parents = ",".join(file_info.get('parents', []))
                
                # Perform the move API call
                drive.files().update(
                    fileId=remote_id,
                    addParents=new_parent_id,
                    removeParents=previous_parents,
                    fields='id, parents'
                ).execute()
                
                log_cb(f"[Success] Moved {'folder' if is_folder else 'file'} on Drive: {name}")
            except Exception as e:
                log_cb(f"[Error Moving] {old_rel}: {e}")
                
        # 2. Symmetrically update in-memory maps for ALL matching moves (including children) to prevent redundant uploads/downloads!
        moves_to_execute.sort(key=lambda x: x[0].count("/"))
        for old_rel, new_rel, remote_id, is_folder, name in moves_to_execute:
            if is_folder:
                prefix_old = old_rel + "/"
                prefix_new = new_rel + "/"
                
                updated_drive_map = {}
                for k, v in list(drive_map.items()):
                    if k == old_rel:
                        drive_folders_cache[new_rel] = v["id"]
                        updated_drive_map[new_rel] = v
                    elif k.startswith(prefix_old):
                        new_key = prefix_new + k[len(prefix_old):]
                        updated_drive_map[new_key] = v
                    else:
                        updated_drive_map[k] = v
                drive_map = updated_drive_map
            else:
                # Move single file in drive_map
                if old_rel in drive_map:
                    drive_map[new_rel] = drive_map.pop(old_rel)
                
    downloads = []
    uploads = []
    local_deletions = []
    remote_deletions = []
    
    app_config = config.get_config()
    delete_policy = app_config["settings"].get("deletePolicy", "archive")
    
    # Remote loop (downloads & remote deletions)
    for rel_path, remote_item in drive_map.items():
        local_item = local_map.get(rel_path)
        T_remote = remote_item["modifiedTime"]
        T_created = remote_item.get("createdTime", T_remote)
        
        if remote_item["isFolder"]:
            # Folders only care about deletions based on creation time!
            if not local_item and T_last > 0 and T_created <= T_last + 2000:
                if delete_policy == "clean":
                    remote_deletions.append({"relPath": rel_path, **remote_item, "isFolder": True})
            continue
            
        if local_item:
            T_local = local_item["modifiedTime"]
            if T_remote > T_local + 2000:
                downloads.append({"relPath": rel_path, **remote_item, "reason": "remote newer"})
            elif T_local > T_remote + 2000:
                uploads.append({"relPath": rel_path, **local_item, "type": "update", "fileId": remote_item["id"], "reason": "local newer"})
        else:
            if T_last == 0:
                downloads.append({"relPath": rel_path, **remote_item, "reason": "initial download"})
            else:
                if T_created <= T_last + 2000:
                    if delete_policy == "clean":
                        remote_deletions.append({"relPath": rel_path, **remote_item})
                    else:
                        downloads.append({"relPath": rel_path, **remote_item, "reason": "restore archive"})
                else:
                    downloads.append({"relPath": rel_path, **remote_item, "reason": "new remote"})
                    
    # Local loop (uploads & local deletions)
    for rel_path, local_item in local_map.items():
        remote_item = drive_map.get(rel_path)
        T_local = local_item["modifiedTime"]
        
        if local_item["isFolder"]:
            # Folders only care about deletions
            if not remote_item and T_last > 0 and T_local <= T_last + 2000:
                if delete_policy == "clean":
                    local_deletions.append({"relPath": rel_path, **local_item, "isFolder": True})
            continue
            
        if not remote_item:
            if T_last == 0:
                uploads.append({"relPath": rel_path, **local_item, "type": "new", "reason": "initial upload"})
            else:
                if T_local <= T_last + 2000:
                    if delete_policy == "clean":
                        local_deletions.append({"relPath": rel_path, **local_item})
                    else:
                        uploads.append({"relPath": rel_path, **local_item, "type": "new", "reason": "restore to drive"})
                else:
                    uploads.append({"relPath": rel_path, **local_item, "type": "new", "reason": "new local"})
                    
    total_ops = len(downloads) + len(uploads) + len(local_deletions) + len(remote_deletions)
    log_cb(f"Comparison complete: {len(downloads)} dn, {len(uploads)} up, {len(local_deletions)} local del, {len(remote_deletions)} remote del")
    
    if total_ops == 0:
        log_cb("Files are already perfectly up-to-date!")
        for rel_path, item in local_map.items():
            if not item["isFolder"]:
                update_file_state(item["absolutePath"], "synced")
        return 0, 0, 0, 0
        
    dn_count, up_count, ldel_count, rdel_count = 0, 0, 0, 0
    current_op = 0
    
    # Mark files that are already up-to-date as synced
    changing_local_paths = set()
    for f in uploads:
        changing_local_paths.add(f["absolutePath"])
    for f in downloads:
        changing_local_paths.add(os.path.join(local_path, f["relPath"]))
        
    for rel_path, item in local_map.items():
        if not item["isFolder"] and item["absolutePath"] not in changing_local_paths:
            update_file_state(item["absolutePath"], "synced")
    
    # A. Execute local deletions
    for file in local_deletions:
        log_cb(f"[Deleting Local] {file['relPath']}...")
        try:
            if os.path.exists(file["absolutePath"]):
                if file.get("isFolder"):
                    import shutil
                    shutil.rmtree(file["absolutePath"])
                else:
                    os.remove(file["absolutePath"])
                remove_file_state(file["absolutePath"])
            ldel_count += 1
        except Exception as e:
            log_cb(f"[Error Deleting] {file['relPath']}: {e}")
            
    # B. Execute remote deletions
    for file in remote_deletions:
        log_cb(f"[Deleting Drive] {file['relPath']}...")
        try:
            drive.files().delete(fileId=file["id"]).execute()
            rdel_count += 1
        except Exception as e:
            log_cb(f"[Error Deleting Drive] {file['relPath']}: {e}")
            
    # C. Create local directories for remote folders
    for rel_path, remote_item in drive_map.items():
        if remote_item["isFolder"]:
            dir_path = os.path.join(local_path, rel_path)
            if not os.path.exists(dir_path):
                log_cb(f"[Creating Directory] {rel_path}...")
                os.makedirs(dir_path, exist_ok=True)
                
    # D. Execute Downloads
    for file in downloads:
        current_op += 1
        target_file = os.path.join(local_path, file["relPath"])
        os.makedirs(os.path.dirname(target_file), exist_ok=True)
        
        log_cb(f"[Downloading] {file['relPath']} ({(file['size']/(1024*1024)):.2f} MB)...")
        
        try:
            with open(target_file, "wb") as fh:
                request = drive.files().get_media(fileId=file["id"])
                downloader = MediaIoBaseDownload(fh, request, chunksize=1024 * 1024)
                done = False
                while not done:
                    status, done = downloader.next_chunk()
                    percent = int(status.progress() * 100) if status else 100
                    bytes_tf = int(status.resumable_progress) if status else file["size"]
                    progress_cb(file["relPath"], percent, bytes_tf, current_op, total_ops)
                    
            # Preserving the precise modification timestamp
            mtime_sec = file["modifiedTime"] / 1000
            os.utime(target_file, (mtime_sec, mtime_sec))
            update_file_state(target_file, "synced")
            dn_count += 1
            log_cb(f"[Success] Downloaded: {file['relPath']}")
        except Exception as e:
            update_file_state(target_file, "error")
            log_cb(f"[Error Downloading] {file['relPath']}: {e}")
            
    # E. Execute Uploads
    for file in uploads:
        current_op += 1
        parent_dir = os.path.dirname(file["relPath"])
        
        # Ensure parent exists in remote
        parent_id = drive_folder_id
        if parent_dir and parent_dir != ".":
            parent_id = ensure_drive_path(drive, drive_folder_id, parent_dir, drive_folders_cache)
            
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
            while response is None:
                status, response = request.next_chunk()
                if status:
                    percent = int(status.progress() * 100)
                    bytes_tf = int(status.resumable_progress)
                    progress_cb(file["relPath"], percent, bytes_tf, current_op, total_ops)
                    
            # Retrieve exact modifiedTime from response and align local file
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
            
    return dn_count, up_count, ldel_count, rdel_count

def _sync_worker(log_cb, progress_cb, completion_cb):
    global _is_sync_running
    
    app_config = config.get_config()
    folders = app_config.get("folders", [])
    
    if not folders:
        log_cb("No mapped folders configured. Sync skipped.")
        _is_sync_running = False
        completion_cb(False, "No mapped folders configured.")
        return
        
    log_cb(f"Starting global backup sync on {len(folders)} folders...")
    
    updated_folders = []
    has_errors = False
    error_msg = ""
    
    for f in folders:
        try:
            dn, up, ldel, rdel = sync_folder(f, log_cb, progress_cb)
            updated_folders.append({
                **f,
                "lastSynced": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
            })
        except Exception as e:
            log_cb(f"Error syncing {f['localPath']}: {e}")
            updated_folders.append(f)
            has_errors = True
            error_msg = str(e)
            
    # Save the updated timestamps back in config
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
