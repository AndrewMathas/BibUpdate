"""Keep short help, long help and generated documentation in step."""

import argparse
import contextlib
import io
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

import bibupdate as b


DOCUMENT = """# Program

## Options by task:

An obsolete option overview.

As described below, preserve this introduction.

## Options and defaults

### Examples

#### `-e, --existing`

A detailed explanation with examples that must survive rebuilding.

## Licence

Keep this licence.
"""


class AutomaticHelpTests(unittest.TestCase):
    def parser(self):
        parser = argparse.ArgumentParser(add_help=False)
        group = parser.add_argument_group("Examples")
        group.add_argument("-e", "--existing", action="store_true", help="Brief existing help")
        group.add_argument("--new-option", metavar="VALUE", help="New option help")
        group.add_argument("--secret", help=argparse.SUPPRESS)
        return parser

    def test_new_option_gets_summary_and_detailed_fallback_in_its_group(self):
        document = b.long_help(DOCUMENT, self.parser())
        summary, details = document.split("## Options and defaults", 1)
        self.assertIn("--new-option VALUE", summary)
        self.assertIn("New option help", summary)
        self.assertIn("#### `--new-option VALUE`\n\nNew option help", details)
        self.assertLess(details.index("--new-option"), details.index("## Licence"))
        self.assertNotIn("--secret", document)
        self.assertNotIn("obsolete", document)
        self.assertIn("preserve this introduction", document)

    def test_authored_explanations_are_preserved_without_duplicate_sections(self):
        document = b.long_help(DOCUMENT, self.parser())
        self.assertIn("A detailed explanation with examples that must survive rebuilding.", document)
        self.assertEqual(document.count("#### `-e, --existing`"), 1)
        self.assertNotIn("#### `-e, --existing`\n\nBrief existing help", document)
        self.assertEqual(b.long_help(document, self.parser()), document)

    def test_missing_groups_are_created_before_the_licence(self):
        parser = self.parser()
        parser.add_argument_group("Other tasks").add_argument("--another", help="Another task")
        document = b.long_help(DOCUMENT, parser)
        self.assertIn("### Other tasks\n\n#### `--another ANOTHER`\n\nAnother task", document)
        self.assertLess(document.rindex("### Other tasks"), document.index("## Licence"))

    def test_mention_in_another_explanation_does_not_count_as_documentation(self):
        source = DOCUMENT.replace("A detailed explanation", "Try --new-option. A detailed explanation")
        document = b.long_help(source, self.parser())
        self.assertIn("#### `--new-option VALUE`", document)

    def test_all_public_parser_actions_have_detailed_option_headings(self):
        headings = "\n".join(re.findall(r"(?m)^#### .+$", b.long_help()))
        flags = set(re.findall(r"(?<![\w-])--?[A-Za-z][A-Za-z0-9-]*", headings))
        for _, actions in b.option_groups(b.build_parser()):
            for action in actions:
                with self.subTest(flags=action.option_strings):
                    self.assertTrue(flags.intersection(action.option_strings))

    def test_tex_list_metavar_is_not_duplicated(self):
        labels = [b.option_label(action) for _, actions in b.option_groups(b.build_parser())
                  for action in actions if "--texfile" in action.option_strings]
        self.assertEqual(labels, ["-t, --texfile FILE.tex [FILE.tex ...]"])

    def test_short_and_long_cli_help_need_no_input_file(self):
        for flag in ["-h", "--help", "-hh", "-H", "--Help"]:
            with self.subTest(flag=flag):
                result = subprocess.run([sys.executable, "-B", b.__file__, flag],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("--keys", result.stdout)
                self.assertEqual("## Options and defaults" in result.stdout,
                                 flag in ("-hh", "-H", "--Help"))
                self.assertNotIn("[BibTeX]:", result.stdout)


if __name__ == "__main__":
    unittest.main()
