import os
import json
import webbrowser
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import threading

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

from src import config

TOKEN_PATH = os.path.expanduser("~/.config/rakshak/token.json")
SCOPES = ["https://www.googleapis.com/auth/drive"]
REDIRECT_PORT = 32993
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/"

_flow = None
_server = None

class CallbackHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        global _flow, _server
        
        parsed_url = urlparse(self.path)
        query_params = parse_qs(parsed_url.query)
        
        if "code" in query_params:
            code = query_params["code"][0]
            try:
                # Exchange authorization code for tokens
                _flow.fetch_token(code=code)
                creds = _flow.credentials
                
                # Save credentials to token.json
                save_credentials(creds)
                
                # Respond with a visually pleasing success page
                self.send_response(200)
                self.send_header("Content-type", "text/html; charset=utf-8")
                self.end_headers()
                
                html = """
                <!DOCTYPE html>
                <html>
                <head>
                    <title>Rakshak Authentication Success</title>
                    <style>
                        body {
                            background-color: #1e1e1e;
                            color: #ffffff;
                            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
                            display: flex;
                            align-items: center;
                            justify-content: center;
                            height: 100vh;
                            margin: 0;
                        }
                        .container {
                            text-align: center;
                            background-color: #2d2d2d;
                            padding: 40px;
                            border-radius: 12px;
                            box-shadow: 0 8px 30px rgba(0, 0, 0, 0.5);
                            border: 1px solid #3d3d3d;
                            max-width: 400px;
                        }
                        h1 {
                            color: #3584e4;
                            margin-top: 0;
                            font-size: 24px;
                        }
                        p {
                            color: #b0b0b0;
                            line-height: 1.5;
                        }
                        .badge {
                            display: inline-block;
                            padding: 6px 12px;
                            background-color: rgba(53, 132, 228, 0.15);
                            color: #3584e4;
                            border-radius: 20px;
                            font-weight: bold;
                            margin-top: 15px;
                        }
                    </style>
                </head>
                <body>
                    <div class="container">
                        <h1>Authentication Success!</h1>
                        <p>Rakshak has successfully linked with your Google Drive account.</p>
                        <p>You can safely close this browser window and return to the application.</p>
                        <div class="badge">Connected</div>
                    </div>
                </body>
                </html>
                """
                self.wfile.write(html.encode("utf-8"))
                
                # Signal server to shut down
                threading.Thread(target=lambda: _server.shutdown()).start()
                
                if hasattr(self.server, "on_success"):
                    self.server.on_success()
                    
            except Exception as e:
                self.send_error(500, f"Error obtaining tokens: {e}")
        else:
            self.send_error(400, "Missing authorization code.")

    def log_message(self, format, *args):
        # Mute standard console request logs
        pass

def save_credentials(creds):
    with open(TOKEN_PATH, "w", encoding="utf-8") as f:
        json.dump({
            "token": creds.token,
            "refresh_token": creds.refresh_token,
            "token_uri": creds.token_uri,
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
            "scopes": creds.scopes
        }, f)

def get_credentials():
    """Returns valid and refreshed Credentials, or None if not authenticated."""
    if not os.path.exists(TOKEN_PATH):
        return None
        
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            save_credentials(creds)
        return creds
    except Exception as e:
        print(f"Error loading credentials: {e}")
        return None

def is_authenticated():
    creds = get_credentials()
    return creds is not None

def logout():
    if os.path.exists(TOKEN_PATH):
        os.remove(TOKEN_PATH)

def get_account_info():
    """Returns dict of user information: name, email, usage, limit, percent."""
    creds = get_credentials()
    if not creds:
        return None
        
    try:
        drive_service = build("drive", "v3", credentials=creds)
        about = drive_service.about().get(fields="user(displayName, emailAddress), storageQuota").execute()
        
        user = about.get("user", {})
        quota = about.get("storageQuota", {})
        
        limit = int(quota.get("limit", 0))
        usage = int(quota.get("usage", 0))
        percent = round((usage / limit) * 100) if limit > 0 else 0
        
        return {
            "name": user.get("displayName", "User"),
            "email": user.get("emailAddress", "Unknown"),
            "limit": limit,
            "usage": usage,
            "percent": percent
        }
    except Exception as e:
        print(f"Error fetching account details: {e}")
        return None

def start_auth_server(on_success_callback=None):
    """Launches local OAuth server in a background thread and opens browser to auth URL."""
    global _flow, _server
    
    app_config = config.get_config()
    client_id = app_config["settings"].get("client_id") or config.DEFAULT_CLIENT_ID
    client_secret = app_config["settings"].get("client_secret") or config.DEFAULT_CLIENT_SECRET
    
    if not client_id or not client_secret:
        raise ValueError("Google Client ID or Client Secret is missing.")
        
    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [REDIRECT_URI]
        }
    }
    
    _flow = Flow.from_client_config(
        client_config,
        scopes=SCOPES,
        redirect_uri=REDIRECT_URI
    )
    
    # Run server locally
    _server = HTTPServer(("localhost", REDIRECT_PORT), CallbackHandler)
    if on_success_callback:
        _server.on_success = on_success_callback
        
    # Start server in a background thread
    server_thread = threading.Thread(target=_server.serve_forever)
    server_thread.daemon = True
    server_thread.start()
    
    # Open default system web browser
    auth_url, _ = _flow.authorization_url(prompt="consent")
    webbrowser.open(auth_url)
