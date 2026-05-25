// ==========================================================================
// RAKSHAK Frontend Controller Logic
// ==========================================================================

document.addEventListener('DOMContentLoaded', async () => {
  
  // State Object
  const state = {
    isAuthed: false,
    isRunning: false,
    config: null,
    account: null
  };

  // Google Drive Folder Picker Modal State
  const modalState = {
    currentFolderId: 'root',
    history: [{ id: 'root', name: 'My Drive' }],
    selectedFolder: null // { id, name }
  };

  // SVG Circumference for storage progress ring: 2 * PI * r = 2 * PI * 40 = 251.327
  const PROGRESS_RING_CIRCUMFERENCE = 251.327;

  // DOM Elements - Sidebar & Pill
  const navItems = document.querySelectorAll('.nav-item');
  const tabContents = document.querySelectorAll('.tab-content');
  const authStatusPill = document.getElementById('auth-status-pill');

  // DOM Elements - Dashboard
  const statFoldersCount = document.getElementById('stat-folders-count');
  const statSyncStatus = document.getElementById('stat-sync-status');
  const statDriveConnection = document.getElementById('stat-drive-connection');
  const btnSyncAll = document.getElementById('btn-sync-all');
  
  const quotaPercentText = document.getElementById('quota-percent');
  const storageProgressRing = document.getElementById('storage-progress-ring');
  const storageTextSummary = document.getElementById('storage-text-summary');
  const storageUserName = document.getElementById('storage-user-name');
  const storageUserEmail = document.getElementById('storage-user-email');

  const activeProgressPanel = document.getElementById('active-progress-panel');
  const progressIdleMsg = document.getElementById('progress-idle-msg');
  const progressActiveContent = document.getElementById('progress-active-content');
  const currentSyncFilename = document.getElementById('current-sync-filename');
  const currentSyncFraction = document.getElementById('current-sync-fraction');
  const currentSyncProgressbar = document.getElementById('current-sync-progressbar');
  const currentSyncPercent = document.getElementById('current-sync-percent');
  const currentSyncBytes = document.getElementById('current-sync-bytes');

  // DOM Elements - Folder mappings
  const foldersListContainer = document.getElementById('folders-list-container');
  const btnAddFolder = document.getElementById('btn-add-folder');

  // Google Drive Folder Picker Modal Elements
  const folderPickerModal = document.getElementById('folder-picker-modal');
  const btnClosePicker = document.getElementById('btn-close-picker');
  const btnCancelPicker = document.getElementById('btn-cancel-picker');
  const btnConfirmPicker = document.getElementById('btn-confirm-picker');
  const modalBreadcrumbs = document.getElementById('modal-breadcrumbs');
  const modalFolderList = document.getElementById('modal-folder-list');

  // DOM Elements - Console Logs
  const consoleOutput = document.getElementById('console-output');
  const btnClearLogs = document.getElementById('btn-clear-logs');

  // DOM Elements - Settings
  const linkGcpConsole = document.getElementById('link-gcp-console');
  const settingsUnlinkedSection = document.getElementById('settings-unlinked-section');
  const settingsLinkedSection = document.getElementById('settings-linked-section');
  const inputClientId = document.getElementById('input-client-id');
  const inputClientSecret = document.getElementById('input-client-secret');
  const btnSaveAuth = document.getElementById('btn-save-auth');
  const btnLogout = document.getElementById('btn-logout');
  
  const accountNameVal = document.getElementById('account-name-val');
  const accountEmailVal = document.getElementById('account-email-val');
  const configPathVal = document.getElementById('config-path-val');

  // Settings Preferences Form
  const preferencesForm = document.getElementById('preferences-form');
  const prefAutoSync = document.getElementById('pref-auto-sync');
  const prefSyncInterval = document.getElementById('pref-sync-interval');
  const prefDeletePolicy = document.getElementById('pref-delete-policy');

  // ==========================================================================
  // 1. Navigation / Tab Controller
  // ==========================================================================
  navItems.forEach(item => {
    item.addEventListener('click', (e) => {
      e.preventDefault();
      const tabName = item.getAttribute('data-tab');

      // Update Nav active state
      navItems.forEach(n => n.classList.remove('active'));
      item.classList.add('active');

      // Toggle tab views
      tabContents.forEach(content => {
        content.classList.remove('active');
        if (content.id === `${tabName}-view`) {
          content.classList.add('active');
        }
      });
    });
  });

  // GCP Console Link click
  linkGcpConsole.addEventListener('click', (e) => {
    e.preventDefault();
    // Use shell helper to open external browser
    // This is handled by letting the browser process click. We can let Electron open the URL safely.
    // Standard links inside electron can be blocked, so we open via window.open which electron intercepts or we just let it execute.
    // In our main.js we can capture shell.openExternal.
  });

  // ==========================================================================
  // 2. Render Functions
  // ==========================================================================

  // --- Google Drive Folder Picker Modal Controller ---
  function openFolderPicker() {
    if (!state.isAuthed) {
      alert('Please connect your Google Drive account in Settings first.');
      return;
    }
    modalState.currentFolderId = 'root';
    modalState.history = [{ id: 'root', name: 'My Drive' }];
    modalState.selectedFolder = null;
    
    btnConfirmPicker.disabled = true;
    btnConfirmPicker.innerText = 'Select Folder';
    
    folderPickerModal.classList.add('show');
    loadModalFolders();
  }

  function closeFolderPicker() {
    folderPickerModal.classList.remove('show');
  }

  async function loadModalFolders() {
    modalFolderList.innerHTML = `
      <div class="modal-loading-state">
        <svg viewBox="0 0 24 24" width="24" height="24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="animation: spin 1.2s linear infinite;">
          <line x1="12" y1="2" x2="12" y2="6"/><line x1="12" y1="18" x2="12" y2="22"/><line x1="4.93" y1="4.93" x2="7.76" y2="7.76"/><line x1="16.24" y1="16.24" x2="19.07" y2="19.07"/><line x1="2" y1="12" x2="6" y2="12"/><line x1="18" y1="12" x2="22" y2="12"/><line x1="4.93" y1="19.07" x2="7.76" y2="16.24"/><line x1="16.24" y1="7.76" x2="19.07" y2="4.93"/>
        </svg>
        <p>Loading folders...</p>
      </div>
    `;
    
    renderBreadcrumbs();
    
    const result = await window.api.listDriveFolders(modalState.currentFolderId);
    if (!result.success) {
      modalFolderList.innerHTML = `
        <div class="modal-empty-state">
          <p style="color: var(--destructive-bg-color); font-weight: 600;">Error: ${result.error}</p>
        </div>
      `;
      return;
    }
    
    const folders = result.folders;
    if (folders.length === 0) {
      modalFolderList.innerHTML = `
        <div class="modal-empty-state">
          <svg viewBox="0 0 24 24" width="36" height="36" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color: var(--text-dim); opacity: 0.6;">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
          </svg>
          <p>No subfolders found in this directory.</p>
        </div>
      `;
      return;
    }
    
    modalFolderList.innerHTML = '';
    folders.forEach(folder => {
      const row = document.createElement('div');
      row.className = 'modal-folder-row';
      row.dataset.id = folder.id;
      row.dataset.name = folder.name;
      
      row.innerHTML = `
        <div class="folder-icon">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round">
            <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
          </svg>
        </div>
        <div class="folder-name">${folder.name}</div>
      `;
      
      row.addEventListener('click', (e) => {
        document.querySelectorAll('.modal-folder-row').forEach(r => r.classList.remove('selected'));
        row.classList.add('selected');
        
        modalState.selectedFolder = { id: folder.id, name: folder.name };
        btnConfirmPicker.disabled = false;
        btnConfirmPicker.innerText = `Select "${folder.name}"`;
      });
      
      row.addEventListener('dblclick', () => {
        modalState.history.push({ id: folder.id, name: folder.name });
        modalState.currentFolderId = folder.id;
        modalState.selectedFolder = null;
        btnConfirmPicker.disabled = true;
        btnConfirmPicker.innerText = 'Select Folder';
        loadModalFolders();
      });
      
      modalFolderList.appendChild(row);
    });
  }

  function renderBreadcrumbs() {
    modalBreadcrumbs.innerHTML = '';
    modalState.history.forEach((crumb, index) => {
      const item = document.createElement('span');
      item.innerText = crumb.name;
      item.dataset.id = crumb.id;
      item.dataset.index = index;
      
      item.className = 'breadcrumb-item';
      if (index === modalState.history.length - 1) {
        item.classList.add('active');
      }
      
      item.addEventListener('click', () => {
        const targetIndex = parseInt(item.dataset.index, 10);
        modalState.history = modalState.history.slice(0, targetIndex + 1);
        modalState.currentFolderId = crumb.id;
        modalState.selectedFolder = null;
        btnConfirmPicker.disabled = true;
        btnConfirmPicker.innerText = 'Select Folder';
        loadModalFolders();
      });
      
      modalBreadcrumbs.appendChild(item);
      
      if (index < modalState.history.length - 1) {
        const separator = document.createElement('span');
        separator.className = 'breadcrumb-separator';
        separator.innerText = ' / ';
        modalBreadcrumbs.appendChild(separator);
      }
    });
  }

  // Render Storage Circular Progress Ring
  function setStorageQuotaRing(percent) {
    const offset = PROGRESS_RING_CIRCUMFERENCE - (percent / 100) * PROGRESS_RING_CIRCUMFERENCE;
    storageProgressRing.style.strokeDashoffset = offset;
    quotaPercentText.innerText = `${percent}%`;
  }

  // Format File Size
  function formatBytes(bytes, decimals = 2) {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const dm = decimals < 0 ? 0 : decimals;
    const sizes = ['Bytes', 'KB', 'MB', 'GB', 'TB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(dm)) + ' ' + sizes[i];
  }

  // Load and Render App Configuration
  async function loadConfig() {
    state.config = await window.api.getConfig();
    const configPath = await window.api.getConfigFilePath();
    
    // Fill credentials form if exists
    inputClientId.value = state.config.credentials.client_id || '';
    inputClientSecret.value = state.config.credentials.client_secret || '';

    // Fill preferences form
    prefAutoSync.checked = state.config.settings.autoSync || false;
    prefSyncInterval.value = state.config.settings.syncInterval || 15;
    prefDeletePolicy.value = state.config.settings.deletePolicy || 'archive';

    configPathVal.innerText = configPath;

    renderFoldersList();
    updateDashboardStats();
  }

  // Render list of folders inside Folder Manager tab
  function renderFoldersList() {
    if (!state.config || !state.config.folders || state.config.folders.length === 0) {
      foldersListContainer.innerHTML = `
        <div class="empty-state-folders">
          <div class="icon">📁</div>
          <h3>No Folders Configured</h3>
          <p>Click "Map Folder" above to configure your first synchronization folder.</p>
        </div>
      `;
      return;
    }

    foldersListContainer.innerHTML = '';
    state.config.folders.forEach(folder => {
      const card = document.createElement('div');
      card.className = 'folder-card';
      
      const lastSyncText = folder.lastSynced 
        ? `Last Synced: ${new Date(folder.lastSynced).toLocaleString()}`
        : 'Pending Sync';

      const driveIdText = folder.driveFolderId 
        ? `Drive ID: ${folder.driveFolderId}`
        : 'Not mapped yet (will create on sync)';

      card.innerHTML = `
        <div class="folder-details">
          <div class="folder-avatar">
            <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>
            </svg>
          </div>
          <div class="folder-meta">
            <span class="path" title="${folder.localPath}">${folder.localPath}</span>
            <span class="drive-id" title="${driveIdText}">${driveIdText}</span>
            <span class="sync-time">${lastSyncText}</span>
          </div>
        </div>
        <div class="folder-actions">
          <button class="btn btn-secondary btn-sync-folder" data-path="${folder.localPath}">Sync Now</button>
          <button class="btn btn-danger btn-remove-folder" data-path="${folder.localPath}">Remove</button>
        </div>
      `;
      foldersListContainer.appendChild(card);
    });

    // Attach button events to individual folders
    document.querySelectorAll('.btn-sync-folder').forEach(btn => {
      btn.addEventListener('click', async () => {
        if (state.isRunning) return;
        
        // Disable button immediately and show loading spinner
        btn.disabled = true;
        btn.innerHTML = `
          <svg viewBox="0 0 24 24" width="12" height="12" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" style="animation: spin 1.2s linear infinite; margin-right: 4px; display: inline-block;">
            <line x1="12" y1="2" x2="12" y2="6"/><line x1="12" y1="18" x2="12" y2="22"/><line x1="4.93" y1="4.93" x2="7.76" y2="7.76"/><line x1="16.24" y1="16.24" x2="19.07" y2="19.07"/><line x1="2" y1="12" x2="6" y2="12"/><line x1="18" y1="12" x2="22" y2="12"/><line x1="4.93" y1="19.07" x2="7.76" y2="16.24"/><line x1="16.24" y1="7.76" x2="19.07" y2="4.93"/>
          </svg> Syncing...
        `;
        
        appendLog(`Manual sync triggered for folder: ${btn.getAttribute('data-path')}`);
        await window.api.startSync();
      });
    });

    document.querySelectorAll('.btn-remove-folder').forEach(btn => {
      btn.addEventListener('click', async () => {
        const path = btn.getAttribute('data-path');
        if (confirm(`Are you sure you want to stop syncing folder: ${path}?`)) {
          const updatedFolders = await window.api.removeFolder(path);
          state.config.folders = updatedFolders;
          renderFoldersList();
          updateDashboardStats();
          appendLog(`Removed folder mapping: ${path}`);
        }
      });
    });
  }

  // Update high-level numeric metrics
  function updateDashboardStats() {
    if (!state.config) return;
    statFoldersCount.innerText = state.config.folders.length;
  }

  // Render details of Google Cloud Account
  async function loadAccountDetails() {
    if (!state.isAuthed) {
      // Clear values if logged out
      storageUserName.innerText = 'Not Linked';
      storageUserEmail.innerText = 'No Account Connected';
      storageTextSummary.innerText = '0 GB of 0 GB';
      setStorageQuotaRing(0);
      return;
    }

    statDriveConnection.innerText = 'Fetching Account Info...';

    const result = await window.api.getAccountInfo();
    if (result.success) {
      const { user, storageQuota } = result.info;
      state.account = result.info;

      // Update Dashboard Details
      storageUserName.innerText = user.displayName || 'Google User';
      storageUserEmail.innerText = user.emailAddress || 'Connected';
      
      const used = parseInt(storageQuota.usage, 10);
      const total = parseInt(storageQuota.limit, 10);
      const percent = Math.round((used / total) * 100);

      storageTextSummary.innerText = `${formatBytes(used)} of ${formatBytes(total)}`;
      setStorageQuotaRing(percent);

      // Update Settings Profile details
      accountNameVal.innerText = user.displayName || 'Google User';
      accountEmailVal.innerText = user.emailAddress || 'Connected';
      
      statDriveConnection.innerText = 'Connected';
      statDriveConnection.className = 'stat-value text-green';
    } else {
      statDriveConnection.innerText = 'Connection Error';
      statDriveConnection.className = 'stat-value text-danger';
      appendLog(`Error fetching Google account info: ${result.error}`);
    }
  }

  // Append a message to the Console Logs viewer
  function appendLog(message) {
    const isScrollAtBottom = consoleOutput.scrollHeight - consoleOutput.clientHeight <= consoleOutput.scrollTop + 50;
    
    // Add message
    if (consoleOutput.innerText === 'Ready to protect. Waiting for sync events...') {
      consoleOutput.innerText = message + '\n';
    } else {
      consoleOutput.innerText += message + '\n';
    }

    // Auto scroll down if user was already at the bottom
    if (isScrollAtBottom) {
      consoleOutput.scrollTop = consoleOutput.scrollHeight;
    }
  }

  // ==========================================================================
  // 3. Button Click Listeners
  // ==========================================================================

  // Select and Map Folder button clicked - opens Google Drive Picker Modal!
  btnAddFolder.addEventListener('click', () => {
    openFolderPicker();
  });

  // Google Drive Folder Picker Event Listeners
  btnClosePicker.addEventListener('click', closeFolderPicker);
  btnCancelPicker.addEventListener('click', closeFolderPicker);

  btnConfirmPicker.addEventListener('click', async () => {
    if (!modalState.selectedFolder) return;

    const { id, name } = modalState.selectedFolder;
    btnConfirmPicker.disabled = true;
    btnConfirmPicker.innerText = 'Mapping...';

    try {
      const updatedFolders = await window.api.mapDriveFolder(id, name);
      state.config.folders = updatedFolders;
      renderFoldersList();
      updateDashboardStats();
      appendLog(`Mapped Google Drive folder "${name}" (ID: ${id}) to local machine.`);
      closeFolderPicker();
    } catch (err) {
      alert(`Could not map folder: ${err.message}`);
      btnConfirmPicker.disabled = false;
      btnConfirmPicker.innerText = `Select "${name}"`;
    }
  });

  // Global Sync button clicked
  btnSyncAll.addEventListener('click', async () => {
    if (state.isRunning) return;
    appendLog('Global manual sync triggered.');
    const started = await window.api.startSync();
    if (!started) {
      appendLog('Sync already in progress or not configured.');
    }
  });

  // Save Credentials button (Link google account)
  btnSaveAuth.addEventListener('click', async () => {
    const client_id = inputClientId.value.trim();
    const client_secret = inputClientSecret.value.trim();

    if (!client_id || !client_secret) {
      alert('Please fill in both Client ID and Client Secret.');
      return;
    }

    btnSaveAuth.innerText = 'Saving...';
    btnSaveAuth.disabled = true;

    try {
      // Save credentials first
      await window.api.saveCredentials({ client_id, client_secret });
      
      appendLog('Saved Client Credentials. Starting browser login flow...');
      
      // Fire login
      const loginResult = await window.api.startLogin();
      if (loginResult.success) {
        appendLog(`Please sign in via your browser. Open the redirect callback to link account.`);
      } else {
        alert(`Could not start login: ${loginResult.error}`);
        btnSaveAuth.innerText = 'Link Google Account';
        btnSaveAuth.disabled = false;
      }
    } catch (err) {
      alert(`Error saving credentials: ${err.message}`);
      btnSaveAuth.innerText = 'Link Google Account';
      btnSaveAuth.disabled = false;
    }
  });

  // Logout button clicked
  btnLogout.addEventListener('click', async () => {
    if (confirm('Are you sure you want to log out and unlink your Google Account? This will clear credentials.')) {
      btnLogout.innerText = 'Clearing...';
      await window.api.logout();
      await loadConfig(); // reload configuration
      appendLog('Successfully logged out.');
      btnLogout.innerText = 'Unlink Account & Reset';
    }
  });

  // Preferences form save
  preferencesForm.addEventListener('submit', async (e) => {
    e.preventDefault();
    const autoSync = prefAutoSync.checked;
    const syncInterval = parseInt(prefSyncInterval.value, 10);
    const deletePolicy = prefDeletePolicy.value;

    const btnSavePrefs = document.getElementById('btn-save-prefs');
    btnSavePrefs.innerText = 'Saving...';
    btnSavePrefs.disabled = true;

    try {
      const updated = await window.api.updateSettings({ autoSync, syncInterval, deletePolicy });
      state.config = updated;
      appendLog(`Saved settings: AutoSync=${autoSync}, Interval=${syncInterval}m, Policy=${deletePolicy}`);
      
      setTimeout(() => {
        btnSavePrefs.innerText = 'Save Preferences';
        btnSavePrefs.disabled = false;
      }, 1000);
    } catch (err) {
      alert(`Error saving settings: ${err.message}`);
      btnSavePrefs.innerText = 'Save Preferences';
      btnSavePrefs.disabled = false;
    }
  });

  // Clear Logs button
  btnClearLogs.addEventListener('click', () => {
    consoleOutput.innerText = 'Ready to protect. Waiting for sync events...';
  });

  // ==========================================================================
  // 4. Real-time Event Listeners from Main/Node.js Process
  // ==========================================================================
  
  // Real-time console log messages
  window.api.onSyncLog((message) => {
    appendLog(message);
  });

  // Real-time active progress updates
  window.api.onSyncProgress((progress) => {
    const { file, percent, bytes, current, total } = progress;
    
    // Unhide active progress panel and fill details
    progressIdleMsg.classList.add('hidden');
    progressActiveContent.classList.remove('hidden');

    currentSyncFilename.innerText = file;
    currentSyncFilename.title = file;
    currentSyncFraction.innerText = `File ${current} of ${total}`;
    
    currentSyncPercent.innerText = `${percent}%`;
    currentSyncBytes.innerText = `${formatBytes(bytes)} uploaded`;
    currentSyncProgressbar.style.width = `${percent}%`;
  });

  // Global sync status change (Idle <-> Syncing)
  window.api.onSyncStatus((isRunning) => {
    state.isRunning = isRunning;
    
    if (isRunning) {
      state.isRunning = true;
      statSyncStatus.innerText = 'Syncing...';
      statSyncStatus.className = 'stat-value text-cyan';
      btnSyncAll.disabled = true;
      btnSyncAll.innerHTML = '<span class="btn-icon">⚡</span> Syncing...';
      
      // Setup progress displays
      progressIdleMsg.classList.add('hidden');
      progressActiveContent.classList.remove('hidden');

      // Disable all individual row controls globally during sync
      document.querySelectorAll('.btn-sync-folder, .btn-remove-folder').forEach(btn => {
        btn.disabled = true;
      });
    } else {
      state.isRunning = false;
      statSyncStatus.innerText = 'Idle';
      statSyncStatus.className = 'stat-value';
      btnSyncAll.disabled = false;
      btnSyncAll.innerHTML = '<span class="btn-icon">↻</span> Sync All Folders';
      
      // Reset progress display to idle message
      setTimeout(() => {
        if (!state.isRunning) {
          progressIdleMsg.classList.remove('hidden');
          progressActiveContent.classList.add('hidden');
        }
      }, 3000);

      // Refresh credentials display and drive metrics on complete
      loadAccountDetails();
      loadConfig();
    }
  });

  // Auth connection state change (Connected <-> Disconnected)
  function handleAuthStatusChange(isAuthed) {
    state.isAuthed = isAuthed;
    
    // Update Sidebar Auth Status Pill
    if (isAuthed) {
      authStatusPill.className = 'auth-pill connected';
      authStatusPill.querySelector('.text').innerText = 'Connected';
      
      statDriveConnection.innerText = 'Connected';
      statDriveConnection.className = 'stat-value text-green';

      // Update settings view panels
      settingsUnlinkedSection.classList.add('hidden');
      settingsLinkedSection.classList.remove('hidden');
      
      // Fetch user profile metrics
      loadAccountDetails();
    } else {
      authStatusPill.className = 'auth-pill disconnected';
      authStatusPill.querySelector('.text').innerText = 'Disconnected';
      
      statDriveConnection.innerText = 'Not Authenticated';
      statDriveConnection.className = 'stat-value text-danger';

      // Update settings view panels
      settingsUnlinkedSection.classList.remove('hidden');
      settingsLinkedSection.classList.add('hidden');
      
      // Clear local states
      state.account = null;
      loadAccountDetails();
    }
  }

  window.api.onAuthStatus(handleAuthStatusChange);

  // Triggered when OAuth completes successfully on local port
  window.api.onLoginSuccess(() => {
    btnSaveAuth.innerText = 'Link Google Account';
    btnSaveAuth.disabled = false;
    appendLog('Google account successfully linked!');
  });

  // ==========================================================================
  // 5. Initial Startup Trigger
  // ==========================================================================
  await loadConfig();
  const initialAuth = await window.api.verifyAuth();
  handleAuthStatusChange(initialAuth);
});
