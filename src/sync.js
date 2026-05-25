const fs = require('fs');
const path = require('path');
const { Transform } = require('stream');
const { google } = require('googleapis');
const chokidar = require('chokidar');
const authManager = require('./auth');
const configManager = require('./config');

// Keep track of active file watchers
let watchers = {};
// Is sync currently running?
let isSyncRunning = false;

/**
 * A custom stream that tracks the bytes read and calls a progress callback.
 */
class ProgressStream extends Transform {
  constructor(totalSize, onProgress) {
    super();
    this.totalSize = totalSize;
    this.bytesRead = 0;
    this.onProgress = onProgress;
  }

  _transform(chunk, encoding, callback) {
    this.bytesRead += chunk.length;
    const percent = this.totalSize > 0 ? Math.round((this.bytesRead / this.totalSize) * 100) : 100;
    this.onProgress(percent, this.bytesRead);
    this.push(chunk);
    callback();
  }
}

/**
 * Recursively scans a local folder and records file stats.
 */
function scanLocalFolder(localDir, baseDir = localDir) {
  let results = {};
  if (!fs.existsSync(localDir)) return results;

  const items = fs.readdirSync(localDir, { withFileTypes: true });
  for (const item of items) {
    const fullPath = path.join(localDir, item.name);
    const relPath = path.relative(baseDir, fullPath);

    if (item.isDirectory()) {
      // Add folder itself
      results[relPath] = {
        relativePath: relPath,
        absolutePath: fullPath,
        isFolder: true
      };
      // Scan children
      Object.assign(results, scanLocalFolder(fullPath, baseDir));
    } else if (item.isFile()) {
      const stats = fs.statSync(fullPath);
      results[relPath] = {
        relativePath: relPath,
        absolutePath: fullPath,
        size: stats.size,
        modifiedTime: stats.mtimeMs,
        isFolder: false
      };
    }
  }
  return results;
}

/**
 * Recursively fetches file metadata from Google Drive for a target folder ID.
 */
async function scanDriveFolder(drive, folderId, currentRelativePath = '') {
  let driveMap = {};
  let files = [];
  let pageToken = null;

  try {
    do {
      const response = await drive.files.list({
        q: `'${folderId}' in parents and trashed = false`,
        fields: 'nextPageToken, files(id, name, mimeType, size, modifiedTime)',
        pageSize: 1000,
        pageToken
      });
      files = files.concat(response.data.files || []);
      pageToken = response.data.nextPageToken;
    } while (pageToken);

    for (const file of files) {
      const relPath = currentRelativePath ? `${currentRelativePath}/${file.name}` : file.name;
      const isFolder = file.mimeType === 'application/vnd.google-apps.folder';

      driveMap[relPath] = {
        id: file.id,
        name: file.name,
        mimeType: file.mimeType,
        size: isFolder ? 0 : parseInt(file.size || '0', 10),
        modifiedTime: isFolder ? 0 : new Date(file.modifiedTime).getTime(),
        isFolder
      };

      if (isFolder) {
        const subMap = await scanDriveFolder(drive, file.id, relPath);
        Object.assign(driveMap, subMap);
      }
    }
  } catch (error) {
    console.error(`Error scanning Google Drive folder ${folderId}:`, error);
  }

  return driveMap;
}

/**
 * Helper to ensure a specific folder path exists on Drive.
 * Uses a local cache to avoid redundant API requests.
 */
async function ensureDrivePath(drive, rootFolderId, relativePath, driveFoldersCache) {
  if (!relativePath) return rootFolderId;

  const parts = relativePath.split('/').filter(Boolean);
  let currentParentId = rootFolderId;
  let accumulatedPath = '';

  for (const part of parts) {
    accumulatedPath = accumulatedPath ? `${accumulatedPath}/${part}` : part;

    if (driveFoldersCache[accumulatedPath]) {
      currentParentId = driveFoldersCache[accumulatedPath];
    } else {
      // Create folder on Drive
      console.log(`Creating Drive folder: ${accumulatedPath}`);
      const response = await drive.files.create({
        requestBody: {
          name: part,
          mimeType: 'application/vnd.google-apps.folder',
          parents: [currentParentId]
        },
        fields: 'id'
      });
      const newFolderId = response.data.id;
      driveFoldersCache[accumulatedPath] = newFolderId;
      currentParentId = newFolderId;
    }
  }
  return currentParentId;
}

/**
 * Creates a root folder in Google Drive named after the local folder
 * if it doesn't already exist.
 */
