"""Authorize renewable Google Drive access for the Mac companion."""
import base64
import hashlib
import hmac
import http.server
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

from gig.drive import DRIVE_SCOPE, REFRESH_FILENAME, TOKEN_URL, _NoRedirect, _valid_token, read_desktop_client


def main():
    directory = Path.home() / '.local/share/hey-gig'
    client = read_desktop_client()
    if client is None:
        raise SystemExit('Save the Desktop OAuth client JSON with owner-only permissions first.')
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
    result = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            params = urllib.parse.parse_qs(url.query)
            if url.path != '/drive-oauth' or not hmac.compare_digest(params.get('state', [''])[0], state):
                self.send_error(404)
                return
            code = params.get('code', [''])[0]
            label = b'Drive access was not granted. Return to Hey GIG.'
            try:
                if code:
                    payload = dict(code=code, client_id=client['client_id'], client_secret=client['client_secret'],
                                   redirect_uri=redirect, grant_type='authorization_code', code_verifier=verifier)
                    request = urllib.request.Request(TOKEN_URL,
                        data=urllib.parse.urlencode(payload).encode())
                    opener = urllib.request.build_opener(_NoRedirect())
                    with opener.open(request, timeout=15) as response:
                        data = json.loads(response.read(8192))
                    refresh_token = data.get('refresh_token')
                    if DRIVE_SCOPE not in data.get('scope', '').split() or not _valid_token(refresh_token):
                        raise ValueError('Drive permission or refresh token missing')
                    with tempfile.NamedTemporaryFile(dir=directory, delete=False, mode='w') as token:
                        temporary = Path(token.name)
                        try:
                            token.write(refresh_token + '\n')
                            token.flush()
                            temporary.replace(directory / REFRESH_FILENAME)
                        finally:
                            temporary.unlink(missing_ok=True)
                    label = b'Hey GIG connected to Google Drive.'
                    result['status'] = 'Drive refresh token saved.'
                else:
                    result['status'] = 'Google returned without authorization.'
            except (ValueError, KeyError, OSError, AttributeError):
                result['status'] = 'Google authorization completed, but token exchange or storage failed.'
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(label)))
            self.end_headers()
            self.wfile.write(label)

    with http.server.HTTPServer(('127.0.0.1', 0), Callback) as server:
        server.timeout = 2
        redirect = f'http://127.0.0.1:{server.server_port}/drive-oauth'
        query = dict(client_id=client['client_id'], redirect_uri=redirect, response_type='code',
                     scope=DRIVE_SCOPE, state=state, code_challenge=challenge, code_challenge_method='S256',
                     access_type='offline', prompt='consent')
        subprocess.run(['open', '-a', 'Safari', 'https://accounts.google.com/o/oauth2/v2/auth?' +
                        urllib.parse.urlencode(query)], check=True)
        print('Opened the Google Drive consent flow in Safari.', flush=True)
        deadline = time.monotonic() + 600
        while not result and time.monotonic() < deadline:
            server.handle_request()
        status = result.get('status', 'Google approval timed out.')
        print(status, flush=True)
        return 0 if status == 'Drive refresh token saved.' else 1


if __name__ == '__main__':
    raise SystemExit(main())
