# Paite Khuak/Generative Machine Learning

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24862884.svg)](https://doi.org/10.5281/zenodo.24862884)

A small Paite-language chatbot with a command-line interface and a browser-based chat UI. Its default browser chatbot, **Paite Gen Z**, generates short replies with a smoothed trigram language model using the configured Paite corpus and current conversation.

**Live interface:** [Open Paite Khuak](https://paite-khuak.onrender.com). It runs on Render’s Free plan and may take 50 seconds or more to wake after inactivity. Google OAuth is currently in Testing, so only accounts added as test users can sign in; public access requires completing Google’s verification requirements.

The dataset is collected from participants in local communities and tribal communities, with ages ranging from 16 to 21, including Paite and Zou (Partial) communities.

The project name combines **Paite**, the name of the Paite people/community, and **Khuak**, meaning “brain” in Paite: together, “Paite brain.”

**Researcher:** John Neihguk
**Pen Name:** Puel

The chatbot also induces arbitrary word groups from the surrounding words in its conversation corpus. It starts without a built-in Paite word-to-tag dictionary or hand-written suffix rules. These groups are exploratory and are not validated Paite parts of speech. An optional Khuak layer can constrain generation to word continuations observed in the corpus; it is experimental and does not guarantee grammatical sentences.

## Structure

`paite_chatbot.py` contains tokenization, context-tag induction, n-gram model training, reply generation, and the command-line loop. `web_app.py` serves the local browser UI. The `mods/` directory contains versioned `.khuak` Python-source modules: one for corpus-based generation settings and one for question/quotation detection. The browser UI saves chats as encrypted `.puel` files outside the repository by default. The `data/` directory holds the existing plain-text training corpus, the append-only record of generated context tags from the CLI, and the unused database file.

## Features

- Interactive terminal chat loop
- Browser UI with the default Paite Gen Z chatbot, optional generation mods, and the 80s Mechanical theme
- Trigram reply generation with Kneser-Ney interpolation
- Automatic learning from user messages
- Corpus-driven word-context tags (not linguistically validated POS labels)
- Optional corpus-attested syntax constraints, enabled or disabled during a chat
- AES-GCM encrypted `.puel` chat history with local export and optional Google Drive sync
- Separate storage for chat sentences and tagged sentences
- Random fallback replies when no training data is available

## How It Works

1. The chatbot reads `data/sentences.txt` and tokenizes its lines as training sentences.
2. The user enters a sentence.
3. The sentence is appended to `data/sentences.txt`.
4. The script groups words with similar left and right contexts, creating generic labels such as `TAG_001` from the corpus rather than from a preset tag inventory.
5. The sentence and its `word/TAG` values are appended to `data/grammar_tags.txt`.
6. A trigram language model is trained from the saved sentences and samples up to seven next words, stopping at a sentence boundary when one is generated.
7. When Khuak constraints are on, each next word must continue a trigram found in the corpus. The language model scores the allowed continuations; generation stops if no observed continuation exists.
8. The reply is also saved to `data/sentences.txt`, allowing it to influence later replies.

## Requirements

- Python 3.10 or newer
- NLTK, Flask, `cryptography`, and Google API/OAuth libraries, installed from `requirement.txt`

Install dependencies in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirement.txt
```

NLTK's language-model module does not require downloading a tokenizer or language corpus; tokenization for this project is performed locally.

## Run the Chatbot

From the project directory:

```bash
python paite_chatbot.py
```

Example:

```text
You: Bang e na gen?
Bot: Bang e na gen?
You: hun bro
👋 Mangpha awleh!
```

Type `hun bro` to stop the chatbot.

While chatting, enter `khuak on` to enable the experimental corpus-based syntax constraints, or `khuak off` to return to unconstrained trigram generation. The constraints start off each time the program launches.

## Browser Chat UI

Install the requirements, then start the local web app:

```bash
python -m pip install -r requirement.txt
python web_app.py
```

Run these commands after activating `.venv`. If your shell's `python` command does not point to `.venv`, use `.venv/bin/python` for both commands instead. This ensures dependencies such as NLTK are installed into the same interpreter that runs the app.

Open [http://127.0.0.1:5000](http://127.0.0.1:5000). Local development binds to loopback only. On first run, create a passphrase of at least 12 characters. It is held in server memory only; use **Lock vault** to clear it sooner. If it is lost, encrypted chats cannot be recovered.

The start page selects **Paite Gen Z** as the default chatbot, lets you choose multiple generation mods and the available **80s Mechanical** chatbox theme, start chats, and browse local history. Import a `.puel` file from the history panel by providing its passphrase; the app re-encrypts the imported chat with the currently unlocked vault passphrase. Each chat can also be exported as a `.puel` file. New browser chats are not appended to the shared plaintext corpus; they use the configured corpus plus the current conversation in memory for generation.

### `.puel` Encryption and Google Drive

Chat content is encrypted before it is written to the default local history folder `~/.paite_khuak/history/` or uploaded. The `.puel` envelope uses Scrypt key derivation and AES-256-GCM authenticated encryption with a random salt and nonce. It does not use digit-to-letter substitution: that mapping is reversible obfuscation, not encryption. The app asks for the passphrase again on each launch and does not store it in the OS keychain or browser cookie.

Encrypted files are not cryptographically restricted to one executable: anyone with the passphrase and a compatible implementation can decrypt them. The file format is intended for this app's history and export/import workflow, not DRM.

Google Drive is optional. For local development, create a Google Cloud project, enable the Drive API, create a **Web application** OAuth client, and add this authorized redirect URI:

```text
http://127.0.0.1:5000/drive/callback
```

Save the downloaded client JSON outside the repository at `~/.config/paite-khuak/google_oauth_client.json`, or set `PAITE_GOOGLE_OAUTH_CLIENT` to its path. On hosted platforms, `PAITE_GOOGLE_OAUTH_CLIENT_JSON` can be set to the complete JSON value instead. Keep the client secret and OAuth tokens private. In production, app sign-in uses Google identity; connecting Drive is a separate consent step.

## Publishing the Web App on Render

GitHub stores the source and triggers deployments; Render runs the Flask server. GitHub Pages cannot host this Python app. The included [`render.yaml`](./render.yaml) uses Render's Free web-service plan, HTTPS proxy handling, and a generated Flask session secret. It deliberately has no persistent disk: Render Free uses an ephemeral filesystem and sleeps after 15 minutes without traffic. The service uses one Gunicorn worker because unlocked vault passphrases are held in process memory. See Render's [free service limits](https://render.com/docs/free); free hosting has cold starts, monthly usage limits, and no production availability guarantee. To avoid charges, do not upgrade the service or add paid storage/database resources; monitor usage in Render and expect suspension if free quotas are exhausted.

### Prepare the GitHub repository

1. Keep the repository **private** while setting up and testing. Public repositories can be copied; choose and add a license before making this project's source public.
2. The root `.gitignore` excludes virtual environments, generated corpora, local databases, `.puel` exports, OAuth client files, and OAuth tokens. The existing files in `data/` are intentionally not included. Review and obtain appropriate consent before publishing or deploying any collected language data, especially material from participants under 18.
3. Review `git status --short` and confirm no private data or credentials are staged. Push the reviewed source to GitHub; the GitHub Actions workflow runs the test suite on pushes and pull requests.

### Create the Render service

1. In Render, choose **New → Blueprint**, connect the private GitHub repository, and select the branch containing `render.yaml`.
2. After Render creates the service, note its HTTPS address, for example `https://your-service.onrender.com`.
3. Create or select a Google Cloud project, enable the **Google Drive API**, and configure the Google Auth Platform branding and audience. While testing, choose **External** and add each test account to the test-user list.
4. Create a **Web application** OAuth client. Add this exact redirect URI, replacing the host with the service URL from step 2:

   ```text
   https://your-service.onrender.com/drive/callback
   ```

   If using a custom domain, register that exact HTTPS callback instead. The OAuth redirect host must match the public app host.
5. In the Render service dashboard, open **Environment → Secret Files** and add `google_oauth_client.json` containing the downloaded OAuth client JSON. The Blueprint points `PAITE_GOOGLE_OAUTH_CLIENT` at `/etc/secrets/google_oauth_client.json`. Never put this JSON in GitHub or `render.yaml`.
6. To enable **Paite Gen Z** on Render, add a second Secret File named `paite_gen_z_sentences.txt` containing only de-identified, approved training sentences (one sentence per line). The Blueprint points `PAITE_GEN_Z_CORPUS_FILE` at `/etc/secrets/paite_gen_z_sentences.txt`. The chatbot uses this file to generate replies and may reproduce phrases from it; use it only when consent and data-use permissions cover a public hosted chatbot. Never commit the dataset to GitHub.
7. Deploy/redeploy the service. Users sign in with Google and must also authorize Google Drive before creating or unlocking a vault. They use a separate vault passphrase. New chats, imported chats, and updates are automatically synced as encrypted `.puel` files to that user's Drive. The service only keeps a temporary local cache and OAuth token; users reconnect Drive after a cold start or restart, then unlock with the same passphrase to restore their chats.

The Render Blueprint sets `PAITE_REQUIRE_GOOGLE_LOGIN=true` and `PAITE_REQUIRE_GOOGLE_DRIVE=true`, uses `/tmp/paite-khuak` only for disposable cache/token files, and generates `PAITE_KHUAK_WEB_SECRET`. The generated session secret and OAuth file are configured by Render, not committed to the repository. The Google OAuth app starts in testing mode; before allowing arbitrary Google accounts, follow Google's [OAuth verification and production-readiness requirements](https://developers.google.com/identity/protocols/oauth2/production-readiness/brand-verification). Depending on scopes and branding, Google may require verification.

The public app information pages are available at `/about`, `/privacy`, and `/terms`. In Google Auth Platform → Branding, use `https://paite-khuak.onrender.com/about` as the application home page, `https://paite-khuak.onrender.com/privacy` as the privacy policy, and `https://paite-khuak.onrender.com/terms` as the terms link. Publishing and verification are managed in Google Auth Platform → Audience and Verification centre; Google may require domain ownership verification and OAuth review before public access is enabled.

The local app reads `data/sentences.txt` by default. On Render, set the private Secret File described above; the app reads the path in `PAITE_GEN_Z_CORPUS_FILE`. The UI shows when a corpus file is unavailable, in which case the existing fallback replies are used. Do not add raw participant data to a public repository; use only data with appropriate consent and de-identification. Google Drive storage is subject to each user's available quota; if Drive sync fails, the UI warns that the chat is only in the temporary session and may be lost.

The vault passphrase stays in server memory and expires after 30 minutes without activity or a server restart. The server must have the passphrase to serve/decrypt that user's chat; `.puel` encryption protects stored files, but this is not zero-knowledge encryption against the hosting operator. Drive receives only encrypted `.puel` bytes. Other cloud providers are not implemented. Do not use this free hobby deployment for data requiring guaranteed availability or strict confidentiality from the app operator.

## Project Files

| File | Purpose |
| --- | --- |
| `paite_chatbot.py` | Main interactive chatbot implementation |
| `web_app.py` | Local browser application |
| `puel.py` | Encrypted `.puel` format and local history store |
| `cloud_storage.py` | Optional Google Drive OAuth and `.puel` sync |
| `render.yaml` | Free Render deployment with Google Drive-backed encrypted history |
| `.gitignore` | Excludes local datasets, credentials, and generated files |
| `.github/workflows/tests.yml` | Runs unit tests in GitHub Actions |
| `templates/` and `static/` | Browser UI templates and 80s Mechanical styling |
| `mods/sino_tibetan_brain.khuak` | Versioned module for experimental corpus-based generation settings |
| `mods/paite_punctuation.khuak` | Versioned punctuation detector for question and quotation vector features |
| `requirement.txt` | Runtime dependency list |
| `data/` | Local training data; ignored by Git and not included in deployments |

`data/sentences.txt` and `data/grammar_tags.txt` are created automatically if they do not exist. Every chat sentence and generated reply is appended to `data/sentences.txt`; tagged user sentences are appended to `data/grammar_tags.txt`.

## Learned Context Tags

The tag groups are induced from the words that occur immediately before and after each word in `data/sentences.txt`. The context vectors also include an `S:INTERROGATIVE` feature whenever a sentence contains `?` and an `S:QUOTED` feature for words inside straight single- or double-quoted text (including a comma before a double quote). These features are normalized and participate in the cosine-similarity weighting used to cluster words. Similar context profiles are clustered, and the resulting groups are named `TAG_001`, `TAG_002`, and so on. These numeric labels are arbitrary: they do not mean noun, verb, pronoun, or any other established Paite grammatical category. The grouping can change as the corpus grows. These punctuation features are cues, not a semantic question detector or grammar parser.

Example format:

```text
Bang e na gen?
bang/TAG_001 e/TAG_002 na/TAG_003 gen/TAG_004
```

This is unsupervised exploration, not a validated Paite POS tagger. Context-only clustering on the small sample corpus can produce unstable or linguistically inaccurate groups. Reliable grammatical labels require a representative Paite corpus and review by knowledgeable speakers or linguists. Existing contents of `data/grammar_tags.txt` are kept as historical output; the script does not use them to train new tags.

## Khuak Modules

The `.khuak` files in `mods/` use the **KHUAK/2** format: Python source modules marked with `KHUAK_FORMAT_VERSION = 2`, loaded explicitly by the chatbot. They are code modules rather than INI data files.

`mods/sino_tibetan_brain.khuak` records Paite's Sino-Tibetan / Tibeto-Burman / Kuki-Chin classification as metadata and configures the experimental `observed_trigrams` generation mode with a two-token context. The family classification does not itself specify Paite syntax. When enabled with `khuak on`, the chatbot builds allowed next-word transitions from consecutive three-word windows in `data/sentences.txt` (including sentence boundaries). The existing trigram model scores only those observed continuations. This is a local-corpus constraint, not a set of universal Sino-Tibetan grammar rules; the corpus also contains generated replies and is not fully human-validated.

`mods/paite_punctuation.khuak` detects any `?` as an interrogative punctuation cue and straight single- or double-quoted spans as quotation cues. A comma before the opening double quote is allowed. It supplies `S:INTERROGATIVE` and `S:QUOTED` features to the word-context vectors, which are normalized and compared by cosine similarity. These rules describe punctuation in this project's text; they are not claims about Paite syntax or a complete question/quotation parser.

## Research Basis

- N. Saratchandra Singh, *A Grammar of Paite* (Mittal Publications, 2006). The [CiNii Books record](https://ci.nii.ac.jp/ncid/BA78218390) identifies it as a Paite grammar and notes that it includes Paite words in Roman script. The full book was not available through the accessible online catalogue.
- Google Books indexes an “Interrogative” section of Singh's grammar at pp. 64 and 162–164, but the accessible preview does not expose that discussion. The project therefore does not infer a Paite question particle or word order from the index alone. [Google Books record](https://books.google.com/books?id=450Jzejep0AC)
- The [World Atlas of Language Structures entry for Paite](https://wals.info/languoid/lect/wals_code_pte) places Paite within the Sino-Tibetan / Tibeto-Burman / Kuki-Chin classification. [Glottolog's Paite record](https://glottolog.org/resource/languoid/id/pait1244) identifies its Glottocode as `pait1244`, and the [ISO 639-3 record](https://iso639-3.sil.org/code/pck) identifies `pck` as an active living language. These sources establish classification and identity, not sentence syntax.
- Helga So-Hartmann and David A. Peterson, “Valence-changing prefixes in South Central Tibeto-Burman (Kuki-Chin),” *Himalayan Linguistics* 22(1), 2023, [DOI](https://doi.org/10.5070/h922153869). This comparative Kuki-Chin research discusses prefix morphology; it is not a general Sino-Tibetan grammar template or a source of validated Paite interrogative rules.
- Zam Ngaih Cing, *A Descriptive Grammar of Tedim Chin* (2017), [Shodhganga record](https://shodhganga.inflibnet.ac.in/handle/10603/252276). Tedim Chin is relevant comparative Kuki-Chin research, but its grammar is not used as a substitute for Paite evidence.
- Omid Kashefi, “[Unsupervised Part-of-Speech Induction](https://arxiv.org/abs/1801.03564)” (2018 preprint). It discusses discovering word classes by clustering recurring contexts. This chatbot uses a much simpler context-profile clustering method; it does not reproduce or evaluate the paper's model.
- Ronald Cardenas, Ying Lin, Heng Ji, and Jonathan May, “[A Grounded Unsupervised Universal Part-of-Speech Tagger for Low-Resource Languages](https://aclanthology.org/N19-1252/)” (NAACL 2019). Its abstract emphasizes that practical induced clusters need grounding; this chatbot does not have Paite annotations or a grounding step, so its labels remain arbitrary.
- The [NLTK language-model documentation](https://www.nltk.org/api/nltk.lm.html) describes padded n-gram training and smoothing models, including Kneser-Ney interpolation, used here for reply generation.
- A [Stack Overflow discussion on clustering text with DBSCAN](https://stackoverflow.com/questions/58759604/cluster-string-based-on-dbscan) illustrates the practitioner workflow of vectorizing text before clustering. This is community advice, not a linguistic or peer-reviewed source; the project does not use DBSCAN.

The Paite grammar's bibliographic details and indexed topics were checked through CiNii and Google Books, but the relevant full text was not accessible. No authoritative Paite-specific quotation-mark convention was verified. The comparative Kuki-Chin article and Tedim Chin dissertation do not establish Paite punctuation or interrogative rules. Accordingly, the `.khuak` modules store the language classification as metadata and keep question/quotation detection as local text-punctuation features; sentence generation remains based on the observed corpus rather than universal Sino-Tibetan rules.

## Resetting the Learning Data

To start with empty training data, back up or delete the text data files:

```bash
rm data/sentences.txt data/grammar_tags.txt
python3 paite_chatbot.py
```

The chatbot recreates both files on the next run.

## Limitations

- Replies are generated statistically and do not guarantee grammatical or factually correct language.
- The trigram model still has a small and informal training corpus, so replies can be repetitive or ungrammatical.
- Khuak constraints only restrict generation to corpus-attested local word sequences; they cannot guarantee correct Paite grammar, including when enabled.
- The context clusters are exploratory, can change as new data is added, and are not validated grammatical categories.
- The browser app encrypts saved chats, but the existing training corpus and CLI data files remain plaintext and are excluded from Git by default.
- A forgotten `.puel` passphrase cannot be reset. Google OAuth credentials must be configured by the app owner; cloud connectivity has not been tested with a real Google account.

## License

This project’s source code is under the [Paite Khuak Non-Commercial Use License](LICENSE). Non-commercial use, modification, and redistribution are permitted under its terms. Commercial use requires advance written permission from the copyright holder.

This is a custom license, not a standard open-source license. It grants no patent rights; any patent permission must be obtained separately from the relevant patent holder. It applies only to project materials owned by the copyright holder, not the participant dataset, which is not included in this repository. Third-party dependencies remain under their respective licenses.
