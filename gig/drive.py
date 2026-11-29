"""Create a PDF in the configured Google Drive using its OAuth access token."""
import json
import os
import re
import stat
from threading import Lock
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from gig.provider_setup import read_private_value

DRIVE_SCOPE = 'https://www.googleapis.com/auth/drive.file'
TOKEN_URL = 'https://oauth2.googleapis.com/token'
REFRESH_FILENAME = 'google-drive-refresh-token'
_refresh_lock = Lock()
_cached_token = None

_UPLOAD_PATH = '/upload/drive/v3/files'
_UPLOAD_URL = f'https://www.googleapis.com{_UPLOAD_PATH}?uploadType=resumable&fields=id,webViewLink'


class DriveUploadError(ValueError):
    """A Drive upload could not be completed."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _valid_token(value):
    return (isinstance(value, str) and 0 < len(value) <= 4096 and value.isascii()
            and not any(character.isspace() for character in value))


def read_desktop_client():
    path = Path.home() / '.local/share/hey-gig/google-drive-client.json'
    try:
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or mode & 0o077:
            return None
        with path.open() as file:
            client = json.loads(file.read(8193))['installed']
        if _valid_token(client['client_id']) and _valid_token(client['client_secret']):
            return client
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return None


def _legacy_token():
    token = os.environ.get('GIG_GOOGLE_DRIVE_TOKEN', '').strip()
    return token if _valid_token(token) else read_private_value('google-drive-token')


def _refresh_credentials():
    refresh_token = read_private_value(REFRESH_FILENAME)
    client = read_desktop_client() if refresh_token else None
    if client:
        return client['client_id'], client['client_secret'], refresh_token
    return None


def drive_configured():
    return bool(_refresh_credentials() or _legacy_token())


def _fetch_token(credentials):
    client_id, client_secret, refresh_token = credentials
    payload = {'client_id': client_id, 'client_secret': client_secret,
               'refresh_token': refresh_token, 'grant_type': 'refresh_token'}
    request = urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode(payload).encode())
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=10) as response:
            result = json.loads(response.read(8192))
        token = result['access_token']
        expires = result['expires_in']
        if not _valid_token(token) or type(expires) is not int or expires <= 0:
            raise ValueError
        return token, expires
    except urllib.error.HTTPError as error:
        try:
            rejected = json.loads(error.read(8192)).get('error') == 'invalid_grant'
        except (ValueError, OSError, AttributeError):
            rejected = False
        finally:
            error.close()
        if rejected:
            raise DriveUploadError('Google Drive access expired or was revoked. Reconnect Drive on the Mac.') from None
        raise DriveUploadError('Google Drive could not renew access. Try again or reconnect on the Mac.') from None
    except (OSError, ValueError, KeyError, TypeError):
        raise DriveUploadError('Google Drive could not renew access. Try again or reconnect on the Mac.') from None


def drive_access_token():
    global _cached_token
    credentials = _refresh_credentials()
    if not credentials:
        return _legacy_token()
    with _refresh_lock:
        now = time.monotonic()
        if _cached_token and _cached_token[0] == credentials and now < _cached_token[2]:
            return _cached_token[1]
        token, expires = _fetch_token(credentials)
        _cached_token = (credentials, token, now + expires - min(60, expires / 2))
        return token


def _view_url(result):
    if not isinstance(result, dict):
        raise DriveUploadError('Drive did not return a file reference. Check Drive before retrying.')
    identifier = result.get('id', '')
    if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', identifier):
        raise DriveUploadError('Drive did not return a file ID. Check Drive before retrying.')
    view = result.get('webViewLink')
    if isinstance(view, str):
        try:
            location = urllib.parse.urlsplit(view)
            if location.scheme == 'https' and location.netloc == 'drive.google.com':
                return view
        except ValueError:
            pass
    return f'https://drive.google.com/file/d/{identifier}/view'


def upload_pdf(pdf: bytes, filename: str) -> str:
    """Upload a PDF and return its Drive view link. Drive permissions follow its defaults."""
    if not isinstance(pdf, bytes) or not pdf.startswith(b'%PDF-'):
        raise DriveUploadError('The selected document is not a PDF.')
    if not isinstance(filename, str) or not filename.lower().endswith('.pdf') or not filename.strip():
        raise DriveUploadError('Enter a PDF filename.')
    token = drive_access_token()
    if not token:
        raise DriveUploadError('Configure a Google Drive OAuth access token on the Mac.')
    opener = urllib.request.build_opener(_NoRedirect())
    auth = {'Authorization': 'Bearer ' + token}
    metadata = json.dumps({'name': filename, 'mimeType': 'application/pdf'}).encode()
    initiate = urllib.request.Request(
        _UPLOAD_URL, data=metadata, headers={
            **auth,
            'Content-Type': 'application/json; charset=UTF-8',
            'X-Upload-Content-Type': 'application/pdf',
            'X-Upload-Content-Length': str(len(pdf)),
        }, method='POST',
    )
    upload_started = False
    try:
        with opener.open(initiate, timeout=15) as response:
            session_url = response.headers.get('Location', '')
        location = urllib.parse.urlsplit(session_url)
        if (location.scheme, location.netloc, location.path) != ('https', 'www.googleapis.com', _UPLOAD_PATH):
            raise DriveUploadError('Drive did not return a valid upload session.')
        request = urllib.request.Request(
            session_url, data=pdf, headers={**auth, 'Content-Type': 'application/pdf'}, method='PUT',
        )
        upload_started = True
        with opener.open(request, timeout=90) as response:
            return _view_url(json.loads(response.read(32_768)))
    except urllib.error.HTTPError as error:
        code = error.code
        error.close()
        if code == 401:
            raise DriveUploadError('Google Drive OAuth access needs to be refreshed.') from None
        if code == 403:
            raise DriveUploadError('Google Drive rejected upload access. Check the account and drive.file scope.') from None
        if upload_started and (code == 308 or code >= 500):
            raise DriveUploadError('Drive did not confirm the upload. Check Drive before retrying.') from None
        raise DriveUploadError(f'Google Drive upload failed (HTTP {code}).') from None
    except (OSError, json.JSONDecodeError, UnicodeError) as error:
        if upload_started:
            raise DriveUploadError('Drive did not confirm the upload. Check Drive before retrying.') from error
        raise DriveUploadError('Could not start a Google Drive upload session.') from error
