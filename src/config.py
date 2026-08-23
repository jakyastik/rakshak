import os
import json

CONFIG_DIR = os.path.expanduser("~/.config/rakshak")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")

DEFAULT_CLIENT_ID = os.environ.get("RAKSHAK_CLIENT_ID", "")
DEFAULT_CLIENT_SECRET = os.environ.get("RAKSHAK_CLIENT_SECRET", "")

DEFAULT_CONFIG = {
    "settings": {
        "autoSync": False,
        "syncInterval": 30,
        "deletePolicy": "clean",
        "client_id": DEFAULT_CLIENT_ID,
        "client_secret": DEFAULT_CLIENT_SECRET
    },
    "folders": []
}

def get_config_path():
    return CONFIG_PATH

def get_config():
    """Reads configuration from disk, creating default config if it does not exist."""
    if not os.path.exists(CONFIG_DIR):
        os.makedirs(CONFIG_DIR, exist_ok=True)
    
    if not os.path.exists(CONFIG_PATH):
        save_config(DEFAULT_CONFIG)
        return DEFAULT_CONFIG

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            config = json.load(f)
            
            # Deep merge defaults to ensure integrity
            if "settings" not in config:
                config["settings"] = {}
            for k, v in DEFAULT_CONFIG["settings"].items():
                if k not in config["settings"]:
                    config["settings"][k] = v
            if "folders" not in config:
                config["folders"] = []
                
            return config
    except Exception as e:
        print(f"Error reading config: {e}")
        return DEFAULT_CONFIG

def save_config(config):
    """Saves configuration back to disk."""
    if not os.path.exists(CONFIG_DIR):
        os.makedirs(CONFIG_DIR, exist_ok=True)
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
    except Exception as e:
        print(f"Error saving config: {e}")

def update_config(updates):
    """Deep merges updates into config and saves to disk."""
    config = get_config()
    
    if "settings" in updates:
        for k, v in updates["settings"].items():
            config["settings"][k] = v
            
    if "folders" in updates:
        config["folders"] = updates["folders"]
        
    save_config(config)
    return config
