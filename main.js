const { app, BrowserWindow, ipcMain, dialog, shell } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { google } = require('googleapis');

// Disable GPU Hardware Acceleration on Linux to prevent buggy high-CPU VSync emulation loops
app.disableHardwareAcceleration();

const configManager = require('./src/config');
const authManager = require('./src/auth');
const syncManager = require('./src/sync');

let mainWindow = null;
let autoSyncTimer = null;

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1100,
    height: 800,
    minWidth: 950,
    minHeight: 700,
    title: 'Rakshak - Google Drive Sync',
    icon: path.join(__dirname, 'renderer', 'icon.png'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false
    },
    // Modern sleek titlebar or frame if desired. 
    // Standard frame is more reliable on different Linux distros, so we keep it.
    show: false,
    backgroundColor: '#0b0d17'
  });

  mainWindow.loadFile(path.join(__dirname, 'renderer', 'index.html'));

  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
    // Verify auth status on load
    checkAndBroadcastAuth();
    // Initialize background watchers if autoSync is enabled
    initializeAutoSync();
  });

  mainWindow.on('closed', () => {
    mainWindow = null;
    syncManager.stopFileWatcher();
    stopAutoSyncTimer();
  });
}

// 1. App Lifecycle
app.whenReady().then(() => {
  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) createWindow();
  });
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

// 2. Helper Broadcast Functions
async function checkAndBroadcastAuth() {
  const isAuthed = await authManager.verifyAuthentication();
  if (mainWindow) {
    mainWindow.webContents.send('auth:status-change', isAuthed);
  }
  return isAuthed;
}

function sendSyncLog(message) {
  if (mainWindow) {
    mainWindow.webContents.send('sync:log', `[${new Date().toLocaleTimeString()}] ${message}`);
  }
}

function sendSyncProgress(file, percent, bytes, current, total) {
  if (mainWindow) {
    mainWindow.webContents.send('sync:progress', { file, percent, bytes, current, total });
  }
}

function broadcastSyncStatus(isRunning) {
  if (mainWindow) {
    mainWindow.webContents.send('sync:status-change', isRunning);
  }
}

// 3. Scheduler & Watcher Manager
function initializeAutoSync() {
  const config = configManager.getConfig();
  
  // Stop existing watchers and timers
  syncManager.stopFileWatcher();
  stopAutoSyncTimer();

  if (config.settings.autoSync) {
    sendSyncLog('Automatic sync active.');

    // Start Real-time filesystem watch (Chokidar)
    syncManager.startFileWatcher(
      (msg) => sendSyncLog(msg),
      () => triggerGlobalSync()
    );

    // Also run a backup timer (e.g. sync every N minutes) as a fallback
    const intervalMs = config.settings.syncInterval * 60 * 1000;
    autoSyncTimer = setInterval(() => {
      sendSyncLog('Scheduled sync timer triggered.');
      triggerGlobalSync();
    }, intervalMs);
  } else {
    sendSyncLog('Automatic sync disabled.');
  }
}

function stopAutoSyncTimer() {
  if (autoSyncTimer) {
    clearInterval(autoSyncTimer);
    autoSyncTimer = null;
  }
}

async function triggerGlobalSync() {
  if (syncManager.isSyncRunning()) return;

  broadcastSyncStatus(true);
  try {
    await syncManager.syncAllFolders(
      (msg) => sendSyncLog(msg),
      (file, percent, bytes, current, total) => sendSyncProgress(file, percent, bytes, current, total)
    );
  } catch (err) {
    sendSyncLog(`Sync failed: ${err.message}`);
  } finally {
    broadcastSyncStatus(false);
    // Refresh auth status check in case tokens were expired/revoked
    checkAndBroadcastAuth();
  }
}

// 4. Register IPC Handlers

// Config handlers
ipcMain.handle('config:get', () => {
  return configManager.getConfig();
});

ipcMain.handle('config:get-path', () => {
  return configManager.getConfigFilePath();
});

ipcMain.handle('config:save-credentials', (event, credentials) => {
  const updated = configManager.updateConfig({ credentials });
  initializeAutoSync(); // restart watcher with updated config
  return updated;
});

ipcMain.handle('config:update-settings', (event, settings) => {
  const updated = configManager.updateConfig({ settings });
  initializeAutoSync(); // restart watcher/timer if settings changed
  return updated;
});

// OAuth Auth handlers
ipcMain.handle('auth:start-login', async () => {
  try {
    const authUrl = authManager.startLoginFlow(
      async (tokens) => {
        sendSyncLog('Authentication succeeded. Connected to Google Drive.');
        await checkAndBroadcastAuth();
        if (mainWindow) {
          mainWindow.webContents.send('auth:login-success');
        }
      },
      (err) => {
        sendSyncLog(`Authentication failed: ${err.message}`);
      }
    );
    
    // Open Google Login inside default system browser
    await shell.openExternal(authUrl);
    return { success: true, url: authUrl };
  } catch (err) {
    console.error('Error starting login flow:', err);
    return { success: false, error: err.message };
  }
});

ipcMain.handle('auth:verify', async () => {
  return await checkAndBroadcastAuth();
});

