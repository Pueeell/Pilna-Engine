import hashlib
import os
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

import paite_chatbot
from cloud_storage import (
    DRIVE_SCOPES,
    GoogleDriveError,
    GoogleDriveStorage,
    LOGIN_SCOPES,
)
from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.middleware.proxy_fix import ProxyFix
from puel import (
    MIN_PASSPHRASE_LENGTH,
    PuelError,
    PuelStore,
    decrypt_document,
)

APP_DATA_DIR = Path(
    os.environ.get("PAITE_APP_DATA_DIR", Path.home() / ".paite_khuak")
)
HISTORY_DIR = Path(
    os.environ.get("PAITE_HISTORY_DIR", APP_DATA_DIR / "history")
)
STORE = PuelStore(HISTORY_DIR)
VAULT_SESSION_TTL_SECONDS = 30 * 60
REQUIRE_GOOGLE_DRIVE = os.environ.get(
    "PAITE_REQUIRE_GOOGLE_DRIVE",
    "",
).lower() in {"1", "true", "yes"}
AVAILABLE_MODS = {
    "sino_tibetan_brain": "Corpus-observed trigram constraint",
    "paite_punctuation": "Interrogative and quotation vector cues",
}
AVAILABLE_CHATBOTS = {"paite_gen_z": "Paite Gen Z"}
DEFAULT_CHATBOT_ID = "paite_gen_z"
CORPUS_FILE = Path(
    os.environ.get("PAITE_GEN_Z_CORPUS_FILE", paite_chatbot.DATA_FILE)
)
THEMES = {"80s_mechanical": "80s Mechanical"}
PUBLIC_SUPPORT_EMAIL = "neihguktangval@gmail.com"

app = Flask(__name__)
REQUIRE_GOOGLE_LOGIN = os.environ.get("PAITE_REQUIRE_GOOGLE_LOGIN", "").lower() in {
    "1",
    "true",
    "yes",
}
web_secret = os.environ.get("PAITE_KHUAK_WEB_SECRET")
if REQUIRE_GOOGLE_LOGIN and not web_secret:
    raise RuntimeError("PAITE_KHUAK_WEB_SECRET must be set when Google login is required.")
if REQUIRE_GOOGLE_DRIVE and not REQUIRE_GOOGLE_LOGIN:
    raise RuntimeError("Google Drive persistence requires Google login.")
app.secret_key = web_secret or secrets.token_bytes(32)
app.config.update(
    PUEL_PASSPHRASE=None,
    REQUIRE_GOOGLE_LOGIN=REQUIRE_GOOGLE_LOGIN,
    REQUIRE_GOOGLE_DRIVE=REQUIRE_GOOGLE_DRIVE,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=REQUIRE_GOOGLE_LOGIN,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)
if REQUIRE_GOOGLE_LOGIN:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)


class VaultSessions:
    def __init__(self, ttl_seconds):
        self.ttl_seconds = ttl_seconds
        self._entries = {}
        self._lock = threading.Lock()

    def get(self, session_id):
        if not session_id:
            return None
        now = time.monotonic()
        with self._lock:
            expired = [
                key for key, (_, expires_at) in self._entries.items()
                if expires_at <= now
            ]
            for key in expired:
                del self._entries[key]
            entry = self._entries.get(session_id)
            if entry is None:
                return None
            passphrase, _ = entry
            self._entries[session_id] = (
                passphrase,
                now + self.ttl_seconds,
            )
            return passphrase

    def set(self, session_id, passphrase):
        with self._lock:
            self._entries[session_id] = (
                passphrase,
                time.monotonic() + self.ttl_seconds,
            )

    def remove(self, session_id):
        with self._lock:
            self._entries.pop(session_id, None)


VAULT_SESSIONS = VaultSessions(VAULT_SESSION_TTL_SECONDS)


def _google_user():
    user = session.get("google_user")
    if not isinstance(user, dict) or not isinstance(user.get("sub"), str):
        return None
    return user


