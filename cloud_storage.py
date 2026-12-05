import io
import os
import tempfile
import json
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2 import id_token
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from httplib2 import HttpLib2Error
from oauthlib.oauth2 import OAuth2Error
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaIoBaseDownload, MediaIoBaseUpload
from requests.exceptions import RequestException

CONFIG_DIR = Path.home() / ".config" / "paite-khuak"
CLIENT_SECRETS_FILE = Path(
    os.environ.get(
        "PAITE_GOOGLE_OAUTH_CLIENT",
        CONFIG_DIR / "google_oauth_client.json",
    )
)
TOKEN_FILE = CONFIG_DIR / "google_drive_token.json"
LOGIN_SCOPES = (
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "openid",
)
DRIVE_SCOPES = (*LOGIN_SCOPES, "https://www.googleapis.com/auth/drive.file")
SCOPES = DRIVE_SCOPES


class GoogleDriveError(RuntimeError):
    pass


class GoogleDriveStorage:
    def __init__(self, client_secrets_file=CLIENT_SECRETS_FILE, token_file=TOKEN_FILE):
        self.client_secrets_file = Path(client_secrets_file)
        self.token_file = Path(token_file)
        self._materialize_client_secrets_from_env()

    @property
    def oauth_configured(self):
        if not self.client_secrets_file.is_file():
            return False
        try:
            with self.client_secrets_file.open("r", encoding="utf-8") as client_file:
                config = json.load(client_file)
        except (OSError, json.JSONDecodeError):
            return False
        web_config = config.get("web") if isinstance(config, dict) else None
        if not isinstance(web_config, dict):
            return False
        return all(
            isinstance(web_config.get(key), str) and web_config[key]
            for key in ("client_id", "client_secret", "auth_uri", "token_uri")
        )

    def _materialize_client_secrets_from_env(self):
        client_json = os.environ.get("PAITE_GOOGLE_OAUTH_CLIENT_JSON")
        if not client_json:
            return
        try:
            config = json.loads(client_json)
            if not isinstance(config, dict) or not isinstance(config.get("web"), dict):
                return
        except json.JSONDecodeError:
            return

        self.client_secrets_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.client_secrets_file.parent, 0o700)
        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=".google-oauth-",
            suffix=".json",
            dir=self.client_secrets_file.parent,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as client_file:
                os.fchmod(client_file.fileno(), 0o600)
                json.dump(config, client_file)
            os.replace(temporary_path, self.client_secrets_file)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()

    @property
    def connected(self):
        return self.token_file.is_file()

    def authorization_url(
        self,
        state,
        redirect_uri,
        scopes=DRIVE_SCOPES,
        nonce=None,
        prompt="consent",
        login_hint=None,
        include_granted_scopes=True,
    ):
        if not self.client_secrets_file.is_file():
            raise GoogleDriveError(
                "Google OAuth client file is missing. See the Google Drive setup "
                "instructions in README.md."
            )
        try:
            flow = Flow.from_client_secrets_file(
                str(self.client_secrets_file),
                scopes=scopes,
                state=state,
            )
        except (OSError, ValueError) as error:
            raise GoogleDriveError("Could not read the Google OAuth client file.") from error

        flow.redirect_uri = redirect_uri
        optional_parameters = {}
        if nonce:
            optional_parameters["nonce"] = nonce
        if login_hint:
            optional_parameters["login_hint"] = login_hint
        url, _ = flow.authorization_url(
            access_type="offline",
            include_granted_scopes=(
                "true" if include_granted_scopes else "false"
            ),
            prompt=prompt,
            **optional_parameters,
        )
        if not flow.code_verifier:
            raise GoogleDriveError("Could not create the Google OAuth PKCE verifier.")
        return url, flow.code_verifier

    def complete_authorization(
        self,
        authorization_response,
        state,
        redirect_uri,
        *,
        code_verifier,
        scopes=DRIVE_SCOPES,
        nonce=None,
        expected_user_id=None,
        persist_token=True,
    ):
        if not self.client_secrets_file.is_file():
            raise GoogleDriveError("Google OAuth client file is missing.")
        if not isinstance(code_verifier, str) or not code_verifier:
            raise GoogleDriveError("Google OAuth PKCE verifier is missing.")
        try:
            flow = Flow.from_client_secrets_file(
                str(self.client_secrets_file),
                scopes=scopes,
                state=state,
                code_verifier=code_verifier,
                autogenerate_code_verifier=False,
            )
            flow.redirect_uri = redirect_uri
            flow.fetch_token(authorization_response=authorization_response)
            claims = id_token.verify_oauth2_token(
                flow.credentials.id_token,
                Request(),
                audience=flow.credentials.client_id,
            )
        except (
            GoogleAuthError,
            OAuth2Error,
            OSError,
            RequestException,
            ValueError,
            Warning,
        ) as error:
            raise GoogleDriveError("Google authorization failed.") from error

        user_id = claims.get("sub")
        if (
            not isinstance(user_id, str)
            or not user_id
            or claims.get("email_verified") is not True
            or (nonce and claims.get("nonce") != nonce)
        ):
            raise GoogleDriveError("Google sign-in could not verify this account.")
        if expected_user_id and user_id != expected_user_id:
            raise GoogleDriveError("Choose the Google account used to sign in.")

        if persist_token:
            self._write_token(flow.credentials.to_json())
        return claims

    def _write_token(self, token_json):
        self.token_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.token_file.parent, 0o700)
        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=".drive-token-",
            suffix=".tmp",
            dir=self.token_file.parent,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as token_file:
                os.fchmod(token_file.fileno(), 0o600)
                token_file.write(token_json)
            os.replace(temporary_path, self.token_file)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()

    def _credentials(self):
        if not self.token_file.is_file():
            raise GoogleDriveError("Connect Google Drive before syncing .puel files.")
        try:
            credentials = Credentials.from_authorized_user_file(
                str(self.token_file),
                scopes=SCOPES,
            )
        except (OSError, ValueError) as error:
            raise GoogleDriveError("The saved Google Drive token is invalid.") from error

        if credentials.expired and credentials.refresh_token:
            try:
                credentials.refresh(Request())
            except (GoogleAuthError, RequestException) as error:
                raise GoogleDriveError("Could not refresh Google Drive authorization.") from error
            self._write_token(credentials.to_json())
        if not credentials.valid:
            raise GoogleDriveError("Google Drive authorization has expired; reconnect it.")
        return credentials

    def _service(self):
        try:
            return build(
                "drive",
                "v3",
                credentials=self._credentials(),
                cache_discovery=False,
            )
        except (GoogleDriveError, HttpError, HttpLib2Error, OSError) as error:
            raise GoogleDriveError("Could not initialize the Google Drive API.") from error

    def upload_puel(self, filename, content, file_id=None):
        if Path(filename).name != filename or not filename.endswith(".puel"):
            raise GoogleDriveError("Cloud history filenames must end in .puel.")
        service = self._service()
        media = MediaIoBaseUpload(
            io.BytesIO(content),
            mimetype="application/octet-stream",
            resumable=False,
        )
        try:
            if not file_id:
                existing = service.files().list(
                    q=f"name = '{filename}' and trashed = false",
                    pageSize=1,
                    fields="files(id)",
                ).execute()
                matches = existing.get("files", [])
                if matches:
                    file_id = matches[0]["id"]
            if file_id:
                result = service.files().update(
                    fileId=file_id,
                    body={"name": filename},
                    media_body=media,
                    fields="id,name",
                ).execute()
            else:
                result = service.files().create(
                    body={"name": filename},
                    media_body=media,
                    fields="id,name",
                ).execute()
        except HttpError as error:
            raise GoogleDriveError("Google Drive could not save the .puel file.") from error
        return result["id"]

    def list_puel_files(self):
        service = self._service()
        files = []
        page_token = None
        try:
            while True:
                result = service.files().list(
                    q="name contains '.puel' and trashed = false",
                    pageSize=100,
                    pageToken=page_token,
                    fields="nextPageToken,files(id,name,mimeType,modifiedTime)",
                    orderBy="modifiedTime desc",
                ).execute()
                files.extend(
                    item
                    for item in result.get("files", [])
                    if item.get("name", "").endswith(".puel")
                )
                page_token = result.get("nextPageToken")
                if not page_token:
                    return files
        except HttpError as error:
            raise GoogleDriveError("Google Drive history could not be listed.") from error

    def download_puel(self, file_id):
        service = self._service()
        output = io.BytesIO()
        try:
            downloader = MediaIoBaseDownload(
                output,
                service.files().get_media(fileId=file_id),
            )
            done = False
            while not done:
                _, done = downloader.next_chunk()
        except HttpError as error:
            raise GoogleDriveError("Google Drive could not download this .puel file.") from error
        return output.getvalue()
