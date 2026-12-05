import math
import random
import re
from collections import Counter
from pathlib import Path
from types import ModuleType

from nltk.lm import KneserNeyInterpolated
from nltk.lm.preprocessing import padded_everygram_pipeline

PROJECT_DIR = Path(__file__).resolve().parent
DATA_DIR = PROJECT_DIR / "data"
MODS_DIR = PROJECT_DIR / "mods"
DATA_FILE = DATA_DIR / "sentences.txt"
TAGS_FILE = DATA_DIR / "grammar_tags.txt"
KHUAK_FILE = MODS_DIR / "sino_tibetan_brain.khuak"
PUNCTUATION_FILE = MODS_DIR / "paite_punctuation.khuak"
TAG_SIMILARITY_THRESHOLD = 0.35
NGRAM_ORDER = 3


def _load_khuak_module(module_name, file_path):
    module = ModuleType(module_name)
    module.__file__ = str(file_path)
    source = file_path.read_text(encoding="utf-8")
    exec(compile(source, str(file_path), "exec"), module.__dict__)
    if getattr(module, "KHUAK_FORMAT_VERSION", None) != 2:
        raise ValueError(f"Unsupported Khuak module format in {file_path}.")
    return module


PUNCTUATION_DETECTOR = _load_khuak_module(
    "paite_punctuation_detector",
    PUNCTUATION_FILE,
)
if not callable(getattr(PUNCTUATION_DETECTOR, "detect_punctuation_features", None)):
    raise ValueError(f"{PUNCTUATION_FILE} has no punctuation detector.")


def load_khuak_rules(file_path=KHUAK_FILE):
    rules = _load_khuak_module("sino_tibetan_brain", file_path)
    if getattr(rules, "GENERATION_MODE", None) != "observed_trigrams":
        raise ValueError("Unsupported .khuak syntax mode.")

    context_size = getattr(rules, "CONTEXT_SIZE", None)
    if context_size != NGRAM_ORDER - 1:
        raise ValueError(
            f".khuak context_size must be {NGRAM_ORDER - 1} for this language model."
        )
    return context_size


def tokenize(text):
    return re.findall(r"[^\W_]+(?:['’][^\W_]+)*", text.casefold(), flags=re.UNICODE)


def build_syntax_transitions(lines, context_size):
    transitions = {}
    for line in lines:
        words = tokenize(line)
        if not words:
            continue
        padded_words = ["<s>"] * context_size + words + ["</s>"]
        for index in range(context_size, len(padded_words)):
            context = tuple(padded_words[index - context_size:index])
            transitions.setdefault(context, set()).add(padded_words[index])
    return {
        context: tuple(sorted(next_words))
        for context, next_words in transitions.items()
    }


def build_context_profiles(lines):
    profiles = {}
    for line in lines:
        words = tokenize(line)
        is_interrogative, quoted_words = (
            PUNCTUATION_DETECTOR.detect_punctuation_features(line, tokenize)
        )
        for index, word in enumerate(words):
            profile = profiles.setdefault(word, Counter())
            left = words[index - 1] if index else "<BOS>"
            right = words[index + 1] if index + 1 < len(words) else "<EOS>"
            profile[f"L:{left}"] += 1
            profile[f"R:{right}"] += 1
            if is_interrogative:
                profile["S:INTERROGATIVE"] += 1
            if quoted_words[word]:
                profile["S:QUOTED"] += 1
                quoted_words[word] -= 1
    return profiles


def _normalized_profile(profile):
    total = sum(profile.values())
    return {feature: count / total for feature, count in profile.items()}


def _cosine_similarity(left, right):
    left_norm = math.sqrt(sum(value * value for value in left.values()))
    right_norm = math.sqrt(sum(value * value for value in right.values()))
    if not left_norm or not right_norm:
        return 0.0
    dot_product = sum(value * right.get(feature, 0.0) for feature, value in left.items())
    return dot_product / (left_norm * right_norm)