def _account_directory(user_id):
    account_key = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    accounts_dir = APP_DATA_DIR / "accounts"
    accounts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(accounts_dir, 0o700)
    directory = accounts_dir / account_key
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    return directory


def _current_store():
    if not app.config["REQUIRE_GOOGLE_LOGIN"]:
        return STORE
    user = _google_user()
    if user is None:
        abort(401)
    return PuelStore(_account_directory(user["sub"]) / "history")


def _drive_storage():
    if not app.config["REQUIRE_GOOGLE_LOGIN"]:
        return GoogleDriveStorage()
    user = _google_user()
    if user is None:
        abort(401)
    token_file = _account_directory(user["sub"]) / "google_drive_token.json"
    return GoogleDriveStorage(token_file=token_file)


def _active_passphrase():
    if app.config["REQUIRE_GOOGLE_LOGIN"]:
        return VAULT_SESSIONS.get(session.get("vault_session_id"))
    return app.config["PUEL_PASSPHRASE"]


def _set_active_passphrase(passphrase):
    if app.config["REQUIRE_GOOGLE_LOGIN"]:
        vault_session_id = session.get("vault_session_id")
        if not vault_session_id:
            vault_session_id = secrets.token_urlsafe(32)
            session["vault_session_id"] = vault_session_id
        session.permanent = True
        VAULT_SESSIONS.set(vault_session_id, passphrase)
        return
    app.config["PUEL_PASSPHRASE"] = passphrase


def _clear_active_passphrase():
    if app.config["REQUIRE_GOOGLE_LOGIN"]:
        VAULT_SESSIONS.remove(session.get("vault_session_id"))
        session.pop("vault_session_id", None)
        return
    app.config["PUEL_PASSPHRASE"] = None


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _passphrase():
    passphrase = _active_passphrase()
    if not passphrase:
        abort(401)
    return passphrase


def requires_unlock(view_function):
    @wraps(view_function)
    def wrapped(*args, **kwargs):
        if app.config["REQUIRE_GOOGLE_LOGIN"] and _google_user() is None:
            return redirect(url_for("login"))
        if not _active_passphrase():
            return redirect(url_for("unlock"))
        return view_function(*args, **kwargs)

    return wrapped


@app.before_request
def validate_csrf_token():
    if request.method == "POST":
        expected = session.get("csrf_token")
        submitted = request.form.get("csrf_token", "")
        if not expected or not secrets.compare_digest(expected, submitted):
            abort(400)


@app.context_processor
def template_context():
    token = session.setdefault("csrf_token", secrets.token_urlsafe(32))
    return {
        "csrf_token": token,
        "available_mods": AVAILABLE_MODS,
        "available_chatbots": AVAILABLE_CHATBOTS,
        "themes": THEMES,
        "unlocked": bool(_active_passphrase()),
        "google_user": _google_user(),
        "drive_required": app.config["REQUIRE_GOOGLE_DRIVE"],
    }