async function createRootDriveFolder(drive, folderName) {
  console.log(`Creating root Drive folder: ${folderName}`);
  const response = await drive.files.create({
    requestBody: {
      name: folderName,
      mimeType: 'application/vnd.google-apps.folder'
    },
    fields: 'id'
  });
  return response.data.id;
}

/**
 * Downloads a file from Google Drive to local disk, streaming with a progress callback.
 */
async function downloadFileFromDrive(drive, fileId, localFilePath, size, progressCallback) {
  // Ensure the local target folder exists
  const parentDir = path.dirname(localFilePath);
  if (!fs.existsSync(parentDir)) {
    fs.mkdirSync(parentDir, { recursive: true });
  }

  const dest = fs.createWriteStream(localFilePath);
  const response = await drive.files.get(
    { fileId: fileId, alt: 'media' },
    { responseType: 'stream' }
  );

  return new Promise((resolve, reject) => {
    let bytesRead = 0;
    
    response.data
      .on('data', (chunk) => {
        bytesRead += chunk.length;
        const percent = size > 0 ? Math.round((bytesRead / size) * 100) : 100;
        progressCallback(percent, bytesRead);
      })
      .on('end', () => {
        dest.end();
      })
      .on('error', (err) => {
        dest.close();
        reject(err);
      });

    dest.on('finish', () => {
      resolve();
    });

    dest.on('error', (err) => {
      reject(err);
    });
  });
}

/**
 * Performs bidirectional synchronization for a single folder mapping.
 * 
 * @param {Object} folderMapping Folder structure { localPath, driveFolderId, lastSynced }
 * @param {Function} logCallback Receives string log messages
 * @param {Function} progressCallback Receives (file, percent, bytesTransferred, activeSyncs)
 */
