import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path

from puel import PuelError, PuelStore, decrypt_document, encrypt_document

PASSPHRASE = "a strong test passphrase"


class PuelEncryptionTests(unittest.TestCase):
    def test_encrypted_document_round_trips_without_plaintext(self):
        document = {"chat_id": str(uuid.uuid4()), "message": "Paite history"}

        encrypted = encrypt_document(document, PASSPHRASE)

        self.assertNotIn(b"Paite history", encrypted)
        self.assertEqual(decrypt_document(encrypted, PASSPHRASE), document)

    def test_wrong_passphrase_and_modified_ciphertext_are_rejected(self):
        encrypted = encrypt_document({"message": "private"}, PASSPHRASE)
        with self.assertRaises(PuelError):
            decrypt_document(encrypted, "a different passphrase")

        envelope = json.loads(encrypted)
        envelope["ciphertext"] = envelope["ciphertext"][:-2] + "AA"
        with self.assertRaises(PuelError):
            decrypt_document(json.dumps(envelope).encode(), PASSPHRASE)

    def test_short_passphrases_are_rejected(self):
        with self.assertRaises(PuelError):
            encrypt_document({"message": "private"}, "too short")

    def test_store_saves_only_encrypted_history_and_lists_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = PuelStore(Path(temp_dir) / "history")
            document = {
                "chat_id": str(uuid.uuid4()),
                "title": "Private conversation",
                "updated_at": "2026-12-05T00:00:00+00:00",
            }

            path = store.save(document, PASSPHRASE)

            self.assertEqual(path.suffix, ".puel")
            self.assertNotIn(b"Private conversation", path.read_bytes())
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            self.assertEqual(store.load(document["chat_id"], PASSPHRASE), document)
            self.assertEqual(store.list_chats(PASSPHRASE), [document])


if __name__ == "__main__":
    unittest.main()
