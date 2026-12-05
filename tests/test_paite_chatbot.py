import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import paite_chatbot


class LanguageModelTests(unittest.TestCase):
    def test_data_files_are_created_inside_data_directory(self):
        with TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir) / "data"
            data_file = data_dir / "sentences.txt"
            tags_file = data_dir / "grammar_tags.txt"
            with patch.multiple(
                paite_chatbot,
                DATA_DIR=data_dir,
                DATA_FILE=data_file,
                TAGS_FILE=tags_file,
            ):
                paite_chatbot.ensure_data_files()

            self.assertTrue(data_file.is_file())
            self.assertTrue(tags_file.is_file())

    def test_empty_corpus_uses_fallback_reply(self):
        self.assertIsNone(paite_chatbot.build_language_model([]))
        self.assertTrue(paite_chatbot.generate(None))

    def test_trigram_model_generates_up_to_requested_word_limit(self):
        model = paite_chatbot.build_language_model(
            ["mi ka pai", "nang ka pai", "mi ann ne", "nang ann ne"]
        )

        reply = paite_chatbot.generate(model, length=3)
        tokens = paite_chatbot.tokenize(reply)

        self.assertGreater(len(tokens), 0)
        self.assertLessEqual(len(tokens), 3)
        self.assertNotIn("<s>", reply)
        self.assertNotIn("</s>", reply)

    def test_generation_keeps_the_complete_sampled_token(self):
        model = Mock()
        model.generate.return_value = "nangle"

        self.assertEqual(paite_chatbot.generate(model, length=1), "nangle")

    def test_question_marks_add_an_interrogative_vector_feature(self):
        profiles = paite_chatbot.build_context_profiles(["ka pai?"])

        self.assertEqual(profiles["ka"]["S:INTERROGATIVE"], 1)
        self.assertEqual(profiles["pai"]["S:INTERROGATIVE"], 1)
        self.assertIn("S:INTERROGATIVE", paite_chatbot._normalized_profile(profiles["ka"]))

    def test_quoted_text_adds_a_quotation_vector_feature(self):
        for sentence in ['"hello"', ',"hello"', "'hello'"]:
            with self.subTest(sentence=sentence):
                profiles = paite_chatbot.build_context_profiles([sentence])
                self.assertEqual(profiles["hello"]["S:QUOTED"], 1)

    def test_contractions_are_not_detected_as_quoted_text(self):
        profiles = paite_chatbot.build_context_profiles(["don't stop"])

        self.assertNotIn("S:QUOTED", profiles["don't"])

    def test_khuak_generation_uses_only_observed_context_transitions(self):
        transitions = paite_chatbot.build_syntax_transitions(["mi ka pai"], 2)
        model = Mock()
        model.score.return_value = 1.0

        self.assertEqual(
            paite_chatbot.generate(model, syntax_transitions=transitions),
            "mi ka pai",
        )
        self.assertEqual(model.score.call_count, 4)

    def test_khuak_constraints_generate_a_corpus_attested_sentence(self):
        corpus = ["mi ka pai", "nang ka pai"]
        model = paite_chatbot.build_language_model(corpus)
        transitions = paite_chatbot.build_syntax_transitions(corpus, 2)

        self.assertIn(
            paite_chatbot.generate(model, syntax_transitions=transitions),
            corpus,
        )

    def test_khuak_rules_load_and_runtime_commands_toggle_constraints(self):
        self.assertEqual(paite_chatbot.load_khuak_rules(), 2)
        with TemporaryDirectory() as temp_dir:
            data_file = Path(temp_dir) / "sentences.txt"
            tags_file = Path(temp_dir) / "grammar_tags.txt"
            generate_mock = Mock(return_value="reply")
            data_file.touch()
            with patch(
                "builtins.input",
                side_effect=[
                    "khuak on",
                    "hello",
                    "khuak off",
                    "hello",
                    "hun bro",
                ],
            ):
                with patch.multiple(
                    paite_chatbot,
                    ensure_data_files=Mock(),
                    load_khuak_rules=Mock(return_value=2),
                    induce_tags=Mock(return_value={}),
                    tag_sentence=Mock(return_value=[]),
                    build_language_model=Mock(return_value=object()),
                    generate=generate_mock,
                    DATA_FILE=data_file,
                    TAGS_FILE=tags_file,
                ):
                    with patch("builtins.print") as print_mock:
                        paite_chatbot.main()

            generated_calls = generate_mock.call_args_list
            self.assertIsNotNone(generated_calls[0].kwargs["syntax_transitions"])
            self.assertIsNone(generated_calls[1].kwargs["syntax_transitions"])

        printed_messages = [call.args[0] for call in print_mock.call_args_list]
        self.assertIn("Experimental Khuak syntax constraints enabled.", printed_messages)
        self.assertIn("Khuak syntax constraints disabled.", printed_messages)


if __name__ == "__main__":
    unittest.main()
