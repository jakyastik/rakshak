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
 * Performs synchronization for a single folder mapping.
 * 
 * @param {Object} folderMapping Folder structure { localPath, driveFolderId }
 * @param {Function} logCallback Receives string log messages
 * @param {Function} progressCallback Receives (file, percent, bytesTransferred, activeSyncs)
 */
async function syncFolder(folderMapping, logCallback, progressCallback) {
  const oauth2Client = authManager.getAuthenticatedClient();
  const drive = google.drive({ version: 'v3', auth: oauth2Client });
  const { localPath, driveFolderId } = folderMapping;

  logCallback(`Starting sync for: ${localPath}`);

  // 1. Ensure local path exists
  if (!fs.existsSync(localPath)) {
    throw new Error(`Local folder does not exist: ${localPath}`);
  }

  const folderName = path.basename(localPath);

  // 2. Resolve Drive Folder ID
  let targetFolderId = driveFolderId;
  if (!targetFolderId) {
    logCallback(`No mapped Google Drive folder found. Creating a new one...`);
    targetFolderId = await createRootDriveFolder(drive, folderName);
    
    // Save folder mapping ID in config
    const currentConfig = configManager.getConfig();
    const mapped = currentConfig.folders.map(f => {
      if (f.localPath === localPath) {
        return { ...f, driveFolderId: targetFolderId };
      }
      return f;
    });
    configManager.updateConfig({ folders: mapped });
    folderMapping.driveFolderId = targetFolderId;
    logCallback(`Mapped folder to Google Drive ID: ${targetFolderId}`);
  }

  // 3. Scan Local and Remote Files
  logCallback(`Scanning local filesystem...`);
  const localMap = scanLocalFolder(localPath);

  logCallback(`Scanning Google Drive folder...`);
  const driveMap = await scanDriveFolder(drive, targetFolderId);

  // Initialize Drive folder cache with existing remote folders
  const driveFoldersCache = {};
  for (const [relPath, item] of Object.entries(driveMap)) {
    if (item.isFolder) {
      driveFoldersCache[relPath] = item.id;
    }
  }

  // 4. Compare and Determine Actions
  const uploads = [];
  const deletions = [];

  const config = configManager.getConfig();
  const deletePolicy = config.settings.deletePolicy;

  // Find additions and modifications
  for (const [relPath, localItem] of Object.entries(localMap)) {
    if (localItem.isFolder) continue; // Folders are created on demand during file upload

    const remoteItem = driveMap[relPath];

    if (!remoteItem) {
      uploads.push({ relPath, ...localItem, type: 'new' });
    } else {
      // Compare size and modification times.
      // 1-second margin (1000ms) handles slight latency/float roundings in Drive timestamps.
      const isModified = localItem.size !== remoteItem.size || localItem.modifiedTime > (remoteItem.modifiedTime + 1000);
      if (isModified) {
        uploads.push({ relPath, ...localItem, type: 'update', fileId: remoteItem.id });
      }
    }
  }

  // Find deletions
  if (deletePolicy === 'clean') {
    for (const [relPath, remoteItem] of Object.entries(driveMap)) {
      if (!localMap[relPath]) {
        deletions.push({ relPath, ...remoteItem });
      }
    }
  }

  const totalOps = uploads.length + deletions.length;
  logCallback(`Comparison complete. ${uploads.length} files to upload/update, ${deletions.length} files to delete.`);

  if (totalOps === 0) {
    logCallback(`Sync finished. All files are up to date!`);
    return { uploaded: 0, deleted: 0 };
  }

  let uploadedCount = 0;
  let deletedCount = 0;

  // 5. Execute Deletions
  // Delete in reverse order of path length so nested files are deleted before parent folders
  const sortedDeletions = deletions.sort((a, b) => b.relPath.length - a.relPath.length);
  for (const item of sortedDeletions) {
    logCallback(`[Deleting] ${item.relPath} from Drive...`);
    try {
      await drive.files.delete({ fileId: item.id });
      deletedCount++;
    } catch (error) {
      logCallback(`[Error Deleting] ${item.relPath}: ${error.message}`);
    }
  }

  // 6. Execute Uploads
  for (const file of uploads) {
    const parentDir = path.dirname(file.relPath);
    const parentId = parentDir === '.' ? targetFolderId : await ensureDrivePath(drive, targetFolderId, parentDir, driveFoldersCache);
    const fileName = path.basename(file.relPath);

    logCallback(`[Syncing] ${file.relPath} (${(file.size / (1024 * 1024)).toFixed(2)} MB)...`);

    try {
      const fileStream = fs.createReadStream(file.absolutePath);
      const progressStream = new ProgressStream(file.size, (percent, bytes) => {
        progressCallback(file.relPath, percent, bytes, uploadedCount + 1, uploads.length);
      });

      fileStream.pipe(progressStream);

      if (file.type === 'new') {
        await drive.files.create({
          requestBody: {
            name: fileName,
            parents: [parentId]
          },
          media: {
            body: progressStream
          }
        });
      } else {
        // Update files on Drive
        await drive.files.update({
          fileId: file.fileId,
          media: {
            body: progressStream
          }
        });
      }

      uploadedCount++;
      logCallback(`[Success] Synced: ${file.relPath}`);
    } catch (error) {
      logCallback(`[Error Syncing] ${file.relPath}: ${error.message}`);
    }
  }

  logCallback(`Sync session completed. Mapped: ${localPath}. Synced: ${uploadedCount}, Deleted: ${deletedCount}.`);
  return { uploaded: uploadedCount, deleted: deletedCount };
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