@app.route("/unlock", methods=["GET", "POST"])
def unlock():
    if app.config["REQUIRE_GOOGLE_LOGIN"] and _google_user() is None:
        return redirect(url_for("login"))
    store = _current_store()
    has_local_history = any(store.history_dir.glob("*.puel"))
    drive_storage = _drive_storage()
    drive_connected = drive_storage.connected
    drive_files = []
    if app.config["REQUIRE_GOOGLE_DRIVE"] and not drive_connected:
        return render_template(
            "unlock.html",
            has_history=has_local_history,
            minimum_length=MIN_PASSPHRASE_LENGTH,
            drive_connected=False,
            drive_error=False,
        )
    if drive_connected:
        try:
            drive_files = drive_storage.list_puel_files()
        except GoogleDriveError as error:
            app.logger.warning("Could not check Google Drive history: %s", error)
            return render_template(
                "unlock.html",
                has_history=has_local_history,
                minimum_length=MIN_PASSPHRASE_LENGTH,
                drive_connected=False,
                drive_error=True,
            ), 503
    has_history = has_local_history or bool(drive_files)
    if request.method == "GET":
        return render_template(
            "unlock.html",
            has_history=has_history,
            minimum_length=MIN_PASSPHRASE_LENGTH,
            drive_connected=drive_connected,
            drive_error=False,
        )

    if app.config["REQUIRE_GOOGLE_DRIVE"] and not drive_connected:
        flash("Connect Google Drive before opening or creating a vault.", "error")
        return redirect(url_for("unlock"))

    passphrase = request.form.get("passphrase", "")
    if len(passphrase) < MIN_PASSPHRASE_LENGTH:
        flash(
            f"Choose a passphrase with at least {MIN_PASSPHRASE_LENGTH} characters.",
            "error",
        )
        return redirect(url_for("unlock"))

    if has_history:
        try:
            store.list_chats(passphrase)
            _restore_drive_history(drive_storage, drive_files, store, passphrase)
        except PuelError as error:
            flash(str(error), "error")
            return redirect(url_for("unlock"))
        except GoogleDriveError as error:
            app.logger.warning("Could not restore Google Drive history: %s", error)
            flash("Google Drive history could not be restored. Reconnect and try again.", "error")
            return redirect(url_for("unlock"))
    elif passphrase != request.form.get("confirm_passphrase", ""):
        flash("The passphrases do not match.", "error")
        return redirect(url_for("unlock"))

    _set_active_passphrase(passphrase)
    flash("Encrypted chat history unlocked for this app session.", "success")
    return redirect(url_for("home"))


@app.post("/lock")
@requires_unlock
def lock():
    _clear_active_passphrase()
    if not app.config["REQUIRE_GOOGLE_LOGIN"]:
        session.clear()
    flash("Chat history locked.", "success")
    return redirect(url_for("unlock"))


@app.get("/login")
def login():
    if not app.config["REQUIRE_GOOGLE_LOGIN"]:
        return redirect(url_for("unlock"))
    if _google_user() is not None:
        return redirect(url_for("unlock"))
    storage = GoogleDriveStorage()
    if not storage.oauth_configured:
        app.logger.error("Google sign-in is unavailable because its OAuth client is not configured.")
        return render_template("login.html", oauth_ready=False), 503
    return render_template("login.html", oauth_ready=True)


@app.get("/about")
def about():
    return render_template(
        "about.html",
        support_email=PUBLIC_SUPPORT_EMAIL,
    )


@app.get("/privacy")
def privacy():
    return render_template(
        "privacy.html",
        support_email=PUBLIC_SUPPORT_EMAIL,
    )


@app.get("/terms")
def terms():
    return render_template(
        "terms.html",
        support_email=PUBLIC_SUPPORT_EMAIL,
    )


@app.get("/auth/google")
def google_login():
    if not app.config["REQUIRE_GOOGLE_LOGIN"]:
        return redirect(url_for("unlock"))
    storage = GoogleDriveStorage()
    if not storage.oauth_configured:
        app.logger.error("Google sign-in is unavailable because its OAuth client is not configured.")
        return render_template("login.html", oauth_ready=False), 503

    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    session["google_oauth_state"] = state
    session["google_oauth_nonce"] = nonce
    session["google_oauth_flow"] = "login"
    try:
        authorization_url, code_verifier = storage.authorization_url(
            state,
            _oauth_redirect_uri(),
            scopes=LOGIN_SCOPES,
            nonce=nonce,
            prompt="select_account",
            include_granted_scopes=False,
        )
    except GoogleDriveError as error:
        app.logger.error("Could not start Google sign-in: %s", error)
        return render_template("login.html", oauth_ready=False), 503
    session["google_oauth_code_verifier"] = code_verifier
    return redirect(authorization_url)


