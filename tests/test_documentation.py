"""Protect handwritten manual text while regenerating documentation."""

import contextlib
import importlib.util
import io
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import bibupdate


spec = importlib.util.spec_from_file_location(
    "bibupdate_build", Path(__file__).resolve().parents[1] / "setup.py"
)
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)


class RegionTests(unittest.TestCase):
    def test_missing_duplicate_or_reversed_markers_are_rejected(self):
        for source in ["unmarked handwritten text", "END ... BEGIN", "BEGIN BEGIN END"]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                build.replace_region(source, "BEGIN", "END", "generated")

    def test_every_updating_option_is_in_the_builtin_documentation(self):
        with patch.object(bibupdate.sys, "argv", ["bibupdate", "--help"]), \
             contextlib.redirect_stdout(io.StringIO()) as output, \
             self.assertRaises(SystemExit):
            bibupdate.process_options()
        group = output.getvalue().split("Updating and checking:\n", 1)[1].split("\n\n", 1)[0]
        flags = set(re.findall(r"--[a-z][a-z-]*", group))
        self.assertIn("--keys", flags)
        self.assertIn("--update", flags)
        for flag in flags:
            with self.subTest(flag=flag):
                self.assertIn(flag, bibupdate.__doc__)

    def test_surrounding_manual_text_is_preserved_verbatim(self):
        source = "Title and custom style\nBEGIN\nold help\nEND\nHandwritten chapter\n"
        self.assertEqual(
            build.replace_region(source, "BEGIN", "END", "new help"),
            "Title and custom style\nBEGIN\nnew help\nEND\nHandwritten chapter\n",
        )


