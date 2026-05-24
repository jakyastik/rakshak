const { google } = require('googleapis');
const express = require('express');
const configManager = require('./config');

const CALLBACK_PORT = 32993;
const REDIRECT_URI = `http://localhost:${CALLBACK_PORT}/oauth2callback`;

let callbackServer = null;

/**
 * Creates and returns a raw Google OAuth2 Client using credentials stored in config.
 * Throws an error if credentials are not configured.
 */
function createOAuth2Client() {
  const config = configManager.getConfig();
  const { client_id, client_secret } = config.credentials;

  if (!client_id || !client_secret) {
    throw new Error('Missing Google API credentials. Please set them in Settings.');
  }

  return new google.auth.OAuth2(
    client_id,
    client_secret,
    REDIRECT_URI
  );
}

/**
 * Creates an authorized OAuth2 Client loaded with the saved tokens.
 * Automatically handles token refresh events and saves the new tokens.
 */
function getAuthenticatedClient() {
  const config = configManager.getConfig();
  const oauth2Client = createOAuth2Client();

  if (!config.tokens || !config.tokens.access_token) {
    throw new Error('No authentication tokens found. Please log in.');
  }

  oauth2Client.setCredentials(config.tokens);

  // When Google API refreshes an expired access_token, save it automatically
  oauth2Client.on('tokens', (newTokens) => {
    const currentConfig = configManager.getConfig();
    const mergedTokens = { ...currentConfig.tokens, ...newTokens };
    configManager.updateConfig({ tokens: mergedTokens });
    console.log('Google Drive OAuth tokens automatically refreshed and saved.');
  });

  return oauth2Client;
}

/**
 * Initiates the Google OAuth2 login flow.
 * Spins up a temporary server, returns the authentication URL to open in browser,
 * and calls the onAuthSuccess callback once complete.
 * 
 * @param {Function} onAuthSuccess Callback function when login is successful, receives tokens.
 * @param {Function} onAuthError Callback function if login fails.
 * @returns {string} The URL to open in the browser.
 */
function startLoginFlow(onAuthSuccess, onAuthError) {
  // If there's an existing callback server running, shut it down first
  stopLoginServer();

  const oauth2Client = createOAuth2Client();

  // Generate the auth URL
  const authUrl = oauth2Client.generateAuthUrl({
    access_type: 'offline', // Crucial to get a refresh_token
    scope: ['https://www.googleapis.com/auth/drive'],
    prompt: 'consent' // Force Google consent screen to ensure refresh token is returned
  });

  const app = express();

  app.get('/oauth2callback', async (req, res) => {
    const { code, error } = req.query;

    if (error) {
      console.error('OAuth Callback Error:', error);
      res.status(400).send(`
        <html>
          <body style="font-family: Arial, sans-serif; background-color: #0b0d17; color: #ff4b5c; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0;">
            <div style="background-color: #161b33; padding: 40px; border-radius: 12px; border: 1px solid rgba(255, 75, 92, 0.3); text-align: center; box-shadow: 0 8px 32px rgba(0,0,0,0.5);">
              <h1 style="margin-bottom: 20px;">Authentication Failed</h1>
              <p style="color: #a0aec0; margin-bottom: 30px;">Google returned an error: ${error}</p>
              <p style="font-size: 14px; color: #718096;">You can close this tab and try again in the Rakshak app.</p>
            </div>
          </body>
        </html>
      `);
      if (onAuthError) onAuthError(new Error(`Google OAuth error: ${error}`));
      stopLoginServer();
      return;
    }

    try {
      // Exchange code for access & refresh tokens
      const { tokens } = await oauth2Client.getToken(code);
      
      // Save tokens in configuration
      configManager.updateConfig({ tokens });

      // Send a premium styled response to the browser
      res.send(`
        <html>
          <body style="font-family: Arial, sans-serif; background-color: #0b0d17; color: #ffffff; display: flex; align-items: center; justify-content: center; height: 100vh; margin: 0;">
            <div style="background-color: #161b33; padding: 40px; border-radius: 12px; border: 1px solid rgba(94, 93, 240, 0.3); text-align: center; box-shadow: 0 8px 32px rgba(0,0,0,0.5); max-width: 400px;">
              <div style="font-size: 60px; color: #00f2fe; margin-bottom: 20px;">✓</div>
              <h1 style="margin: 0 0 10px 0; font-size: 24px; background: linear-gradient(135deg, #00f2fe, #5e5df0); -webkit-background-clip: text; -webkit-text-fill-color: transparent;">Rakshak Connected</h1>
              <p style="color: #a0aec0; line-height: 1.5; margin-bottom: 30px;">Your Google Drive account has been successfully linked with Rakshak.</p>
              <p style="font-size: 14px; color: #718096;">You can close this tab now and return to the Rakshak application.</p>
            </div>
          </body>
        </html>
      `);

      console.log('Google Drive Authentication successful.');
      if (onAuthSuccess) onAuthSuccess(tokens);
    } catch (err) {
      console.error('Error retrieving OAuth access token:', err);
      res.status(500).send('Authentication failed while retrieving access token.');
      if (onAuthError) onAuthError(err);
    } finally {
      stopLoginServer();
    }
  });

  callbackServer = app.listen(CALLBACK_PORT, () => {
    console.log(`OAuth callback server listening on http://localhost:${CALLBACK_PORT}`);
  });

  return authUrl;
}

/**
 * Shuts down the local OAuth callback server.
 */
function stopLoginServer() {
  if (callbackServer) {
    callbackServer.close();
    callbackServer = null;
    console.log('OAuth callback server stopped.');
  }
}

/**
 * Verifies if the current credentials work and the tokens are valid.
 * @returns {Promise<boolean>} True if authentication is fully functional.
 */
async function verifyAuthentication() {
  try {
    const oauth2Client = getAuthenticatedClient();
    const drive = google.drive({ version: 'v3', auth: oauth2Client });
    
    // Test API call to get about info (specifically name and storage quota)
    await drive.about.get({ fields: 'user,storageQuota' });
    return true;
  } catch (err) {
    console.warn('Authentication verification failed:', err.message);
    return false;
  }
}

/**
 * Fetches Google account details and storage quota info.
 */
async function getAccountInfo() {
  const oauth2Client = getAuthenticatedClient();
  const drive = google.drive({ version: 'v3', auth: oauth2Client });
  const response = await drive.about.get({ fields: 'user,storageQuota' });
  return response.data;
}

module.exports = {
  startLoginFlow,
  stopLoginServer,
  getAuthenticatedClient,
  verifyAuthentication,
  getAccountInfo
};