@app.post("/logout")
def logout():
    _clear_active_passphrase()
    session.clear()
    if app.config["REQUIRE_GOOGLE_LOGIN"]:
        return redirect(url_for("login"))
    return redirect(url_for("unlock"))


@app.get("/")
@requires_unlock
def home():
    store = _current_store()
    try:
        chats = store.list_chats(_passphrase())
    except PuelError as error:
        chats = []
        flash(str(error), "error")
    drive_storage = _drive_storage()
    selected_mods = session.get(
        "selected_mods",
        list(AVAILABLE_MODS),
    )
    selected_chatbot = session.get("selected_chatbot", DEFAULT_CHATBOT_ID)
    if selected_chatbot not in AVAILABLE_CHATBOTS:
        selected_chatbot = DEFAULT_CHATBOT_ID
    return render_template(
        "home.html",
        chats=chats,
        selected_mods=selected_mods,
        selected_chatbot=selected_chatbot,
        corpus_available=CORPUS_FILE.is_file() and CORPUS_FILE.stat().st_size > 0,
        drive_connected=drive_storage.connected,
        drive_oauth_configured=drive_storage.oauth_configured,
        drive_required=app.config["REQUIRE_GOOGLE_DRIVE"],
    )


@app.post("/chat/new")
@requires_unlock
def new_chat():
    selected_mods = request.form.getlist("mods")
    invalid_mods = set(selected_mods) - set(AVAILABLE_MODS)
    if invalid_mods:
        abort(400)
    chatbot_id = request.form.get("chatbot", DEFAULT_CHATBOT_ID)
    if chatbot_id not in AVAILABLE_CHATBOTS:
        abort(400)
    theme = request.form.get("theme", "80s_mechanical")
    if theme not in THEMES:
        abort(400)

    title = request.form.get("title", "").strip()[:80] or "New Chat"
    chat_id = str(uuid.uuid4())
    now = _timestamp()
    drive_connected = _drive_storage().connected
    if app.config["REQUIRE_GOOGLE_DRIVE"] and not drive_connected:
        flash("Reconnect Google Drive before starting a chat.", "error")
        return redirect(url_for("unlock"))
    chat = {
        "schema_version": 1,
        "chat_id": chat_id,
        "title": title,
        "created_at": now,
        "updated_at": now,
        "theme": theme,
        "chatbot": chatbot_id,
        "mods": selected_mods,
        "auto_upload": app.config["REQUIRE_GOOGLE_DRIVE"]
        or (request.form.get("auto_upload") == "on" and drive_connected),
        "messages": [],
    }
    _save_chat(chat)
    session["selected_mods"] = selected_mods
    session["selected_chatbot"] = chatbot_id
    return redirect(url_for("chat", chat_id=chat_id))


def _load_chat_or_404(chat_id):
    try:
        path = _current_store().path_for(chat_id)
    except PuelError:
        abort(404)
    if not path.is_file():
        abort(404)
    try:
        return _current_store().load(chat_id, _passphrase())
    except PuelError as error:
        abort(409, description=f"Could not open this encrypted chat: {error}")


