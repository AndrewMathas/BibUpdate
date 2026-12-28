"""Unknown publication types are reported and retained without network lookups."""

import argparse
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bibupdate as b


UNKNOWN = """@OnLiNe{Web,
  title = {A web publication},
  author = {Smith, Jane},
  url = {https://example.invalid/}
}
"""


class PublicationTypeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.input = self.directory / "papers.bib"
        self.output = self.directory / "updated.bib"
        self.input.write_text("% Bibliography\n\n" + UNKNOWN)

    def run_cli(self, *arguments):
        with patch.object(b.sys, "argv", ["bibupdate", *map(str, arguments)]), \
             contextlib.redirect_stdout(io.StringIO()) as log, \
             patch.object(b, "get_json", side_effect=AssertionError("AMS lookup attempted")), \
             patch.object(b, "arxiv_search", side_effect=AssertionError("arXiv lookup attempted")):
            b.main()
        return log.getvalue()

    def test_warning_reports_type_key_and_line_in_normal_and_quiet_modes(self):
        original = self.input.read_text()
        for threads in ["1", "2"]:
            for flags in [(), ("--quiet",)]:
                with self.subTest(threads=threads, flags=flags):
                    log = self.run_cli("--threads", threads, "--all", "--arxiv",
                                       *flags, self.input, self.output)
                    self.assertEqual(log, "! Unrecognised publication type '@online' for 'Web' (line 3).\n")
                    self.assertIn("@ONLINE{Web,", self.output.read_text())
                    self.assertIn("https://example.invalid/", self.output.read_text())
                    self.assertEqual(self.input.read_text(), original)

    def test_repeated_quiet_suppresses_warning_but_retains_entry(self):
        self.assertEqual(self.run_cli("-qq", self.input, self.output), "")
        self.assertIn("@ONLINE{Web,", self.output.read_text())

    def test_check_and_duplicate_listing_warn_without_writing_output(self):
        for flag in ["--check", "--list-duplicates", "--list-papers", "--list-keys"]:
            with self.subTest(flag=flag):
                log = self.run_cli(flag, "--quiet", self.input, self.output)
                self.assertIn("Unrecognised publication type '@online'", log)
                self.assertFalse(self.output.exists())

    def test_duplicate_cleanup_warns_and_preserves_unknown_entry(self):
        original = self.input.read_text()
        for flag in ["--deduplicate", "--remove-duplicate-papers", "--rename-duplicate-keys"]:
            with self.subTest(flag=flag):
                log = self.run_cli(flag, "--quiet", self.input, self.output)
                self.assertIn("Unrecognised publication type '@online'", log)
                self.assertEqual(self.output.read_text(), original)

    def test_merge_warning_identifies_original_file_and_line(self):
        second = self.directory / "other.bib"
        second.write_text("% Other database\n" + UNKNOWN.replace("Web", "Another"))
        log = self.run_cli("--merge", "--quiet", self.input, second, "--output", self.output)
        flattened = "".join(log.split())
        self.assertEqual(log.count("Unrecognised publication type"), 2)
        self.assertIn("".join(("'Web' ('%s', line 3)" % self.input).split()), flattened)
        self.assertIn("".join(("'Another' ('%s', line 2)" % second).split()), flattened)
        self.assertTrue(all(len(line) <= 78 for line in log.splitlines()))
        self.assertIn("@OnLiNe{", self.output.read_text())

    def test_recognised_types_and_bibtex_directives_do_not_warn(self):
        source = ('@comment{Note, title={Comment}}\n'
                  '@string{journal = {Journal}}\n'
                  '@preamble{{Preamble}}\n')
        for index, kind in enumerate(b.bibtex_pub_types):
            source += ('@%s{Known%d,\n title = {Known paper %d},\n mrnumber = {}\n}\n'
                       % (kind.upper(), index, index))
        self.input.write_text(source)
        self.assertEqual(self.run_cli(self.input, self.output), "")


class UpdatableArgumentsTests(unittest.TestCase):
    def parse(self, *arguments):
        parser = argparse.ArgumentParser()
        parser.add_argument("files", nargs="*")
        parser.add_argument("-u", "--update", action="append", default=[],
                            type=str.lower, choices=b.bibtex_pub_types)
        parser.add_argument("-t", "--texfile", action="append", default=[])
        return parser.parse_intermixed_args(b.tex_file_arguments(list(arguments), parser))

    def test_types_before_or_after_bibliography_and_output(self):
        for arguments in [
            ("-u", "misc", "unpublished", "papers.bib", "updated.bib"),
            ("papers.bib", "-u", "misc", "unpublished", "updated.bib"),
            ("papers.bib", "updated.bib", "-u", "misc", "unpublished"),
            ("-u", "misc", "papers.bib", "-u", "unpublished", "updated.bib"),
            ("--update=MISC", "unpublished", "papers.bib", "updated.bib"),
            ("-u", "misc", "unpublished", "--", "papers.bib", "updated.bib"),
        ]:
            with self.subTest(arguments=arguments):
                options = self.parse(*arguments)
                self.assertEqual(options.update, ["misc", "unpublished"])
                self.assertEqual(options.files, ["papers.bib", "updated.bib"])

    def test_tex_lists_and_publication_types_can_be_combined(self):
        options = self.parse("-u", "misc", "-t", "chapter.tex", "papers.bib",
                             "--update", "unpublished")
        self.assertEqual(options.update, ["misc", "unpublished"])
        self.assertEqual(options.texfile, ["chapter.tex"])
        self.assertEqual(options.files, ["papers.bib"])

    def test_missing_and_invalid_types_are_rejected(self):
        for arguments in [("-u",), ("-u", "papers.bib"),
                          ("--update=bogus", "papers.bib")]:
            with self.subTest(arguments=arguments), \
                 contextlib.redirect_stderr(io.StringIO()), \
                 self.assertRaises(SystemExit):
                self.parse(*arguments)


if __name__ == "__main__":
    unittest.main()