def induce_tags(lines, similarity_threshold=TAG_SIMILARITY_THRESHOLD):
    profiles = build_context_profiles(lines)
    if not profiles:
        return {}

    ordered_words = sorted(
        profiles,
        key=lambda word: (-sum(profiles[word].values()), word),
    )
    clusters = []
    word_tags = {}

    for word in ordered_words:
        profile = _normalized_profile(profiles[word])
        best_index = None
        best_similarity = 0.0

        for index, cluster in enumerate(clusters):
            similarity = _cosine_similarity(profile, cluster["centroid"])
            if similarity > best_similarity:
                best_index = index
                best_similarity = similarity

        if best_index is None or best_similarity < similarity_threshold:
            clusters.append({"centroid": profile.copy(), "size": 1})
            best_index = len(clusters) - 1
        else:
            cluster = clusters[best_index]
            size = cluster["size"]
            for feature, value in profile.items():
                previous = cluster["centroid"].get(feature, 0.0)
                cluster["centroid"][feature] = (previous * size + value) / (size + 1)
            cluster["size"] += 1

        word_tags[word] = f"TAG_{best_index + 1:03d}"

    return word_tags


def tag_sentence(sentence, word_tags):
    tagged_words = []
    for word in tokenize(sentence):
        if word not in word_tags:
            raise ValueError(
                f"No induced tag for {word!r}; include the sentence in the training corpus."
            )
        tagged_words.append((word, word_tags[word]))
    return tagged_words


def build_language_model(lines):
    sentences = []
    for line in lines:
        tokens = tokenize(line)
        if tokens:
            sentences.append(tokens)

    if not sentences:
        return None

    training_data, vocabulary = padded_everygram_pipeline(NGRAM_ORDER, sentences)
    model = KneserNeyInterpolated(NGRAM_ORDER)
    model.fit(training_data, vocabulary)
    return model


def generate(model, length=7, syntax_transitions=None):
    if model is None:
        return random.choice(
            ["Hmm.", "Ohh I see.", "Ka theih louh.", "Na bang?", "Gen lai dih."]
        )

    context = ["<s>"] * (NGRAM_ORDER - 1)
    reply = []
    for _ in range(length):
        current_context = tuple(context[-(NGRAM_ORDER - 1):])
        if syntax_transitions is None:
            next_word = model.generate(
                1,
                text_seed=current_context,
                random_seed=random.randrange(2**32),
            )
        else:
            candidates = syntax_transitions.get(current_context)
            if not candidates:
                break
            weights = [model.score(word, current_context) for word in candidates]
            next_word = (
                random.choices(candidates, weights=weights, k=1)[0]
                if any(weights)
                else random.choice(candidates)
            )
        if next_word in {"</s>", "<s>", "<UNK>"}:
            break
        reply.append(next_word)
        context.append(next_word)

    if not reply:
        return random.choice(
            ["Hmm.", "Ohh I see.", "Ka theih louh.", "Na bang?", "Gen lai dih."]
        )
    return " ".join(reply)


def ensure_data_files():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for file_path in (DATA_FILE, TAGS_FILE):
        with open(file_path, "a", encoding="utf-8"):
            pass


def main():
    ensure_data_files()
    context_size = load_khuak_rules()
    syntax_enabled = False
    print("Paite Chatbot by John Neihguk (pen name: Puel).")
    print("Type 'khuak on' or 'khuak off' to toggle experimental syntax constraints.")
    print("Type 'hun bro' to stop.\n")

    while True:
        user_input = input("You: ").strip()
        command = user_input.casefold()
        if command == "hun bro":
            print("👋 Mangpha awleh!")
            break
        if command == "khuak on":
            syntax_enabled = True
            print("Experimental Khuak syntax constraints enabled.")
            continue
        if command == "khuak off":
            syntax_enabled = False
            print("Khuak syntax constraints disabled.")
            continue

        with open(DATA_FILE, "a", encoding="utf-8") as data_file:
            data_file.write(user_input + "\n")

        with open(DATA_FILE, "r", encoding="utf-8") as data_file:
            all_lines = data_file.readlines()

        word_tags = induce_tags(all_lines)
        tags = tag_sentence(user_input, word_tags)
        with open(TAGS_FILE, "a", encoding="utf-8") as tags_file:
            tags_file.write(user_input + "\n")
            tags_file.write(" ".join(f"{word}/{tag}" for word, tag in tags) + "\n\n")

        syntax_transitions = (
            build_syntax_transitions(all_lines, context_size) if syntax_enabled else None
        )
        reply = generate(
            build_language_model(all_lines),
            syntax_transitions=syntax_transitions,
        )
        with open(DATA_FILE, "a", encoding="utf-8") as data_file:
            data_file.write(reply + "\n")

        print(f"Bot: {reply}")


if __name__ == "__main__":
    main()
