const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('api', {
  // Config & Credentials
  getConfig: () => ipcRenderer.invoke('config:get'),
  saveCredentials: (credentials) => ipcRenderer.invoke('config:save-credentials', credentials),
  updateSettings: (settings) => ipcRenderer.invoke('config:update-settings', settings),
  getConfigFilePath: () => ipcRenderer.invoke('config:get-path'),

  // OAuth Authentication
  startLogin: () => ipcRenderer.invoke('auth:start-login'),
  verifyAuth: () => ipcRenderer.invoke('auth:verify'),
  getAccountInfo: () => ipcRenderer.invoke('auth:get-account'),
  logout: () => ipcRenderer.invoke('auth:logout'),

  // Folder Operations
  selectFolder: () => ipcRenderer.invoke('folder:select'),
  addFolder: (localPath) => ipcRenderer.invoke('folder:add', localPath),
  removeFolder: (localPath) => ipcRenderer.invoke('folder:remove', localPath),
  listDriveFolders: (parentId) => ipcRenderer.invoke('drive:list-folders', parentId),
  getFolderMetadata: (folderId) => ipcRenderer.invoke('drive:get-folder-metadata', folderId),
  mapDriveFolder: (driveFolderId, driveFolderName) => ipcRenderer.invoke('folder:map-drive', driveFolderId, driveFolderName),

  // Sync Operations
  startSync: () => ipcRenderer.invoke('sync:start'),
  isSyncRunning: () => ipcRenderer.invoke('sync:is-running'),

  // Real-time Event Listeners (Backend -> Frontend)
  onSyncLog: (callback) => ipcRenderer.on('sync:log', (event, message) => callback(message)),
  onSyncProgress: (callback) => ipcRenderer.on('sync:progress', (event, progress) => callback(progress)),
  onSyncStatus: (callback) => ipcRenderer.on('sync:status-change', (event, isRunning) => callback(isRunning)),
  onAuthStatus: (callback) => ipcRenderer.on('auth:status-change', (event, isAuthed) => callback(isAuthed)),
  onLoginSuccess: (callback) => ipcRenderer.on('auth:login-success', () => callback())
});
