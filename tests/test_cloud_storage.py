import tempfile
import unittest
import json
from pathlib import Path
from unittest.mock import Mock, patch

from cloud_storage import GoogleDriveError, GoogleDriveStorage


class GoogleDriveStorageTests(unittest.TestCase):
    def test_oauth_setup_rejects_malformed_client_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client_file = Path(temp_dir) / "client.json"
            client_file.write_text("{", encoding="utf-8")
            storage = GoogleDriveStorage(
                client_secrets_file=client_file,
                token_file=Path(temp_dir) / "token.json",
            )

            self.assertFalse(storage.oauth_configured)

    def test_oauth_setup_accepts_json_environment_value(self):
        config = {
            "web": {
                "client_id": "client-id",
                "client_secret": "client-secret",
                "auth_uri": "https://accounts.google.test/auth",
                "token_uri": "https://accounts.google.test/token",
            }
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            client_file = Path(temp_dir) / "client.json"
            with patch.dict(
                "os.environ",
                {"PAITE_GOOGLE_OAUTH_CLIENT_JSON": json.dumps(config)},
            ):
                storage = GoogleDriveStorage(
                    client_secrets_file=client_file,
                    token_file=Path(temp_dir) / "token.json",
                )

            self.assertTrue(storage.oauth_configured)
            self.assertTrue(client_file.is_file())

    def test_oauth_setup_requires_a_local_client_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = GoogleDriveStorage(
                client_secrets_file=Path(temp_dir) / "missing.json",
                token_file=Path(temp_dir) / "token.json",
            )

            with self.assertRaisesRegex(GoogleDriveError, "client file is missing"):
                storage.authorization_url("state", "http://127.0.0.1/callback")

    def test_authorization_url_returns_the_generated_pkce_verifier(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client_file = Path(temp_dir) / "client.json"
            client_file.write_text("{}", encoding="utf-8")
            storage = GoogleDriveStorage(client_file, Path(temp_dir) / "token.json")
            flow = Mock()
            flow.code_verifier = "generated-verifier"
            flow.authorization_url.return_value = (
                "https://accounts.google.test/auth",
                "state",
            )

            with patch(
                "cloud_storage.Flow.from_client_secrets_file",
                return_value=flow,
            ):
                result = storage.authorization_url(
                    "state",
                    "https://app.example.test/drive/callback",
                )

        self.assertEqual(
            result,
            ("https://accounts.google.test/auth", "generated-verifier"),
        )
        flow.authorization_url.assert_called_once_with(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )

    def test_authorization_url_can_disable_incremental_scopes(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client_file = Path(temp_dir) / "client.json"
            client_file.write_text("{}", encoding="utf-8")
            storage = GoogleDriveStorage(client_file, Path(temp_dir) / "token.json")
            flow = Mock()
            flow.code_verifier = "generated-verifier"
            flow.authorization_url.return_value = (
                "https://accounts.google.test/auth",
                "state",
            )

            with patch(
                "cloud_storage.Flow.from_client_secrets_file",
                return_value=flow,
            ):
                storage.authorization_url(
                    "state",
                    "https://app.example.test/drive/callback",
                    include_granted_scopes=False,
                )

        flow.authorization_url.assert_called_once_with(
            access_type="offline",
            include_granted_scopes="false",
            prompt="consent",
        )

    def test_oauth_scope_warning_is_reported_as_authorization_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client_file = Path(temp_dir) / "client.json"
            client_file.write_text("{}", encoding="utf-8")
            storage = GoogleDriveStorage(client_file, Path(temp_dir) / "token.json")
            flow = Mock()
            flow.fetch_token.side_effect = Warning("Scope has changed.")

            with patch(
                "cloud_storage.Flow.from_client_secrets_file",
                return_value=flow,
            ):
                with self.assertRaisesRegex(
                    GoogleDriveError,
                    "Google authorization failed",
                ):
                    storage.complete_authorization(
                        "https://app.example.test/drive/callback?code=abc&state=state",
                        "state",
                        "https://app.example.test/drive/callback",
                        code_verifier="original-pkce-verifier",
                        persist_token=False,
                    )

    def test_oauth_callback_validates_account_and_saves_private_token(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client_file = Path(temp_dir) / "client.json"
            client_file.write_text("{}", encoding="utf-8")
            token_file = Path(temp_dir) / "user" / "token.json"
            storage = GoogleDriveStorage(client_file, token_file)
            flow = Mock()
            flow.credentials.id_token = "signed-id-token"
            flow.credentials.client_id = "client-id"
            flow.credentials.to_json.return_value = '{"refresh_token":"private"}'

            with patch(
                "cloud_storage.Flow.from_client_secrets_file",
                return_value=flow,
            ) as create_flow, patch(
                "cloud_storage.id_token.verify_oauth2_token",
                return_value={
                    "sub": "google-user-id",
                    "email": "user@example.test",
                    "email_verified": True,
                    "nonce": "expected-nonce",
                },
            ) as verify_token:
                claims = storage.complete_authorization(
                    "https://app.example.test/drive/callback?code=abc&state=state",
                    "state",
                    "https://app.example.test/drive/callback",
                    code_verifier="original-pkce-verifier",
                    nonce="expected-nonce",
                    expected_user_id="google-user-id",
                )

            self.assertEqual(claims["sub"], "google-user-id")
            verify_token.assert_called_once()
            self.assertEqual(
                create_flow.call_args.kwargs["code_verifier"],
                "original-pkce-verifier",
            )
            self.assertFalse(
                create_flow.call_args.kwargs["autogenerate_code_verifier"]
            )
            self.assertTrue(token_file.is_file())
            self.assertEqual(token_file.read_text(encoding="utf-8"), flow.credentials.to_json.return_value)
            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)

    def test_oauth_callback_requires_a_pkce_verifier(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = GoogleDriveStorage(
                Path(temp_dir) / "client.json",
                Path(temp_dir) / "token.json",
            )
            storage.client_secrets_file.write_text("{}", encoding="utf-8")

            with self.assertRaisesRegex(GoogleDriveError, "PKCE verifier is missing"):
                storage.complete_authorization(
                    "https://app.example.test/drive/callback?code=abc&state=state",
                    "state",
                    "https://app.example.test/drive/callback",
                    code_verifier="",
                )

    def test_oauth_callback_rejects_token_for_different_google_user(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            client_file = Path(temp_dir) / "client.json"
            client_file.write_text("{}", encoding="utf-8")
            token_file = Path(temp_dir) / "token.json"
            storage = GoogleDriveStorage(client_file, token_file)
            flow = Mock()
            flow.credentials.id_token = "signed-id-token"
            flow.credentials.client_id = "client-id"

            with patch(
                "cloud_storage.Flow.from_client_secrets_file",
                return_value=flow,
            ), patch(
                "cloud_storage.id_token.verify_oauth2_token",
                return_value={
                    "sub": "different-google-user",
                    "email_verified": True,
                    "nonce": "expected-nonce",
                },
            ):
                with self.assertRaisesRegex(
                    GoogleDriveError,
                    "Choose the Google account used to sign in",
                ):
                    storage.complete_authorization(
                        "https://app.example.test/drive/callback?code=abc&state=state",
                        "state",
                        "https://app.example.test/drive/callback",
                        code_verifier="original-pkce-verifier",
                        nonce="expected-nonce",
                        expected_user_id="google-user-id",
                    )

            self.assertFalse(token_file.exists())

    def test_upload_creates_encrypted_file_with_puel_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = GoogleDriveStorage(
                client_secrets_file=Path(temp_dir) / "client.json",
                token_file=Path(temp_dir) / "token.json",
            )
            service = Mock()
            files = service.files.return_value
            files.list.return_value.execute.return_value = {"files": []}
            files.create.return_value.execute.return_value = {"id": "drive-id"}

            with patch.object(storage, "_service", return_value=service):
                result = storage.upload_puel("chat-id.puel", b"encrypted bytes")

            self.assertEqual(result, "drive-id")
            files.create.assert_called_once()
            self.assertEqual(
                files.create.call_args.kwargs["media_body"]._fd.getvalue(),
                b"encrypted bytes",
            )

    def test_upload_updates_existing_matching_file(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = GoogleDriveStorage(
                client_secrets_file=Path(temp_dir) / "client.json",
                token_file=Path(temp_dir) / "token.json",
            )
            service = Mock()
            files = service.files.return_value
            files.list.return_value.execute.return_value = {
                "files": [{"id": "existing-drive-id"}]
            }
            files.update.return_value.execute.return_value = {
                "id": "existing-drive-id"
            }

            with patch.object(storage, "_service", return_value=service):
                result = storage.upload_puel("chat-id.puel", b"new encrypted bytes")

            self.assertEqual(result, "existing-drive-id")
            files.update.assert_called_once()
            self.assertEqual(
                files.update.call_args.kwargs["fileId"],
                "existing-drive-id",
            )

    def test_upload_rejects_non_puel_paths(self):
        storage = GoogleDriveStorage()

        with self.assertRaises(GoogleDriveError):
            storage.upload_puel("../secret.txt", b"data")


if __name__ == "__main__":
    unittest.main()