def _validate_chat_document(document):
    if type(document.get("schema_version")) is not int or document["schema_version"] != 1:
        raise PuelError("Unsupported chat document format.")

    chat_id = document.get("chat_id")
    try:
        canonical_id = str(uuid.UUID(chat_id))
    except (AttributeError, TypeError, ValueError) as error:
        raise PuelError("The .puel file has an invalid chat identifier.") from error
    if canonical_id != chat_id:
        raise PuelError("The .puel file has an invalid chat identifier.")

    if any(
        not isinstance(document.get(field), str)
        for field in ("title", "created_at", "updated_at", "theme")
    ):
        raise PuelError("The .puel file has invalid chat details.")
    if not isinstance(document.get("mods"), list) or not all(
        isinstance(mod, str) for mod in document["mods"]
    ):
        raise PuelError("The .puel file has invalid mod settings.")
    chatbot_id = document.get("chatbot", DEFAULT_CHATBOT_ID)
    if not isinstance(chatbot_id, str) or chatbot_id not in AVAILABLE_CHATBOTS:
        raise PuelError("The .puel file has invalid chatbot settings.")
    if not isinstance(document.get("auto_upload"), bool):
        raise PuelError("The .puel file has invalid sync settings.")

    messages = document.get("messages")
    if not isinstance(messages, list):
        raise PuelError("The .puel file has invalid messages.")
    for message in messages:
        if (
            not isinstance(message, dict)
            or not isinstance(message.get("role"), str)
            or message["role"] not in {"user", "assistant"}
            or not isinstance(message.get("text"), str)
            or not isinstance(message.get("created_at"), str)
            or not isinstance(message.get("features"), list)
            or not all(isinstance(feature, str) for feature in message["features"])
        ):
            raise PuelError("The .puel file has an invalid message.")
    return document


def _restore_drive_history(drive_storage, files, store, passphrase):
    for drive_file in files:
        filename = drive_file.get("name")
        file_id = drive_file.get("id")
        if not isinstance(filename, str) or not isinstance(file_id, str):
            raise PuelError("Google Drive returned invalid chat file details.")
        if not filename.endswith(".puel"):
            continue
        try:
            chat_id = str(uuid.UUID(filename[:-5]))
        except ValueError as error:
            raise PuelError("Google Drive returned an invalid chat filename.") from error
        if filename != f"{chat_id}.puel":
            raise PuelError("Google Drive returned an invalid chat filename.")
        if store.path_for(chat_id).exists():
            continue
        document = _validate_chat_document(
            decrypt_document(drive_storage.download_puel(file_id), passphrase)
        )
        if document["chat_id"] != chat_id:
            raise PuelError("The chat identifier does not match the Drive filename.")
        store.save(document, passphrase)


def _chat_lines(chat):
    lines = []
    if CORPUS_FILE.is_file():
        with CORPUS_FILE.open(encoding="utf-8") as corpus_file:
            lines.extend(line.strip() for line in corpus_file if line.strip())
    lines.extend(
        message["text"]
        for message in chat["messages"]
        if message["text"].strip()
    )
    return lines


def _punctuation_features(text, selected_mods):
    if "paite_punctuation" not in selected_mods:
        return []
    is_interrogative, quoted_words = (
        paite_chatbot.PUNCTUATION_DETECTOR.detect_punctuation_features(
            text,
            paite_chatbot.tokenize,
        )
    )
    features = []
    if is_interrogative:
        features.append("Interrogative cue")
    if quoted_words:
        features.append("Quoted text")
    return features


def _reply_to(chat):
    lines = _chat_lines(chat)
    model = paite_chatbot.build_language_model(lines)
    syntax_transitions = None
    if "sino_tibetan_brain" in chat["mods"]:
        syntax_transitions = paite_chatbot.build_syntax_transitions(
            lines,
            paite_chatbot.load_khuak_rules(),
        )
    return paite_chatbot.generate(
        model,
        syntax_transitions=syntax_transitions,
    )


def _save_chat(chat):
    if app.config["REQUIRE_GOOGLE_DRIVE"]:
        chat["auto_upload"] = True
    passphrase = _passphrase()
    path = _current_store().save(chat, passphrase)
    if not chat["auto_upload"]:
        return
    try:
        _drive_storage().upload_puel(
            path.name,
            path.read_bytes(),
        )
        flash("Encrypted .puel history synced to Google Drive.", "success")
    except GoogleDriveError as error:
        if app.config["REQUIRE_GOOGLE_DRIVE"]:
            app.logger.warning("Required Google Drive sync failed: %s", error)
            flash(
                "This chat is saved only for the current session because Google Drive sync failed. Reconnect and try again before leaving.",
                "error",
            )
        else:
            flash(f"Saved locally; Google Drive sync failed: {error}", "error")


