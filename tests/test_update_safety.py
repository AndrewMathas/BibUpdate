"""Updates must distinguish mathematical titles and survive interrupted writes."""

import contextlib
import io
import os
import signal
import subprocess
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bibupdate as b
from platform_support import create_symlink


FAYERS = """@misc{FayersSpeyer:colremoval,
 author = {Matthew Fayers and Liron Speyer},
 title = {Generalised column removal for graded homomorphisms between Specht modules},
 year = {2014},
 archiveprefix = {arXiv},
 eprint = {1404.4415}
}
"""
PUBLISHED = FAYERS.replace("@misc", "@article").replace("{2014}", "{2016}").replace(
    "\n}", ",\n journal = {J. Algebraic Combin.},\n mrnumber = {3533560}\n}")
TYPE_A = r"""@article{TypeA,
 author = {Ariki, Susumu and Lyle, Sin\'{e}ad and Speyer, Liron},
 title = {Schurian-finiteness of blocks of type {$A$} {Hecke} algebras},
 year = {2023},
 mrnumber = {4673430}
}
"""
TYPE_B = r"""@misc{TypeB,
 author = {Ariki, Susumu and Lyle, Sin\'{e}ad and Speyer, Liron and Wang, Qi},
 title = {Schurian-finiteness of blocks of type {$B$} {Hecke} algebras},
 year = {2025}
}
"""


class MatchingSafetyTests(unittest.TestCase):
    def setUp(self):
        self.options = SimpleNamespace(check=False, ignored_fields=[], log=io.StringIO())
        for patcher in [
            patch.object(b, "options", self.options, create=True),
            patch.object(b.bibup, "fix_fonts", b.replace_fonts, create=True),
            patch.object(b.bibup, "debug", lambda *args: None, create=True),
            patch.object(b.bibup, "warning", lambda *args: None, create=True),
            patch.object(b.bibup, "wrapped", lambda value: value, create=True),
        ]:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_published_match_changes_type_but_preserves_key_and_arxiv(self):
        entry = b.Bibtex(FAYERS)
        entry.update_entry([PUBLISHED])
        self.assertEqual(entry.pub_type, "article")
        self.assertTrue(str(entry).startswith("@ARTICLE{FayersSpeyer:colremoval,"))
        self.assertEqual(entry["eprint"], "1404.4415")
        self.assertEqual(entry["year"], "2016")
        self.assertTrue(entry.updated)

    def test_type_only_change_counts_as_update_and_check_is_read_only(self):
        for check in [False, True]:
            with self.subTest(check=check):
                self.options.check = check
                entry = b.Bibtex(FAYERS)
                entry.update_entry([FAYERS.replace("@misc", "@article")])
                self.assertEqual(entry.pub_type, "misc" if check else "article")
                if check:
                    self.assertEqual(entry.checked_pub_type, "article")
                    entry.report_update()
                    self.assertIn("FayersSpeyer:colremoval", self.options.log.getvalue())
                else:
                    self.assertTrue(entry.updated)

    def test_type_b_does_not_accept_type_a_from_ams_or_arxiv(self):
        entry = b.Bibtex(TYPE_B)
        before = str(entry)
        entry.update_entry([TYPE_A])
        self.assertEqual(str(entry), before)
        with patch.object(b, "arxiv_search", return_value=[("wrong-id", b.Bibtex(TYPE_A)["title"])]):
            self.options.all = False
            entry.arxiv()
        self.assertNotIn("eprint", entry)
        self.assertEqual(b.duplicate_groups([b.Bibtex(TYPE_A), entry])[1], [])

    def test_correct_mathematical_candidate_is_selected(self):
        entry = b.Bibtex(TYPE_B)
        correct = TYPE_B.replace("@misc", "@article")
        entry.update_entry([TYPE_A, correct])
        self.assertEqual(entry.pub_type, "article")
        self.assertNotIn("mrnumber", entry)

    def test_math_formatting_is_ignored_but_labels_numbers_and_signs_are_not(self):
        cases = [
            (r"Blocks of type {$A$} Hecke algebras", "Blocks of type A Hecke algebras", True),
            (r"Blocks of type {$A$} Hecke algebras", r"Blocks of type {$B$} Hecke algebras", False),
            (r"Representations of $G(r,1,n)$", r"Representations of $G(r,2,n)$", False),
            (r"Representations of $G(r,1,n)$", r"Representations of $G(r, 1, n)$", True),
            (r"Representations of $\\mathrm{GL}_n$", r"Representations of $\\mathrm{GL}_{n}$", True),
            (r"A theorem about $x+y$", r"A theorem about $x-y$", False),
            ("Schurian-finiteness of type A blocks", "Schurian-finiteness of type B blocks", False),
        ]
        for first, second, expected in cases:
            with self.subTest(first=first, second=second):
                self.assertEqual(b.titles_match(first, second), expected)


class AtomicOutputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.target = self.directory / "papers.bib"
        self.target.write_text(FAYERS)
        self.backup = Path(str(self.target) + ".bak")

    def run_cli(self, *flags, response=None):
        with patch.object(b.sys, "argv", ["bibupdate", *flags, str(self.target)]), \
             patch.object(b, "get_json", side_effect=response), \
             patch.object(b, "update_types", list(b.update_types)), \
             contextlib.redirect_stdout(io.StringIO()):
            b.main()

    def assert_no_staging_files(self):
        self.assertEqual(list(self.directory.glob(".bibupdate-*")), [])

    def test_interrupt_during_lookup_preserves_original_and_existing_backup(self):
        self.backup.write_text("Previous backup")
        def interrupt(url):
            self.assertEqual(self.target.read_text(), FAYERS)
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.run_cli("-o", "-u", "misc", response=interrupt)
        self.assertEqual(self.target.read_text(), FAYERS)
        self.assertEqual(self.backup.read_text(), "Previous backup")
        self.assert_no_staging_files()

    @unittest.skipUnless(os.name == "posix", "Requires POSIX SIGINT delivery")
    def test_real_sigint_during_cli_lookup_preserves_bibliography(self):
        script = """import os, signal, sys
import bibupdate as b
def interrupt(url):
    os.kill(os.getpid(), signal.SIGINT)
b.get_json = interrupt
sys.argv = ["bibupdate", "-o", "-u", "misc", sys.argv[1]]
b.main()
"""
        completed = subprocess.run(
            [sys.executable, "-B", "-c", script, str(self.target)],
            cwd=Path(b.__file__).resolve().parent, capture_output=True, text=True,
            timeout=10,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(self.target.read_text(), FAYERS)
        self.assertFalse(self.backup.exists())
        self.assert_no_staging_files()

    def test_successful_overwrite_backs_up_original_and_preserves_permissions(self):
        self.target.chmod(0o640)
        expected_mode = self.target.stat().st_mode & 0o777
        self.run_cli("-o", "-u", "misc", response=lambda url: {
            "all": {"results": [{"bibTexFormat": PUBLISHED}]}})
        self.assertIn("@ARTICLE{FayersSpeyer:colremoval,", self.target.read_text())
        self.assertEqual(self.backup.read_text(), FAYERS)
        self.assertEqual(self.target.stat().st_mode & 0o777, expected_mode)
        self.assert_no_staging_files()

    def test_interrupt_after_partial_output_and_other_errors_leave_existing_output_intact(self):
        options = SimpleNamespace(overwrite=False, outputfile=str(self.target))
        with patch.object(b, "options", options, create=True):
            for error in [KeyboardInterrupt, OSError]:
                with self.subTest(error=error), self.assertRaises(error):
                    with b.open_output() as output:
                        output.write("partial bibliography")
                        raise error()
                self.assertEqual(self.target.read_text(), FAYERS)
                self.assertFalse(self.backup.exists())
                self.assert_no_staging_files()

    def test_failed_replacement_preserves_original(self):
        options = SimpleNamespace(overwrite=False, outputfile=str(self.target))
        for operation in ["stage_file", "replace"]:
            owner = b if operation == "stage_file" else b.os
            with self.subTest(operation=operation), \
                 patch.object(b, "options", options, create=True), \
                 patch.object(owner, operation, side_effect=PermissionError("Denied")), \
                 self.assertRaises(PermissionError):
                with b.open_output() as output:
                    output.write("complete bibliography")
            self.assertEqual(self.target.read_text(), FAYERS)
            self.assert_no_staging_files()

    def test_output_symlink_is_preserved(self):
        link = self.directory / "linked.bib"
        create_symlink(self, link, self.target)
        options = SimpleNamespace(overwrite=False, outputfile=str(link))
        with patch.object(b, "options", options, create=True):
            with b.open_output() as output:
                output.write("complete bibliography")
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.target.read_text(), "complete bibliography")
        self.assertEqual(self.backup.read_text(), FAYERS)
        self.assert_no_staging_files()


if __name__ == "__main__":
    unittest.main()
