import base64
import binascii
import json
import os
import tempfile
import uuid
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

PUEL_VERSION = 1
MIN_PASSPHRASE_LENGTH = 12
KDF_N = 2**15
KDF_R = 8
KDF_P = 1
SALT_LENGTH = 16
NONCE_LENGTH = 12
KEY_LENGTH = 32
ASSOCIATED_DATA = b"PAITE-PUEL:1"
DEFAULT_HISTORY_DIR = Path.home() / ".paite_khuak" / "history"


class PuelError(ValueError):
    pass


def _derive_key(passphrase, salt):
    if not isinstance(passphrase, str):
        raise PuelError("Passphrase must be text.")
    return Scrypt(
        salt=salt,
        length=KEY_LENGTH,
        n=KDF_N,
        r=KDF_R,
        p=KDF_P,
    ).derive(passphrase.encode("utf-8"))


def encrypt_document(document, passphrase):
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE_LENGTH:
        raise PuelError(
            f"Passphrases must contain at least {MIN_PASSPHRASE_LENGTH} characters."
        )
    if not isinstance(document, dict):
        raise PuelError("Only JSON object documents can be stored in .puel files.")

    salt = os.urandom(SALT_LENGTH)
    nonce = os.urandom(NONCE_LENGTH)
    plaintext = json.dumps(
        document,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    ciphertext = AESGCM(_derive_key(passphrase, salt)).encrypt(
        nonce,
        plaintext,
        ASSOCIATED_DATA,
    )
    envelope = {
        "format": "puel",
        "version": PUEL_VERSION,
        "cipher": "AES-256-GCM",
        "kdf": "scrypt",
        "kdf_params": {"n": KDF_N, "r": KDF_R, "p": KDF_P},
        "salt": base64.urlsafe_b64encode(salt).decode("ascii"),
        "nonce": base64.urlsafe_b64encode(nonce).decode("ascii"),
        "ciphertext": base64.urlsafe_b64encode(ciphertext).decode("ascii"),
    }
    return json.dumps(envelope, separators=(",", ":")).encode("utf-8")


def decrypt_document(encrypted_data, passphrase):
    try:
        envelope = json.loads(encrypted_data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PuelError("This is not a valid .puel file.") from error

    expected_params = {"n": KDF_N, "r": KDF_R, "p": KDF_P}
    if (
        not isinstance(envelope, dict)
        or envelope.get("format") != "puel"
        or envelope.get("version") != PUEL_VERSION
        or envelope.get("cipher") != "AES-256-GCM"
        or envelope.get("kdf") != "scrypt"
        or envelope.get("kdf_params") != expected_params
    ):
        raise PuelError("Unsupported or malformed .puel format.")

    try:
        salt = base64.b64decode(envelope["salt"], altchars=b"-_", validate=True)
        nonce = base64.b64decode(envelope["nonce"], altchars=b"-_", validate=True)
        ciphertext = base64.b64decode(
            envelope["ciphertext"],
            altchars=b"-_",
            validate=True,
        )
    except (KeyError, binascii.Error, TypeError, ValueError) as error:
        raise PuelError("This .puel file has invalid encryption data.") from error

    if len(salt) != SALT_LENGTH or len(nonce) != NONCE_LENGTH:
        raise PuelError("This .puel file has invalid encryption data.")

    try:
        plaintext = AESGCM(_derive_key(passphrase, salt)).decrypt(
            nonce,
            ciphertext,
            ASSOCIATED_DATA,
        )
    except InvalidTag as error:
        raise PuelError("Wrong passphrase or modified .puel file.") from error

    try:
        document = json.loads(plaintext.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PuelError("Decrypted .puel content is invalid.") from error
    if not isinstance(document, dict):
        raise PuelError("Decrypted .puel content must be a JSON object.")
    return document


class PuelStore:
    def __init__(self, history_dir=DEFAULT_HISTORY_DIR):
        self.history_dir = Path(history_dir)

    def path_for(self, chat_id):
        try:
            canonical_id = str(uuid.UUID(str(chat_id)))
        except (ValueError, AttributeError) as error:
            raise PuelError("Invalid chat identifier.") from error
        return self.history_dir / f"{canonical_id}.puel"

    def save(self, document, passphrase):
        chat_id = document.get("chat_id")
        path = self.path_for(chat_id)
        encrypted_data = encrypt_document(document, passphrase)
        self.history_dir.mkdir(parents=True, exist_ok=True)

        file_descriptor, temporary_name = tempfile.mkstemp(
            prefix=".puel-",
            suffix=".tmp",
            dir=self.history_dir,
        )
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(file_descriptor, "wb") as temporary_file:
                temporary_file.write(encrypted_data)
            os.chmod(temporary_path, 0o600)
            os.replace(temporary_path, path)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()
        return path

    def load(self, chat_id, passphrase):
        path = self.path_for(chat_id)
        document = decrypt_document(path.read_bytes(), passphrase)
        if document.get("chat_id") != path.stem:
            raise PuelError("The chat identifier does not match the .puel file.")
        return document

    def list_chats(self, passphrase):
        if not self.history_dir.exists():
            return []
        chats = []
        for path in self.history_dir.glob("*.puel"):
            document = decrypt_document(path.read_bytes(), passphrase)
            if document.get("chat_id") != path.stem:
                raise PuelError(f"Chat identifier mismatch in {path.name}.")
            chats.append(document)
        return sorted(
            chats,
            key=lambda chat: chat.get("updated_at", ""),
            reverse=True,
        )