async function syncFolder(folderMapping, logCallback, progressCallback) {
  const oauth2Client = authManager.getAuthenticatedClient();
  const drive = google.drive({ version: 'v3', auth: oauth2Client });
  const { localPath, driveFolderId, lastSynced } = folderMapping;

  logCallback(`Starting bidirectional sync for: ${localPath}`);

  // 1. Ensure local path exists
  if (!fs.existsSync(localPath)) {
    logCallback(`Creating local directory: ${localPath}`);
    fs.mkdirSync(localPath, { recursive: true });
  }

  // 2. Resolve Drive Folder ID
  if (!driveFolderId) {
    throw new Error('Google Drive folder ID is missing. Cannot sync.');
  }

  // 3. Scan Local and Remote Files
  logCallback(`Scanning local filesystem under: ${localPath}...`);
  const localMap = scanLocalFolder(localPath);

  logCallback(`Scanning Google Drive folder (ID: ${driveFolderId})...`);
  const driveMap = await scanDriveFolder(drive, driveFolderId);

  // Parse last synced timestamp (T_last)
  const T_last = lastSynced ? new Date(lastSynced).getTime() : 0;
  logCallback(`Last sync completed at: ${lastSynced ? new Date(lastSynced).toLocaleString() : 'Never (First Sync)'}`);

  // Initialize Drive folder cache with existing remote folders
  const driveFoldersCache = {};
  for (const [relPath, item] of Object.entries(driveMap)) {
    if (item.isFolder) {
      driveFoldersCache[relPath] = item.id;
    }
  }

  // Determine Actions
  const downloads = []; // files to download from Drive
  const uploads = [];   // files to upload from local
  const localDeletions = []; // local files to delete
  const remoteDeletions = []; // remote files to delete

  const config = configManager.getConfig();
  const deletePolicy = config.settings.deletePolicy;

  // Case 1: Loop through driveMap (Remote items)
  for (const [relPath, remoteItem] of Object.entries(driveMap)) {
    if (remoteItem.isFolder) continue;

    const localItem = localMap[relPath];
    const T_remote = remoteItem.modifiedTime;

    if (localItem) {
      const T_local = localItem.modifiedTime;
      
      if (T_remote > T_local + 2000) {
        downloads.push({ relPath, ...remoteItem, reason: 'remote newer' });
      } else if (T_local > T_remote + 2000) {
        uploads.push({ relPath, ...localItem, type: 'update', fileId: remoteItem.id, reason: 'local newer' });
      }
    } else {
      if (T_last === 0) {
        downloads.push({ relPath, ...remoteItem, reason: 'initial download' });
      } else {
        if (T_remote <= T_last + 2000) {
          if (deletePolicy === 'clean') {
            remoteDeletions.push({ relPath, ...remoteItem });
          } else {
            downloads.push({ relPath, ...remoteItem, reason: 'restore archive' });
          }
        } else {
          downloads.push({ relPath, ...remoteItem, reason: 'new remote' });
        }
      }
    }
  }

  // Case 2: Loop through localMap (Local items)
  for (const [relPath, localItem] of Object.entries(localMap)) {
    if (localItem.isFolder) continue;

    const remoteItem = driveMap[relPath];
    const T_local = localItem.modifiedTime;

    if (!remoteItem) {
      if (T_last === 0) {
        uploads.push({ relPath, ...localItem, type: 'new', reason: 'initial upload' });
      } else {
        if (T_local <= T_last + 2000) {
          if (deletePolicy === 'clean') {
            localDeletions.push({ relPath, ...localItem });
          } else {
            uploads.push({ relPath, ...localItem, type: 'new', reason: 'restore to drive' });
          }
        } else {
          uploads.push({ relPath, ...localItem, type: 'new', reason: 'new local' });
        }
      }
    }
  }

  const totalOps = downloads.length + uploads.length + localDeletions.length + remoteDeletions.length;
  logCallback(`Comparison complete:`);
  logCallback(`- ${downloads.length} files to download`);
  logCallback(`- ${uploads.length} files to upload/update`);
  logCallback(`- ${localDeletions.length} files to delete locally`);
  logCallback(`- ${remoteDeletions.length} files to delete on Drive`);

  if (totalOps === 0) {
    logCallback(`Sync finished. All files are up to date!`);
    return { uploaded: 0, downloaded: 0, deletedLocal: 0, deletedRemote: 0 };
  }

  let downloadedCount = 0;
  let uploadedCount = 0;
  let deletedLocalCount = 0;
  let deletedRemoteCount = 0;
  let currentProgressOp = 0;

  // --- Step A: Local Deletions ---
  for (const file of localDeletions) {
    logCallback(`[Deleting Local] ${file.relativePath}...`);
    try {
      if (fs.existsSync(file.absolutePath)) {
        fs.unlinkSync(file.absolutePath);
      }
      deletedLocalCount++;
    } catch (error) {
      logCallback(`[Error Deleting Local] ${file.relativePath}: ${error.message}`);
    }
  }

  // --- Step B: Remote Deletions ---
  for (const file of remoteDeletions) {
    logCallback(`[Deleting Drive] ${file.relPath}...`);
    try {
      await drive.files.delete({ fileId: file.id });
      deletedRemoteCount++;
    } catch (error) {
      logCallback(`[Error Deleting Drive] ${file.relPath}: ${error.message}`);
    }
  }

  // --- Step C: Remote Folders Creation ---
  for (const [relPath, remoteItem] of Object.entries(driveMap)) {
    if (remoteItem.isFolder) {
      const dirPath = path.join(localPath, relPath);
      if (!fs.existsSync(dirPath)) {
        logCallback(`[Creating Local Directory] ${relPath}...`);
        fs.mkdirSync(dirPath, { recursive: true });
      }
    }
  }

  // --- Step D: Downloads ---
  for (const file of downloads) {
    currentProgressOp++;
    const targetLocalPath = path.join(localPath, file.relPath);
    logCallback(`[Downloading] ${file.relPath} (${(file.size / (1024 * 1024)).toFixed(2)} MB) [Reason: ${file.reason}]...`);

    try {
      await downloadFileFromDrive(
        drive,
        file.id,
        targetLocalPath,
        file.size,
        (percent, bytes) => {
          progressCallback(file.relPath, percent, bytes, currentProgressOp, totalOps);
        }
      );

      const mtimeSec = file.modifiedTime / 1000;
      fs.utimesSync(targetLocalPath, mtimeSec, mtimeSec);

      downloadedCount++;
      logCallback(`[Success] Downloaded: ${file.relPath}`);
    } catch (error) {
      logCallback(`[Error Downloading] ${file.relPath}: ${error.message}`);
    }
  }

  // --- Step E: Uploads ---
  for (const file of uploads) {
    currentProgressOp++;
    const parentDir = path.dirname(file.relPath);
    const parentId = parentDir === '.' ? driveFolderId : await ensureDrivePath(drive, driveFolderId, parentDir, driveFoldersCache);
    const fileName = path.basename(file.relPath);

    logCallback(`[Uploading] ${file.relPath} (${(file.size / (1024 * 1024)).toFixed(2)} MB) [Reason: ${file.reason}]...`);

    try {
      const fileStream = fs.createReadStream(file.absolutePath);
      const progressStream = new ProgressStream(file.size, (percent, bytes) => {
        progressCallback(file.relPath, percent, bytes, currentProgressOp, totalOps);
      });

      fileStream.pipe(progressStream);

      let response;
      if (file.type === 'new') {
        response = await drive.files.create({
          requestBody: {
            name: fileName,
            parents: [parentId]
          },
          media: {
            body: progressStream
          },
          fields: 'id, name, modifiedTime, size'
        });
      } else {
        response = await drive.files.update({
          fileId: file.fileId,
          media: {
            body: progressStream
          },
          fields: 'id, name, modifiedTime, size'
        });
      }

      const remoteMtime = new Date(response.data.modifiedTime).getTime();
      const remoteMtimeSec = remoteMtime / 1000;
      fs.utimesSync(file.absolutePath, remoteMtimeSec, remoteMtimeSec);

      uploadedCount++;
      logCallback(`[Success] Uploaded: ${file.relPath}`);
    } catch (error) {
      logCallback(`[Error Uploading] ${file.relPath}: ${error.message}`);
    }
  }

  logCallback(`Sync session completed.`);
  logCallback(`- Downloaded: ${downloadedCount}`);
  logCallback(`- Uploaded: ${uploadedCount}`);
  logCallback(`- Deleted Local: ${deletedLocalCount}`);
  logCallback(`- Deleted Drive: ${deletedRemoteCount}`);

  return { uploaded: uploadedCount, downloaded: downloadedCount, deletedLocal: deletedLocalCount, deletedRemote: deletedRemoteCount };
}