ipcMain.handle('auth:get-account', async () => {
  try {
    const info = await authManager.getAccountInfo();
    return { success: true, info };
  } catch (err) {
    return { success: false, error: err.message };
  }
});

ipcMain.handle('auth:logout', () => {
  configManager.updateConfig({
    tokens: {},
    credentials: { client_id: '', client_secret: '' }
  });
  syncManager.stopFileWatcher();
  stopAutoSyncTimer();
  if (mainWindow) {
    mainWindow.webContents.send('auth:status-change', false);
  }
  sendSyncLog('Logged out and cleared credentials.');
  return true;
});

// Folder operations
ipcMain.handle('folder:select', async () => {
  if (!mainWindow) return null;
  
  const result = await dialog.showOpenDialog(mainWindow, {
    title: 'Select Folder to Sync',
    properties: ['openDirectory']
  });

  if (result.canceled || result.filePaths.length === 0) {
    return null;
  }
  return result.filePaths[0];
});

ipcMain.handle('folder:add', (event, localPath) => {
  const currentConfig = configManager.getConfig();
  const exists = currentConfig.folders.some(f => f.localPath === localPath);
  
  if (exists) {
    throw new Error('This folder is already mapped.');
  }

  const newFolder = {
    localPath,
    driveFolderId: null,
    lastSynced: null
  };

  const updatedFolders = [...currentConfig.folders, newFolder];
  configManager.updateConfig({ folders: updatedFolders });
  
  sendSyncLog(`Added folder mapping: ${localPath}`);
  
  // Restart auto sync watcher to include new folder
  initializeAutoSync();

  return updatedFolders;
});

ipcMain.handle('folder:remove', (event, localPath) => {
  const currentConfig = configManager.getConfig();
  const filtered = currentConfig.folders.filter(f => f.localPath !== localPath);
  
  configManager.updateConfig({ folders: filtered });
  sendSyncLog(`Removed folder mapping: ${localPath}`);
  
  // Restart auto sync watcher to exclude removed folder
  initializeAutoSync();

  return filtered;
});

// Sync execution
ipcMain.handle('sync:start', async () => {
  if (syncManager.isSyncRunning()) return false;
  // Trigger sync in background
  triggerGlobalSync();
  return true;
});

ipcMain.handle('sync:is-running', () => {
  return syncManager.isSyncRunning();
});

// Google Drive Folder Browser IPC Handlers
ipcMain.handle('drive:list-folders', async (event, parentFolderId = 'root') => {
  try {
    const oauth2Client = authManager.getAuthenticatedClient();
    const drive = google.drive({ version: 'v3', auth: oauth2Client });
    
    const response = await drive.files.list({
      q: `'${parentFolderId}' in parents and mimeType = 'application/vnd.google-apps.folder' and trashed = false`,
      fields: 'files(id, name)',
      orderBy: 'name',
      pageSize: 1000
    });
    
    return { success: true, folders: response.data.files || [] };
  } catch (err) {
    return { success: false, error: err.message };
  }
});

ipcMain.handle('drive:get-folder-metadata', async (event, folderId) => {
  try {
    const oauth2Client = authManager.getAuthenticatedClient();
    const drive = google.drive({ version: 'v3', auth: oauth2Client });
    
    const response = await drive.files.get({
      fileId: folderId,
      fields: 'id, name, parents'
    });
    
    return { success: true, folder: response.data };
  } catch (err) {
    return { success: false, error: err.message };
  }
});

ipcMain.handle('folder:map-drive', async (event, driveFolderId, driveFolderName) => {
  const googleDriveRoot = path.join(os.homedir(), 'Google Drive');
  
  // 1. Ensure ~/Google Drive exists
  if (!fs.existsSync(googleDriveRoot)) {
    fs.mkdirSync(googleDriveRoot, { recursive: true });
  }

  // 2. Resolve a unique local name under ~/Google Drive/
  let candidateName = driveFolderName;
  let localPath = path.join(googleDriveRoot, candidateName);
  let counter = 1;
  
  while (fs.existsSync(localPath)) {
    const currentConfig = configManager.getConfig();
    const existingMapping = currentConfig.folders.find(f => f.localPath === localPath);
    if (existingMapping) {
      if (existingMapping.driveFolderId === driveFolderId) {
        return currentConfig.folders;
      }
    }
    candidateName = `${driveFolderName} (${counter})`;
    localPath = path.join(googleDriveRoot, candidateName);
    counter++;
  }

  // Ensure local subdirectory exists
  if (!fs.existsSync(localPath)) {
    fs.mkdirSync(localPath, { recursive: true });
  }

  const currentConfig = configManager.getConfig();
  const exists = currentConfig.folders.some(f => f.driveFolderId === driveFolderId);
  if (exists) {
    throw new Error('This Google Drive folder is already mapped.');
  }

  const newFolder = {
    localPath,
    driveFolderId,
    lastSynced: null
  };

  const updatedFolders = [...currentConfig.folders, newFolder];
  configManager.updateConfig({ folders: updatedFolders });
  
  sendSyncLog(`Mapped Google Drive folder "${driveFolderName}" to local: ${localPath}`);
  
  // Restart auto sync watcher to include new folder
  initializeAutoSync();

  return updatedFolders;
});
