import hashlib
import io
import re
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, PropertyMock, patch

from cloud_storage import GoogleDriveStorage
import web_app
from puel import PuelStore, encrypt_document

PASSPHRASE = "a strong test passphrase"


class BrowserAppTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        history_dir = Path(self.temp_dir.name) / "history"
        web_app.STORE = PuelStore(history_dir)
        web_app.HISTORY_DIR = history_dir
        web_app.app.config.update(
            TESTING=True,
            PUEL_PASSPHRASE=PASSPHRASE,
            REQUIRE_GOOGLE_LOGIN=False,
            REQUIRE_GOOGLE_DRIVE=False,
        )
        self.client = web_app.app.test_client()

    def tearDown(self):
        web_app.app.config["PUEL_PASSPHRASE"] = None
        self.temp_dir.cleanup()

    def _csrf_token(self):
        response = self.client.get("/")
        match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match)
        return match.group(1).decode()

    def _sign_in(self, client, user_id, email):
        with client.session_transaction() as browser_session:
            browser_session["google_user"] = {
                "sub": user_id,
                "email": email,
                "name": email.split("@", 1)[0],
            }

    def _new_chat(self, csrf_token):
        response = self.client.post(
            "/chat/new",
            data={
                "csrf_token": csrf_token,
                "title": "New test chat",
                "chatbot": "paite_gen_z",
                "mods": ["sino_tibetan_brain", "paite_punctuation"],
                "theme": "80s_mechanical",
            },
        )
        self.assertEqual(response.status_code, 302)
        return response.location.rsplit("/", 1)[-1]

    def test_home_offers_multiselect_mods_and_mechanical_theme(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'name="mods"', response.data)
        self.assertIn(b"80s Mechanical", response.data)
        self.assertIn(b'name="puel_file"', response.data)
        self.assertIn(b'name="import_passphrase"', response.data)

    def test_home_shows_paite_gen_z_as_default_when_corpus_is_available(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            corpus_file = Path(temp_dir) / "sentences.txt"
            corpus_file.write_text("mi ka pai\n", encoding="utf-8")
            with patch.object(web_app, "CORPUS_FILE", corpus_file):
                response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Paite Gen Z", response.data)
        self.assertRegex(
            response.data,
            rb'name="chatbot" value="paite_gen_z"\s+checked required',
        )
        self.assertIn(b"Ready", response.data)

    def test_chat_lines_use_configured_corpus_and_current_chat(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            corpus_file = Path(temp_dir) / "sentences.txt"
            corpus_file.write_text("from corpus\n", encoding="utf-8")
            with patch.object(web_app, "CORPUS_FILE", corpus_file):
                lines = web_app._chat_lines(
                    {"messages": [{"text": "from this chat"}]}
                )

        self.assertEqual(lines, ["from corpus", "from this chat"])

    def test_public_oauth_information_pages_do_not_require_sign_in(self):
        with patch.dict(
            web_app.app.config,
            {
                "REQUIRE_GOOGLE_LOGIN": True,
                "REQUIRE_GOOGLE_DRIVE": True,
            },
        ):
            about = self.client.get("/about")
            privacy = self.client.get("/privacy")
            terms = self.client.get("/terms")

        self.assertEqual(about.status_code, 200)
        self.assertEqual(privacy.status_code, 200)
        self.assertEqual(terms.status_code, 200)
        self.assertIn(b"Paite Gen Z", about.data)
        self.assertIn(b"owner-provided Paite Gen Z corpus", privacy.data)
        self.assertIn(b"Sign in with Google", about.data)
        self.assertIn(b"Google Drive", privacy.data)
        self.assertIn(b"Google API Services User Data Policy", privacy.data)
        self.assertIn(b"Terms of Service", terms.data)
        self.assertIn(web_app.PUBLIC_SUPPORT_EMAIL.encode(), privacy.data)

    def test_home_keeps_drive_connect_option_when_oauth_client_is_missing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = GoogleDriveStorage(
                client_secrets_file=Path(temp_dir) / "missing.json",
                token_file=Path(temp_dir) / "missing-token.json",
            )
            with patch.object(web_app, "GoogleDriveStorage", return_value=storage):
                response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Google Drive", response.data)
        self.assertIn(b"Sign in with Google", response.data)
        self.assertNotIn(b"Google OAuth client file is missing", response.data)
        self.assertNotIn(b'name="auto_upload"', response.data)

    def test_drive_connect_redirects_without_showing_setup_error(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            storage = GoogleDriveStorage(
                client_secrets_file=Path(temp_dir) / "missing.json",
                token_file=Path(temp_dir) / "missing-token.json",
            )
            with patch.object(web_app, "GoogleDriveStorage", return_value=storage):
                response = self.client.get("/drive/connect")
                home_response = self.client.get(response.location, follow_redirects=True)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(home_response.status_code, 200)
        self.assertNotIn(b"Google OAuth client file is missing", home_response.data)
        self.assertNotIn(b"Google Drive setup is needed before connecting.", home_response.data)

    def test_google_users_have_separate_vaults_and_session_passphrases(self):
        original_data_dir = web_app.APP_DATA_DIR
        original_login_required = web_app.app.config["REQUIRE_GOOGLE_LOGIN"]
        client_one = web_app.app.test_client()
        client_two = web_app.app.test_client()
        session_ids = []
        with tempfile.TemporaryDirectory() as temp_dir:
            web_app.APP_DATA_DIR = Path(temp_dir)
            web_app.app.config["REQUIRE_GOOGLE_LOGIN"] = True
            try:
                self._sign_in(client_one, "google-subject-one", "one@example.test")
                unlock_page = client_one.get("/unlock")
                csrf = re.search(
                    rb'name="csrf_token" value="([^"]+)"',
                    unlock_page.data,
                ).group(1).decode()
                client_one.post(
                    "/unlock",
                    data={
                        "csrf_token": csrf,
                        "passphrase": "first user's private passphrase",
                        "confirm_passphrase": "first user's private passphrase",
                    },
                )
                home_page = client_one.get("/")
                csrf = re.search(
                    rb'name="csrf_token" value="([^"]+)"',
                    home_page.data,
                ).group(1).decode()
                create_response = client_one.post(
                    "/chat/new",
                    data={
                        "csrf_token": csrf,
                        "title": "First user's private chat",
                        "mods": [],
                        "theme": "80s_mechanical",
                    },
                )
                chat_id = create_response.location.rsplit("/", 1)[-1]

                with client_one.session_transaction() as browser_session:
                    session_ids.append(browser_session["vault_session_id"])
                cookie = web_app.app.session_interface.get_signing_serializer(
                    web_app.app
                ).loads(client_one.get_cookie("session").value)
                self.assertNotIn("first user's private passphrase", repr(cookie))

                self._sign_in(client_two, "google-subject-two", "two@example.test")
                second_unlock = client_two.get("/unlock")
                csrf = re.search(
                    rb'name="csrf_token" value="([^"]+)"',
                    second_unlock.data,
                ).group(1).decode()
                client_two.post(
                    "/unlock",
                    data={
                        "csrf_token": csrf,
                        "passphrase": "second user's private passphrase",
                        "confirm_passphrase": "second user's private passphrase",
                    },
                )

                self.assertEqual(client_two.get(f"/chat/{chat_id}").status_code, 404)
                self.assertEqual(client_one.get(f"/chat/{chat_id}").status_code, 200)
                accounts_dir = Path(temp_dir) / "accounts"
                account_one = hashlib.sha256(b"google-subject-one").hexdigest()
                account_two = hashlib.sha256(b"google-subject-two").hexdigest()
                self.assertTrue(
                    (accounts_dir / account_one / "history" / f"{chat_id}.puel").is_file()
                )
                self.assertFalse(
                    (accounts_dir / account_two / "history" / f"{chat_id}.puel").exists()
                )
            finally:
                for session_id in session_ids:
                    web_app.VAULT_SESSIONS.remove(session_id)
                web_app.APP_DATA_DIR = original_data_dir
                web_app.app.config["REQUIRE_GOOGLE_LOGIN"] = original_login_required

    def test_free_host_requires_drive_before_vault_unlock(self):
        storage = Mock()
        storage.connected = False
        client = web_app.app.test_client()
        with patch.dict(
            web_app.app.config,
            {
                "REQUIRE_GOOGLE_LOGIN": True,
                "REQUIRE_GOOGLE_DRIVE": True,
            },
        ):
            self._sign_in(client, "google-user-id", "user@example.test")
            with patch.object(web_app, "GoogleDriveStorage", return_value=storage):
                response = client.get("/unlock")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Connect Google Drive", response.data)
        self.assertNotIn(b'name="passphrase"', response.data)

    def test_unlock_restores_encrypted_drive_history(self):
        original_data_dir = web_app.APP_DATA_DIR
        chat_id = str(uuid.uuid4())
        document = {
            "schema_version": 1,
            "chat_id": chat_id,
            "title": "Cloud conversation",
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
            "theme": "80s_mechanical",
            "mods": [],
            "auto_upload": True,
            "messages": [],
        }
        storage = Mock()
        storage.connected = True
        storage.list_puel_files.return_value = [
            {"id": "drive-file-id", "name": f"{chat_id}.puel"}
        ]
        storage.download_puel.return_value = encrypt_document(document, PASSPHRASE)
        client = web_app.app.test_client()

        with tempfile.TemporaryDirectory() as temp_dir:
            web_app.APP_DATA_DIR = Path(temp_dir)
            session_ids = []
            try:
                with patch.dict(
                    web_app.app.config,
                    {
                        "REQUIRE_GOOGLE_LOGIN": True,
                        "REQUIRE_GOOGLE_DRIVE": True,
                    },
                ):
                    self._sign_in(client, "google-user-id", "user@example.test")
                    with patch.object(
                        web_app,
                        "GoogleDriveStorage",
                        return_value=storage,
                    ):
                        unlock_page = client.get("/unlock")
                        csrf = re.search(
                            rb'name="csrf_token" value="([^"]+)"',
                            unlock_page.data,
                        ).group(1).decode()
                        response = client.post(
                            "/unlock",
                            data={
                                "csrf_token": csrf,
                                "passphrase": PASSPHRASE,
                            },
                        )

                with client.session_transaction() as browser_session:
                    session_ids.append(browser_session["vault_session_id"])
                account_id = hashlib.sha256(b"google-user-id").hexdigest()
                restored_store = PuelStore(
                    Path(temp_dir) / "accounts" / account_id / "history"
                )
                self.assertEqual(response.status_code, 302)
                storage.download_puel.assert_called_once_with("drive-file-id")
                self.assertEqual(restored_store.load(chat_id, PASSPHRASE), document)
            finally:
                for session_id in session_ids:
                    web_app.VAULT_SESSIONS.remove(session_id)
                web_app.APP_DATA_DIR = original_data_dir

    def test_google_login_starts_openid_flow_with_nonce(self):
        storage = Mock()
        storage.oauth_configured = True
        storage.authorization_url.return_value = (
            "https://accounts.google.test/auth",
            "pkce-verifier",
        )

        with patch.dict(web_app.app.config, {"REQUIRE_GOOGLE_LOGIN": True}):
            with patch.object(web_app, "GoogleDriveStorage", return_value=storage):
                response = self.client.get("/auth/google")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, "https://accounts.google.test/auth")
        call_args = storage.authorization_url.call_args
        self.assertEqual(
            call_args.kwargs["scopes"],
            (
                "https://www.googleapis.com/auth/userinfo.email",
                "https://www.googleapis.com/auth/userinfo.profile",
                "openid",
            ),
        )
        self.assertFalse(call_args.kwargs["include_granted_scopes"])
        self.assertTrue(call_args.kwargs["nonce"])
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["google_oauth_flow"], "login")
            self.assertEqual(
                browser_session["google_oauth_code_verifier"],
                "pkce-verifier",
            )
            self.assertEqual(
                browser_session["google_oauth_nonce"],
                call_args.kwargs["nonce"],
            )

    def test_google_callback_creates_account_session(self):
        state = "trusted-oauth-state"
        nonce = "trusted-oauth-nonce"
        storage = Mock()
        storage.complete_authorization.return_value = {
            "sub": "google-user-id",
            "email": "user@example.test",
            "name": "Test User",
        }
        with patch.dict(web_app.app.config, {"REQUIRE_GOOGLE_LOGIN": True}):
            with self.client.session_transaction() as browser_session:
                browser_session["google_oauth_state"] = state
                browser_session["google_oauth_nonce"] = nonce
                browser_session["google_oauth_flow"] = "login"
                browser_session["google_oauth_code_verifier"] = "pkce-verifier"
            with patch.object(web_app, "GoogleDriveStorage", return_value=storage):
                response = self.client.get(
                    f"/drive/callback?state={state}&code=authorization-code"
                )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.location.endswith("/unlock"))
        storage.complete_authorization.assert_called_once()
        self.assertFalse(
            storage.complete_authorization.call_args.kwargs["persist_token"]
        )
        self.assertEqual(
            storage.complete_authorization.call_args.kwargs["code_verifier"],
            "pkce-verifier",
        )
        with self.client.session_transaction() as browser_session:
            self.assertEqual(browser_session["google_user"]["sub"], "google-user-id")

    def test_drive_callback_uses_the_signed_in_users_token_path(self):
        original_data_dir = web_app.APP_DATA_DIR
        user_id = "google-user-id"
        state = "drive-oauth-state"
        nonce = "drive-oauth-nonce"
        storage = Mock()
        storage.complete_authorization.return_value = {
            "sub": user_id,
            "email_verified": True,
            "nonce": nonce,
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            web_app.APP_DATA_DIR = Path(temp_dir)
            try:
                with patch.dict(
                    web_app.app.config,
                    {"REQUIRE_GOOGLE_LOGIN": True},
                ):
                    self._sign_in(self.client, user_id, "user@example.test")
                    with self.client.session_transaction() as browser_session:
                        browser_session["google_oauth_state"] = state
                        browser_session["google_oauth_nonce"] = nonce
                        browser_session["google_oauth_flow"] = "drive"
                        browser_session["google_oauth_code_verifier"] = "pkce-verifier"
                    with patch.object(
                        web_app,
                        "GoogleDriveStorage",
                        return_value=storage,
                    ) as storage_factory:
                        response = self.client.get(
                            f"/drive/callback?state={state}&code=authorization-code"
                        )

                account_dir = (
                    Path(temp_dir)
                    / "accounts"
                    / hashlib.sha256(user_id.encode()).hexdigest()
                )
                self.assertEqual(response.status_code, 302)
                storage_factory.assert_called_once_with(
                    token_file=account_dir / "google_drive_token.json"
                )
                self.assertTrue(
                    storage.complete_authorization.call_args.kwargs[
                        "persist_token"
                    ]
                )
            finally:
                web_app.APP_DATA_DIR = original_data_dir

    def test_chat_hides_drive_upload_when_not_connected(self):
        chat_id = self._new_chat(self._csrf_token())
        with patch.object(
            GoogleDriveStorage,
            "connected",
            new_callable=PropertyMock,
            return_value=False,
        ):
            response = self.client.get(f"/chat/{chat_id}")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b"Upload to Drive", response.data)

    def test_start_chat_saves_selected_mods_in_encrypted_history(self):
        chat_id = self._new_chat(self._csrf_token())

        document = web_app.STORE.load(chat_id, PASSPHRASE)
        self.assertEqual(
            document["mods"],
            ["sino_tibetan_brain", "paite_punctuation"],
        )
        self.assertEqual(document["chatbot"], "paite_gen_z")
        self.assertEqual(document["theme"], "80s_mechanical")
        self.assertNotIn(b"New test chat", web_app.STORE.path_for(chat_id).read_bytes())

    def test_import_puel_reencrypts_with_current_vault_passphrase(self):
        source_chat = web_app.STORE.load(
            self._new_chat(self._csrf_token()),
            PASSPHRASE,
        )
        source_chat["chat_id"] = str(uuid.uuid4())
        source_chat["title"] = "Imported conversation"
        file_passphrase = "another source passphrase"
        encrypted_file = encrypt_document(source_chat, file_passphrase)

        response = self.client.post(
            "/history/import",
            data={
                "csrf_token": self._csrf_token(),
                "import_passphrase": file_passphrase,
                "puel_file": (io.BytesIO(encrypted_file), "chat.puel"),
            },
            content_type="multipart/form-data",
        )

        self.assertEqual(response.status_code, 302)
        imported_chat = web_app.STORE.load(source_chat["chat_id"], PASSPHRASE)
        self.assertEqual(imported_chat["title"], "Imported conversation")
        self.assertNotIn(
            b"Imported conversation",
            web_app.STORE.path_for(source_chat["chat_id"]).read_bytes(),
        )

    def test_import_puel_rejects_wrong_passphrase(self):
        source_chat = web_app.STORE.load(
            self._new_chat(self._csrf_token()),
            PASSPHRASE,
        )
        source_chat["chat_id"] = str(uuid.uuid4())
        encrypted_file = encrypt_document(source_chat, "another source passphrase")

        response = self.client.post(
            "/history/import",
            data={
                "csrf_token": self._csrf_token(),
                "import_passphrase": "wrong source passphrase",
                "puel_file": (io.BytesIO(encrypted_file), "chat.puel"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Wrong passphrase or modified .puel file.", response.data)
        self.assertFalse(web_app.STORE.path_for(source_chat["chat_id"]).exists())

    def test_import_puel_does_not_overwrite_existing_chat(self):
        chat_id = self._new_chat(self._csrf_token())
        existing_chat = web_app.STORE.load(chat_id, PASSPHRASE)
        imported_chat = dict(existing_chat, title="Replacement")
        encrypted_file = encrypt_document(imported_chat, PASSPHRASE)

        response = self.client.post(
            "/history/import",
            data={
                "csrf_token": self._csrf_token(),
                "import_passphrase": PASSPHRASE,
                "puel_file": (io.BytesIO(encrypted_file), "chat.puel"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"This chat is already in local history.", response.data)
        self.assertEqual(
            web_app.STORE.load(chat_id, PASSPHRASE)["title"],
            existing_chat["title"],
        )

    def test_chat_sends_message_and_keeps_history_encrypted(self):
        csrf_token = self._csrf_token()
        chat_id = self._new_chat(csrf_token)

        with patch.object(web_app, "_reply_to", return_value="Test response"):
            response = self.client.post(
                f"/chat/{chat_id}",
                data={"csrf_token": csrf_token, "message": 'Is this "quoted"?' },
            )

        self.assertEqual(response.status_code, 302)
        document = web_app.STORE.load(chat_id, PASSPHRASE)
        user_message = document["messages"][0]
        self.assertEqual(user_message["text"], 'Is this "quoted"?')
        self.assertEqual(
            user_message["features"],
            ["Interrogative cue", "Quoted text"],
        )
        encrypted_file = web_app.STORE.path_for(chat_id).read_bytes()
        self.assertNotIn(b'Is this "quoted"?', encrypted_file)
        self.assertIn(b"Test response", self.client.get(f"/chat/{chat_id}").data)

    def test_auto_upload_receives_only_encrypted_puel_bytes(self):
        with patch.object(
            GoogleDriveStorage,
            "connected",
            new_callable=PropertyMock,
            return_value=True,
        ):
            response = self.client.post(
                "/chat/new",
                data={
                    "csrf_token": self._csrf_token(),
                    "title": "Cloud sync test",
                    "mods": [],
                    "theme": "80s_mechanical",
                    "auto_upload": "on",
                },
            )
            chat_id = response.location.rsplit("/", 1)[-1]
            with patch.object(web_app, "_reply_to", return_value="private response"):
                with patch.object(
                    web_app.GoogleDriveStorage,
                    "upload_puel",
                    return_value="drive-id",
                ) as upload_mock:
                    self.client.post(
                        f"/chat/{chat_id}",
                        data={
                            "csrf_token": self._csrf_token(),
                            "message": "private chat text",
                        },
                    )

        uploaded_bytes = upload_mock.call_args.args[1]
        self.assertIn(b'"format":"puel"', uploaded_bytes)
        self.assertNotIn(b"private chat text", uploaded_bytes)

    def test_free_mode_always_uploads_new_chats(self):
        storage = Mock()
        storage.connected = True
        storage.oauth_configured = True
        with patch.dict(web_app.app.config, {"REQUIRE_GOOGLE_DRIVE": True}):
            with patch.object(web_app, "_drive_storage", return_value=storage):
                response = self.client.post(
                    "/chat/new",
                    data={
                        "csrf_token": self._csrf_token(),
                        "title": "Required cloud sync",
                        "mods": [],
                        "theme": "80s_mechanical",
                    },
                )

        self.assertEqual(response.status_code, 302)
        storage.upload_puel.assert_called_once()
        self.assertIn(
            b'"format":"puel"',
            storage.upload_puel.call_args.args[1],
        )

    def test_local_export_downloads_encrypted_puel(self):
        chat_id = self._new_chat(self._csrf_token())
        response = self.client.get(f"/chat/{chat_id}/export")
        self.addCleanup(response.close)
        encrypted_file = web_app.STORE.path_for(chat_id).read_bytes()

        self.assertEqual(response.status_code, 200)
        self.assertIn(
            f"{chat_id}.puel".encode(),
            response.headers["Content-Disposition"].encode(),
        )
        self.assertEqual(response.data, encrypted_file)

    def test_posts_without_csrf_token_are_rejected(self):
        response = self.client.post("/chat/new", data={"title": "No token"})

        self.assertEqual(response.status_code, 400)

    def test_lock_requires_passphrase_again_to_open_history(self):
        self._new_chat(self._csrf_token())
        token = self._csrf_token()

        response = self.client.post("/lock", data={"csrf_token": token})

        self.assertEqual(response.status_code, 302)
        self.assertIsNone(web_app.app.config["PUEL_PASSPHRASE"])
        unlock_page = self.client.get("/unlock")
        csrf = re.search(
            rb'name="csrf_token" value="([^"]+)"',
            unlock_page.data,
        ).group(1).decode()
        wrong_password = self.client.post(
            "/unlock",
            data={"csrf_token": csrf, "passphrase": "wrong passphrase"},
        )
        self.assertEqual(wrong_password.status_code, 302)
        self.assertIsNone(web_app.app.config["PUEL_PASSPHRASE"])

        csrf = re.search(
            rb'name="csrf_token" value="([^"]+)"',
            self.client.get("/unlock").data,
        ).group(1).decode()
        correct_password = self.client.post(
            "/unlock",
            data={"csrf_token": csrf, "passphrase": PASSPHRASE},
        )
        self.assertEqual(correct_password.status_code, 302)
        self.assertEqual(web_app.app.config["PUEL_PASSPHRASE"], PASSPHRASE)

    def test_unknown_mod_is_rejected(self):
        response = self.client.post(
            "/chat/new",
            data={
                "csrf_token": self._csrf_token(),
                "mods": ["not-a-real-mod"],
                "theme": "80s_mechanical",
            },
        )

        self.assertEqual(response.status_code, 400)


if __name__ == "__main__":
    unittest.main()
