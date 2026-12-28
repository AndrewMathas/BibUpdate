"""Citation-key selection forces only requested lookups, including with workers."""

import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import bibupdate as b


def article(key, title, kind="misc", mrnumber="111"):
    return ("@%s{%s,\n  author = {Smith, Jane},\n  title = {%s},\n"
            "  year = {2020},\n  mrnumber = {%s},\n  eprint = {old-id}\n}\n"
            % (kind, key, title, mrnumber))


class KeySelectionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.input = self.directory / "papers.bib"
        self.output = self.directory / "updated_papers.bib"
        self.first = article("First", "First selected paper")
        self.second = article("Second", "Second selected paper", mrnumber="222")
        self.untouched = ("@misc{Untouched,\n Author = {Smith, Jane},\n"
                          " Title = {A \\scr S paper},\n coden = {KEEP-ME}\n}\n")
        self.input.write_text(self.first + self.second + self.untouched)
        self.response = {"all": {"results": [{"bibTexFormat":
            self.first.replace("@misc", "@article").replace("{2020}", "{2024}")} ]}}

    def run_cli(self, *arguments, response=None, arxiv=None):
        with patch.object(b.sys, "argv", ["bibupdate", *map(str, arguments)]), \
             patch.object(b, "update_types", list(b.update_types)), \
             patch.object(b, "get_json", side_effect=response, return_value=self.response) as ams, \
             patch.object(b, "arxiv_search", return_value=arxiv or []) as ax, \
             contextlib.redirect_stdout(io.StringIO()) as output:
            b.main()
        return output.getvalue(), ams, ax

    def test_key_before_or_after_filename_forces_misc_with_existing_mrnumber(self):
        for arguments in [("-k", "First", self.input), (self.input, "-k", "First"),
                          ("--keys=First", self.input)]:
            with self.subTest(arguments=arguments):
                _, ams, _ = self.run_cli(*arguments)
                self.assertEqual(ams.call_count, 1)
                written = self.output.read_text()
                self.assertIn("@ARTICLE{First,", written)
                self.assertIn("year = {2024}", written)
                self.assertIn(self.second.strip(), written)
                self.assertIn(self.untouched.strip(), written)
                self.assertEqual(self.input.read_text(), self.first + self.second + self.untouched)

    def test_multiple_keys_repeated_flags_and_all_remain_restricted_with_threads(self):
        def response(url):
            if "First" in url:
                source = self.first
            else:
                source = self.second
            return {"all": {"results": [{"bibTexFormat": source.replace("@misc", "@article")}]}}
        for arguments in [("-k", "First", "Second", self.input),
                          (self.input, "-k", "First", "Second"),
                          ("-k", "First", self.input, "-k", "Second")]:
            for threads in ["1", "2"]:
                with self.subTest(arguments=arguments, threads=threads):
                    _, ams, _ = self.run_cli("--threads", threads, "--all", *arguments,
                                             response=response)
                    self.assertEqual(ams.call_count, 2)
                    self.assertIn(self.untouched.strip(), self.output.read_text())

    def test_check_selection_is_read_only_and_only_reports_requested_updates(self):
        log, ams, _ = self.run_cli("--check", "-k", "First", self.input)
        self.assertEqual(ams.call_count, 1)
        self.assertIn("[First]", log)
        self.assertNotIn("[Second]", log)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.input.read_text(), self.first + self.second + self.untouched)

    def test_arxiv_forces_selected_existing_eprint_only(self):
        _, ams, arxiv = self.run_cli("-x", self.input, "-k", "First",
                                     arxiv=[("2301.12345", "First selected paper")])
        self.assertEqual(ams.call_count, 1)
        arxiv.assert_called_once_with("First selected paper")
        self.assertIn("eprint = {2301.12345}", self.output.read_text())
        self.assertIn(self.second.strip(), self.output.read_text())

    def test_mref_and_mr_number_tools_respect_selection(self):
        def response(url):
            if "/freetools/mref?" in url:
                return {"paperId": 111}
            self.assertTrue(url.endswith("/111"))
            return {"bibTexFormat": self.first.replace("@misc", "@article")}
        for method, calls in [("-M", 1), ("-n", 2)]:
            with self.subTest(method=method):
                _, ams, _ = self.run_cli(method, "-k", "First", self.input, response=response)
                self.assertEqual(ams.call_count, calls)
                self.assertIn("@ARTICLE{First,", self.output.read_text())
                self.assertIn(self.second.strip(), self.output.read_text())

    def test_missing_keys_are_case_sensitive_warn_and_never_lookup_others(self):
        log, ams, _ = self.run_cli("-k", "first", "Absent", self.input)
        ams.assert_not_called()
        self.assertIn("Citation key 'first' not found", log)
        self.assertIn("Citation key 'Absent' not found", log)
        self.assertIn(self.first.strip(), self.output.read_text())

    def test_update_type_list_still_works_with_renamed_long_option(self):
        source = self.first.replace("  mrnumber = {111},\n", "")
        self.input.write_text(source)
        for arguments in [("-u", "misc", "unpublished", self.input),
                          (self.input, "--update", "misc", "unpublished")]:
            with self.subTest(arguments=arguments):
                _, ams, _ = self.run_cli(*arguments)
                self.assertEqual(ams.call_count, 1)

    def test_keys_can_end_at_separator_and_can_themselves_end_in_bib(self):
        for key, arguments in [
            ("First", ("-k", "First", "--", self.input)),
            ("First.bib", ("--keys=First.bib", self.input)),
        ]:
            with self.subTest(key=key):
                self.input.write_text(self.first.replace("{First,", "{%s," % key))
                _, ams, _ = self.run_cli(*arguments)
                self.assertEqual(ams.call_count, 1)

    def test_missing_key_values_and_conflicting_modes_fail_before_writing(self):
        for arguments in [("-k",), ("-k", self.input),
                          ("--list-papers", "-k", "First", self.input),
                          ("--deduplicate", "-k", "First", self.input),
                          ("--merge", "-k", "First", self.input)]:
            with self.subTest(arguments=arguments), \
                 contextlib.redirect_stderr(io.StringIO()), \
                 self.assertRaises(SystemExit):
                self.run_cli(*arguments)
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