@unittest.skipUnless(shutil.which("pandoc"), "Pandoc is a build-only dependency")
class DocumentationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.manual = self.directory / "bibupdate.tex"
        self.template = (
            "Handwritten preamble\n" + build.PREAMBLE_BEGIN + "\nold packages\n"
            + build.PREAMBLE_END + "\nHandwritten introduction\n"
            + build.BODY_BEGIN + "\nold help\n" + build.BODY_END
            + "\nHandwritten bug report instructions\n"
            + build.LICENCE_BEGIN + "\nold licence\n" + build.LICENCE_END + "\n"
        )
        self.manual.write_text(self.template)

    def generate(self):
        with contextlib.redirect_stdout(io.StringIO()):
            build.build_documentation(self.directory, make_pdf=False)

    def test_type_and_key_options_are_in_readme_and_generated_manual(self):
        # Check authored text survives without depending on its editorial wording.
        heading = re.search(r"(?m)^#### `[^`\n]*--keys[^`\n]*`\n", bibupdate.__doc__)
        self.assertIsNotNone(heading)
        explanation = "The authored key selection explanation must survive generation."
        document = (bibupdate.__doc__[:heading.end()] + "\n" + explanation + "\n"
                    + bibupdate.__doc__[heading.end():])
        with patch.object(bibupdate, "__doc__", document):
            self.generate()
        for path in [self.directory / "README.md", self.manual]:
            with self.subTest(path=path.name):
                source = path.read_text()
                self.assertIn("--update", source)
                self.assertIn("--keys", source)
                self.assertIn(explanation, " ".join(source.split()))

    def test_new_parser_option_is_automatically_added_to_both_outputs(self):
        original_parser = bibupdate.build_parser
        def parser_with_new_option():
            parser = original_parser()
            parser.add_argument_group("Extra tools").add_argument(
                "--new-test-option", help="A newly added parser option")
            return parser
        with patch.object(bibupdate, "build_parser", side_effect=parser_with_new_option):
            self.generate()
            for path in [self.directory / "README.md", self.manual]:
                with self.subTest(path=path.name):
                    source = path.read_text()
                    self.assertIn("new-test-option", source)
                    self.assertIn("A newly added parser option", source)
            first = self.manual.read_bytes()
            self.generate()
            self.assertEqual(self.manual.read_bytes(), first)
        self.assertNotIn("new-test-option", bibupdate.__doc__)

    def test_sources_follow_builtin_help_and_preserve_handwritten_regions(self):
        self.generate()
        readme = (self.directory / "README.md").read_text()
        self.assertEqual(readme, build.readme_markdown())
        badges, _, body = readme.partition("\n\n")
        self.assertTrue(badges.startswith("[![Version]"))
        self.assertTrue(body.lstrip("\n").startswith("# bibupdate\n\n"))
        self.assertIn("https://img.shields.io/badge/version-", readme)
        self.assertIn("https://img.shields.io/ctan/v/bibupdate", readme)
        self.assertIn("python3.9%2B", readme)
        self.assertRegex(readme, r"\[GPL\]: https?://www\.gnu\.org/licenses/")
        self.assertNotIn("www.maths.usyd.edu.au/u/mathas/", readme)
        generated = self.manual.read_text()
        self.assertNotIn(r"\includegraphics", generated)
        self.assertNotIn("www.maths.usyd.edu.au/u/mathas/", generated)
        self.assertIn(r"\subsection*{", generated)
        self.assertNotIn(r"\section{", generated)
        self.assertNotIn(r"\subsection{", generated)
        self.assertNotIn(r"\tableofcontents", generated)
        self.assertNotIn("{Support}", generated)
        self.assertNotIn("{To do}", generated)
        self.assertNotIn("{Author}", generated)
        self.assertGreater(generated.index(r"\subsection*{Licence}"),
                           generated.index("Handwritten bug report instructions"))
        self.assertIn(r"\subsubsection*{", generated)
        # Removing the generated regions from both versions leaves identical text.
        for begin, end in build.GENERATED_REGIONS:
            generated = build.replace_region(generated, begin, end, "")
            self.template = build.replace_region(self.template, begin, end, "")
        self.assertEqual(generated, self.template)
        self.assertFalse((self.directory / "README.pdf").exists())
        self.assertFalse((self.directory / "README.tex").exists())
        self.assertFalse((self.directory / "bibupdate.pdf").exists())

    def test_rerunning_generation_is_idempotent_and_tracks_new_help(self):
        self.generate()
        first = self.manual.read_bytes()
        first_readme = (self.directory / "README.md").read_bytes()
        self.generate()
        self.assertEqual(self.manual.read_bytes(), first)
        self.assertEqual((self.directory / "README.md").read_bytes(), first_readme)
        with patch.object(bibupdate, "__doc__", "# Program\n\nNew help text.\n\n## Licence\n\nGPL.\n"):
            self.generate()
        self.assertIn("New help text", self.manual.read_text())
        self.assertNotIn("old help", self.manual.read_text())
        self.assertIn("Handwritten bug report instructions", self.manual.read_text())

    def test_option_descriptions_are_indented_without_indenting_other_sections(self):
        self.generate()
        generated = self.manual.read_text()
        begin = r"\begin{BibUpdateOptionDescription}"
        end = r"\end{BibUpdateOptionDescription}"
        groups = re.findall(r"\\subsubsection\*\{", generated)
        self.assertEqual(len(groups), len(re.findall(r"(?m)^### ", bibupdate.__doc__)))
        blocks = re.split(
            r"(?=\\(?:subsection|subsubsection|BibUpdateOptionHeading)\*)", generated
        )
        descriptions = [block for block in blocks if block.startswith(r"\BibUpdateOptionHeading*")]
        self.assertTrue(descriptions)
        self.assertEqual(len(descriptions), len(re.findall(r"(?m)^#### ", bibupdate.__doc__)))
        for block in blocks:
            if block.startswith(r"\BibUpdateOptionHeading*"):
                self.assertEqual(block.count(begin), 1)
                self.assertEqual(block.count(end), 1)
                self.assertTrue(block.rstrip().endswith(end))
            else:
                self.assertNotIn(begin, block)
                self.assertNotIn(end, block)

    def test_invalid_markers_leave_both_files_untouched(self):
        self.manual.write_text("Unmarked handwritten manual")
        readme = self.directory / "README.md"
        readme.write_text("Original README")
        with self.assertRaises(ValueError):
            self.generate()
        self.assertEqual(self.manual.read_text(), "Unmarked handwritten manual")
        self.assertEqual(readme.read_text(), "Original README")

    def test_pdf_build_targets_manual_and_propagates_compiler_failure(self):
        real_run = subprocess.run
        real_which = shutil.which
        def fail_compiler(command, **kwargs):
            if command[-1] == "bibupdate.tex":
                raise subprocess.CalledProcessError(1, command)
            return real_run(command, **kwargs)
        with patch.object(build.subprocess, "run", side_effect=fail_compiler) as run, \
             patch.object(build.shutil, "which", side_effect=lambda name:
                          "fixture-latexmk" if name == "latexmk" else real_which(name)), \
             contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(subprocess.CalledProcessError):
                build.build_documentation(self.directory)
        self.assertEqual(run.call_args[0][0][-1], "bibupdate.tex")
        self.assertEqual(run.call_args.kwargs["cwd"], self.directory)

    def test_missing_pandoc_leaves_sources_untouched(self):
        with patch.object(build.shutil, "which", return_value=None), \
             self.assertRaisesRegex(FileNotFoundError, "Pandoc"):
            self.generate()
        self.assertEqual(self.manual.read_text(), self.template)
        self.assertFalse((self.directory / "README.md").exists())

    def test_missing_licence_leaves_sources_untouched(self):
        with patch.object(bibupdate, "__doc__", "# Program\n\nNo licence.\n"), \
             self.assertRaisesRegex(ValueError, "Licence"):
            self.generate()
        self.assertEqual(self.manual.read_text(), self.template)
        self.assertFalse((self.directory / "README.md").exists())


if __name__ == "__main__":
    unittest.main()