/**
 * Runs a sync for all configured folders.
 */
async function syncAllFolders(logCallback, progressCallback) {
  if (isSyncRunning) {
    logCallback('Sync already in progress. Skipping duplicate execution.');
    return;
  }

  const isAuthed = await authManager.verifyAuthentication();
  if (!isAuthed) {
    logCallback('Sync failed: App is not authenticated with Google Drive.');
    return;
  }

  isSyncRunning = true;
  try {
    const config = configManager.getConfig();
    if (config.folders.length === 0) {
      logCallback('No folders configured for syncing.');
      return;
    }

    const results = [];
    const foldersToUpdate = [];

    for (const folder of config.folders) {
      try {
        const stats = await syncFolder(folder, logCallback, progressCallback);
        results.push(stats);
        
        foldersToUpdate.push({
          ...folder,
          lastSynced: new Date().toISOString()
        });
      } catch (err) {
        logCallback(`Sync failed for folder ${folder.localPath}: ${err.message}`);
        foldersToUpdate.push(folder); // Keep original stats on fail
      }
    }

    // Save updated timestamps
    configManager.updateConfig({ folders: foldersToUpdate });
  } catch (err) {
    logCallback(`Global sync error: ${err.message}`);
  } finally {
    isSyncRunning = false;
  }
}

/**
 * Start watching local folders using Chokidar for real-time auto-sync.
 */
function startFileWatcher(logCallback, onFileChanged) {
  stopFileWatcher();

  const config = configManager.getConfig();
  if (!config.settings.autoSync) return;

  const foldersToWatch = config.folders.map(f => f.localPath).filter(fs.existsSync);
  if (foldersToWatch.length === 0) return;

  console.log(`Starting filesystem watch for folders:`, foldersToWatch);
  
  const watcher = chokidar.watch(foldersToWatch, {
    ignored: [
      /(^|[\/\\])\../, // ignore dotfiles
      '**/node_modules/**',
      '**/.git/**',
      '**/dist/**',
      '**/build/**',
      '**/.cache/**'
    ],
    persistent: true,
    ignoreInitial: true,
    usePolling: false, // Force native OS events (0% CPU at idle)
    awaitWriteFinish: {
      stabilityThreshold: 3000, // Wait 3s after last write before triggering sync
      pollInterval: 500         // Lighter 500ms query interval instead of 100ms
    }
  });

  let debounceTimer = null;
  watcher.on('all', (event, filepath) => {
    console.log(`File change detected: [${event}] ${filepath}`);
    
    // Debounce to prevent multiple quick sync events
    if (debounceTimer) clearTimeout(debounceTimer);
    debounceTimer = setTimeout(() => {
      console.log('FS Watcher triggering automatic sync...');
      onFileChanged();
    }, 5000);
  });

  watchers['global'] = watcher;
}

/**
 * Stop all active Chokidar filesystem watchers.
 */
function stopFileWatcher() {
  if (watchers['global']) {
    watchers['global'].close();
    delete watchers['global'];
    console.log('Filesystem watch stopped.');
  }
}

module.exports = {
  syncFolder,
  syncAllFolders,
  startFileWatcher,
  stopFileWatcher,
  isSyncRunning: () => isSyncRunning
};