@app.route("/chat/<chat_id>", methods=["GET", "POST"])
@requires_unlock
def chat(chat_id):
    conversation = _load_chat_or_404(chat_id)
    if request.method == "POST":
        user_text = request.form.get("message", "").strip()
        if not user_text:
            flash("Enter a message before sending.", "error")
            return redirect(url_for("chat", chat_id=chat_id))
        if len(user_text) > 4000:
            flash("Messages must be 4,000 characters or fewer.", "error")
            return redirect(url_for("chat", chat_id=chat_id))

        user_message = {
            "role": "user",
            "text": user_text,
            "created_at": _timestamp(),
            "features": _punctuation_features(user_text, conversation["mods"]),
        }
        conversation["messages"].append(user_message)
        if conversation["title"] == "New Chat":
            conversation["title"] = user_text[:80]
        reply = _reply_to(conversation)
        conversation["messages"].append(
            {
                "role": "assistant",
                "text": reply,
                "created_at": _timestamp(),
                "features": [],
            }
        )
        conversation["updated_at"] = _timestamp()
        _save_chat(conversation)
        return redirect(url_for("chat", chat_id=chat_id))

    return render_template(
        "chat.html",
        chat=conversation,
        drive_connected=_drive_storage().connected,
    )


@app.get("/chat/<chat_id>/export")
@requires_unlock
def export_chat(chat_id):
    _load_chat_or_404(chat_id)
    path = _current_store().path_for(chat_id)
    response = send_file(
        path,
        as_attachment=True,
        download_name=f"{chat_id}.puel",
        mimetype="application/octet-stream",
        max_age=0,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/history/import")
@requires_unlock
def import_puel():
    uploaded_file = request.files.get("puel_file")
    if uploaded_file is None or not uploaded_file.filename:
        flash("Choose a .puel file to import.", "error")
        return redirect(url_for("home"))
    if Path(uploaded_file.filename).suffix.lower() != ".puel":
        flash("Choose a file with the .puel extension.", "error")
        return redirect(url_for("home"))

    try:
        document = _validate_chat_document(
            decrypt_document(
                uploaded_file.read(),
                request.form.get("import_passphrase", ""),
            )
        )
        destination = _current_store().path_for(document["chat_id"])
        if destination.exists():
            raise PuelError("This chat is already in local history.")
        _save_chat(document)
    except PuelError as error:
        flash(f"Could not import .puel file: {error}", "error")
        return redirect(url_for("home"))

    flash("Chat imported and encrypted with this vault's passphrase.", "success")
    return redirect(url_for("home"))


def _oauth_redirect_uri():
    public_base_url = os.environ.get("PAITE_PUBLIC_BASE_URL")
    root_url = public_base_url.rstrip("/") if public_base_url else request.url_root.rstrip("/")
    return root_url + url_for("google_oauth_callback")


@app.get("/drive/connect")
def drive_connect():
    if app.config["REQUIRE_GOOGLE_LOGIN"] and _google_user() is None:
        return redirect(url_for("login"))
    if (
        not app.config["REQUIRE_GOOGLE_DRIVE"]
        and not _active_passphrase()
    ):
        return redirect(url_for("unlock"))
    storage = _drive_storage()
    if not storage.oauth_configured:
        app.logger.warning(
            "Google Drive sign-in requested, but the OAuth client is not configured."
        )
        return redirect(url_for("home"))
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    session["google_oauth_state"] = state
    session["google_oauth_nonce"] = nonce
    session["google_oauth_flow"] = "drive"
    try:
        authorization_url, code_verifier = storage.authorization_url(
            state,
            _oauth_redirect_uri(),
            scopes=DRIVE_SCOPES,
            nonce=nonce,
            login_hint=(_google_user() or {}).get("email"),
        )
    except GoogleDriveError as error:
        if not storage.oauth_configured:
            app.logger.warning(
                "Google Drive OAuth client became unavailable during sign-in: %s",
                error,
            )
            return redirect(url_for("home"))
        flash(str(error), "error")
        return redirect(url_for("home"))
    session["google_oauth_code_verifier"] = code_verifier
    return redirect(authorization_url)


@app.get("/drive/callback")
def google_oauth_callback():
    expected_state = session.pop("google_oauth_state", None)
    expected_nonce = session.pop("google_oauth_nonce", None)
    flow_type = session.pop("google_oauth_flow", None)
    code_verifier = session.pop("google_oauth_code_verifier", None)
    if not expected_state or not secrets.compare_digest(
        expected_state,
        request.args.get("state", ""),
    ):
        abort(400)
    if (
        flow_type not in {"login", "drive"}
        or not expected_nonce
        or not code_verifier
    ):
        abort(400)
    if request.args.get("error"):
        flash("Google authorization was not completed.", "error")
        return redirect(url_for("login") if flow_type == "login" else url_for("home"))

    if flow_type == "drive" and app.config["REQUIRE_GOOGLE_LOGIN"]:
        if _google_user() is None:
            return redirect(url_for("login"))
        storage = _drive_storage()
        expected_user_id = _google_user()["sub"]
    else:
        storage = GoogleDriveStorage()
        expected_user_id = None

    try:
        claims = storage.complete_authorization(
            request.url,
            expected_state,
            _oauth_redirect_uri(),
            code_verifier=code_verifier,
            scopes=LOGIN_SCOPES if flow_type == "login" else DRIVE_SCOPES,
            nonce=expected_nonce,
            expected_user_id=expected_user_id,
            persist_token=flow_type == "drive",
        )
    except GoogleDriveError as error:
        app.logger.warning("Google OAuth flow failed: %s", error)
        flash(
            "Google sign-in could not be completed."
            if flow_type == "login"
            else "Google Drive connection could not be completed.",
            "error",
        )
        return redirect(url_for("login") if flow_type == "login" else url_for("home"))

    if flow_type == "login":
        VAULT_SESSIONS.remove(session.get("vault_session_id"))
        session.clear()
        session["google_user"] = {
            "sub": claims["sub"],
            "email": claims.get("email", ""),
            "name": claims.get("name", ""),
        }
        flash("Signed in with Google.", "success")
        return redirect(url_for("unlock"))

    flash("Google Drive connected.", "success")
    return redirect(url_for("home"))


@app.post("/chat/<chat_id>/upload")
@requires_unlock
def upload_chat(chat_id):
    _load_chat_or_404(chat_id)
    path = _current_store().path_for(chat_id)
    try:
        _drive_storage().upload_puel(path.name, path.read_bytes())
    except GoogleDriveError as error:
        flash(str(error), "error")
    else:
        flash("Encrypted .puel history uploaded to Google Drive.", "success")
    return redirect(url_for("chat", chat_id=chat_id))


@app.get("/drive/history")
@requires_unlock
def drive_history():
    try:
        files = _drive_storage().list_puel_files()
    except GoogleDriveError as error:
        flash(str(error), "error")
        return redirect(url_for("home"))
    return render_template("drive_history.html", files=files)


@app.post("/drive/restore/<file_id>")
@requires_unlock
def restore_from_drive(file_id):
    try:
        content = _drive_storage().download_puel(file_id)
        document = _validate_chat_document(
            decrypt_document(content, _passphrase())
        )
        if app.config["REQUIRE_GOOGLE_DRIVE"]:
            document["auto_upload"] = True
        _current_store().save(document, _passphrase())
    except (GoogleDriveError, PuelError, KeyError) as error:
        flash(f"Could not restore this .puel history: {error}", "error")
        return redirect(url_for("drive_history"))
    return redirect(url_for("chat", chat_id=document["chat_id"]))


@app.get("/health")
def health():
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
