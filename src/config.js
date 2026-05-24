const fs = require('fs');
const path = require('path');
const os = require('os');

// Path to store application configuration: ~/.config/rakshak/config.json
const CONFIG_DIR = path.join(os.homedir(), '.config', 'rakshak');
const CONFIG_FILE = path.join(CONFIG_DIR, 'config.json');

const DEFAULT_CONFIG = {
  credentials: {
    client_id: '',
    client_secret: ''
  },
  tokens: {},
  folders: [], // Mappings of { localPath, driveFolderId, lastSynced: timestamp/null }
  settings: {
    autoSync: false,
    syncInterval: 15, // in minutes
    deletePolicy: 'archive' // 'archive' (keep on Drive) or 'clean' (delete on Drive if deleted locally)
  }
};

/**
 * Ensures that the configuration directory and file exist,
 * initializing them with defaults if necessary.
 */
function ensureConfigFile() {
  try {
    if (!fs.existsSync(CONFIG_DIR)) {
      fs.mkdirSync(CONFIG_DIR, { recursive: true });
    }
    if (!fs.existsSync(CONFIG_FILE)) {
      fs.writeFileSync(CONFIG_FILE, JSON.stringify(DEFAULT_CONFIG, null, 2), 'utf-8');
    }
  } catch (error) {
    console.error('Error ensuring config file exists:', error);
  }
}

/**
 * Loads the current configuration from disk.
 * @returns {Object} The configuration object.
 */
function getConfig() {
  ensureConfigFile();
  try {
    const rawData = fs.readFileSync(CONFIG_FILE, 'utf-8');
    const parsed = JSON.parse(rawData);
    // Deep merge with defaults to ensure missing properties don't crash the app
    return {
      credentials: { ...DEFAULT_CONFIG.credentials, ...parsed.credentials },
      tokens: parsed.tokens || {},
      folders: parsed.folders || [],
      settings: { ...DEFAULT_CONFIG.settings, ...parsed.settings }
    };
  } catch (error) {
    console.error('Error reading config file, falling back to defaults:', error);
    return DEFAULT_CONFIG;
  }
}

/**
 * Writes a configuration object back to disk.
 * @param {Object} config The new configuration object.
 */
function saveConfig(config) {
  ensureConfigFile();
  try {
    fs.writeFileSync(CONFIG_FILE, JSON.stringify(config, null, 2), 'utf-8');
  } catch (error) {
    console.error('Error writing config file:', error);
  }
}

/**
 * Merges updates into the existing configuration.
 * @param {Object} updates The configuration updates.
 * @returns {Object} The updated configuration.
 */
function updateConfig(updates) {
  const current = getConfig();
  const merged = {
    credentials: { ...current.credentials, ...updates.credentials },
    tokens: updates.tokens !== undefined ? updates.tokens : current.tokens,
    folders: updates.folders !== undefined ? updates.folders : current.folders,
    settings: { ...current.settings, ...updates.settings }
  };
  saveConfig(merged);
  return merged;
}

module.exports = {
  getConfig,
  saveConfig,
  updateConfig,
  getConfigFilePath: () => CONFIG_FILE
};
