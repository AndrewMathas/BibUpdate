"""Data preservation, mathematical matching, path aliases and transactional saves."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import bibupdate as b
from platform_support import create_symlink


def paper(key, title='A sample publication', **fields):
    values = dict(title=title, author='Smith, Jane', mrnumber='')
    values.update(fields)
    return '@article{' + key + ',\n' + ''.join('  %s = {%s},\n' % pair for pair in values.items()) + '}\n'


class AuditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.input = self.directory / 'papers.bib'
        self.output = self.directory / 'updated.bib'
        self.input.write_text(paper('First'))

    def run_cli(self, *arguments, response=None):
        with patch.object(b.sys, 'argv', ['bibupdate', *map(str, arguments)]), \
             patch.object(b, 'get_json', return_value=response or {}), \
             patch.object(b, 'arxiv_search', return_value=[]), \
             contextlib.redirect_stdout(io.StringIO()) as log, \
             contextlib.redirect_stderr(io.StringIO()):
            try:
                b.main()
            finally:
                stream = getattr(getattr(b, 'options', None), 'log', None)
                if stream is not None and stream is not log and not stream.closed:
                    stream.close()
        return log.getvalue()

    def test_update_preserves_parentheses_quotes_macros_comments_at_signs_and_crlf(self):
        source = ('% Header\r\n@string{abbr="Journal"}\r\n'
                  '@article (Key,\r\n title = "A paper about x = y",\r\n'
                  ' author = "Smith, Jane",\r\n journal = abbr,\r\n'
                  ' note = {Contact a@example.invalid},\r\n'
                  ' custom-field = abbr # " supplement",\r\n mrnumber = {},\r\n)\r\n'
                  '% Between entries\r\n@preamble{"Keep me"}\r\n'
                  '@comment{A comment with @ signs}\r\n% Tail\r\n')
        self.input.write_bytes(source.encode())
        self.run_cli(self.input, self.output)
        self.assertEqual(self.output.read_bytes(), source.replace('@article', '@ARTICLE').encode())
        parsed = next(b.source_entries(self.output.read_text()))
        self.assertEqual(parsed['author'], 'Smith, Jane')
        self.assertEqual(parsed['note'], 'Contact a@example.invalid')
        self.assertIn('custom-field', parsed.field_sources)

    def test_update_edits_literals_but_preserves_other_source_and_macro_expressions(self):
        source = ('@string{abbr="Journal"}\n@article(Key,\n title="A sample publication",\n'
                  ' author="Smith, Jane",\n year=2020,\n note=abbr # " extra",\n'
                  ' coden={REMOVE}\n)\n% trailing comment\n')
        published = paper('MR123', year='2024', journal='New journal', doi='10.1234/example')
        self.input.write_text(source)
        self.run_cli(self.input, self.output, response={'all': {'results': [{'bibTexFormat': published}]}})
        output = self.output.read_text()
        parsed = next(b.source_entries(output))
        self.assertEqual(parsed['year'], '2024')
        self.assertEqual(parsed['doi'], '10.1234/example')
        self.assertEqual(parsed.cite_key, 'Key')
        self.assertNotIn('coden', parsed.field_sources)
        self.assertIn('note=abbr # " extra"', output)
        self.assertIn('@string{abbr="Journal"}', output)
        self.assertTrue(output.endswith('% trailing comment\n'))

    def test_malformed_sources_leave_existing_output_and_backup_unchanged(self):
        for source in ['@article{Bad, title={Unclosed}',
                       '@article{Bad, title={First}\n author={Smith, Jane}}']:
            with self.subTest(source=source):
                self.input.write_text(source)
                self.output.write_text('Old output')
                backup = Path(str(self.output) + '.bak')
                backup.write_text('Old backup')
                with self.assertRaises(SystemExit):
                    self.run_cli(self.input, self.output)
                self.assertEqual(self.output.read_text(), 'Old output')
                self.assertEqual(backup.read_text(), 'Old backup')
                self.assertFalse(list(self.directory.glob('.bibupdate-*')))

    def test_duplicate_math_signs_and_conflicting_identifiers_are_not_removed(self):
        cases = [
            (paper('One', 'A theorem about $x+y$'), paper('Two', 'A theorem about $x-y$')),
            (paper('One', doi='10.1234/one'), paper('Two', doi='10.1234/two')),
            (paper('One', mrnumber='1'), paper('Two', mrnumber='2')),
        ]
        for first, second in cases:
            with self.subTest(first=first, second=second):
                self.input.write_text(first + second)
                self.run_cli('--deduplicate', self.input, self.output)
                self.assertEqual([e.cite_key for e in b.source_entries(self.output.read_text())], ['One', 'Two'])

    def test_identifier_free_entry_cannot_bridge_conflicting_duplicate_groups(self):
        source = (paper('One', doi='10.1234/one')
                  + paper('Bridge') + paper('Two', doi='10.1234/two'))
        self.input.write_text(source)
        self.run_cli('--deduplicate', self.input, self.output)
        self.assertEqual([e.cite_key for e in b.source_entries(self.output.read_text())], ['One', 'Two'])

    def test_math_matching_preserves_operators_when_only_one_title_has_delimiters(self):
        for sign in ['+', '-', '=', '<', '>']:
            first = 'A lengthy theorem about $x%sy$ and its applications' % sign
            same = 'A lengthy theorem about x%sy and its applications' % sign
            self.assertTrue(b.titles_match(first, same))
            for other in ['+', '-', '=', '<', '>']:
                if sign != other:
                    self.assertFalse(b.titles_match(first, same.replace('x%sy' % sign, 'x%sy' % other)))
                    self.assertFalse(b.titles_match(same.replace('x%sy' % sign, 'x%sy' % other), first))

    def test_log_aliases_are_rejected_without_touching_inputs_outputs_or_backups(self):
        second = self.directory / 'second.bib'
        second.write_text(paper('Second'))
        tex = self.directory / 'paper.tex'
        tex.write_text(r'\cite{First}')
        self.output.write_text('Old output')
        backup = Path(str(self.output) + '.bak')
        backup.write_text('Old backup')
        files = [self.input, second, tex, self.output, backup]
        before = {path: path.read_bytes() for path in files}
        for protected in files:
            for kind in ['direct', 'symlink', 'hardlink']:
                with self.subTest(path=protected, kind=kind):
                    alias = self.directory / ('log-' + kind)
                    if alias.exists() or alias.is_symlink():
                        alias.unlink()
                    if kind == 'symlink':
                        create_symlink(self, alias, protected)
                    elif kind == 'hardlink':
                        os.link(protected, alias)
                    else:
                        alias = protected
                    with self.assertRaises(SystemExit):
                        self.run_cli('--merge', self.input, second, '-t', tex,
                                     '--output', self.output, '--log', alias)
                    self.assertEqual({path: path.read_bytes() for path in files}, before)

    def test_parse_errors_and_missing_inputs_do_not_truncate_logs(self):
        log = self.directory / 'run.log'
        log.write_text('Previous log')
        for arguments in [('--log', log, '--invalid', self.input),
                          ('--log', log, self.directory / 'missing.bib')]:
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit):
                self.run_cli(*arguments)
            self.assertEqual(log.read_text(), 'Previous log')

    def test_resolved_merge_backup_cannot_overwrite_an_input(self):
        actual = self.directory / 'actual.bib'
        actual.write_text('Old output')
        actual_backup = Path(str(actual) + '.bak')
        actual_backup.write_text(paper('Second'))
        second = self.directory / 'second.bib'
        create_symlink(self, second, actual_backup)
        linked = self.directory / 'linked.bib'
        create_symlink(self, linked, actual)
        with self.assertRaises(SystemExit):
            self.run_cli('--merge', self.input, second, '--output', linked)
        self.assertEqual(actual.read_text(), 'Old output')
        self.assertEqual(actual_backup.read_text(), paper('Second'))

    def test_hard_linked_merge_inputs_are_rejected(self):
        other = self.directory / 'other.bib'
        os.link(self.input, other)
        with self.assertRaises(SystemExit):
            self.run_cli('--merge', self.input, other, '--output', self.output)
        self.assertFalse(self.output.exists())

    def test_tex_files_cannot_alias_bibliography_backup_by_hardlink(self):
        self.output.write_text('Old output')
        backup = Path(str(self.output) + '.bak')
        backup.write_text('Old backup')
        tex = self.directory / 'paper.tex'
        os.link(backup, tex)
        with self.assertRaises(SystemExit):
            self.run_cli('--deduplicate', self.input, '--output', self.output, '-t', tex)
        self.assertEqual(tex.read_text(), 'Old backup')

    def test_transaction_rolls_back_every_output_and_backup_on_publish_failure(self):
        self.input.write_text(paper('First') + paper('Alias'))
        texfiles = [self.directory / 'first.tex', self.directory / 'second.tex']
        for path in texfiles:
            path.write_text(r'\cite{Alias}')
        for existing_output in [False, True]:
            for error in [PermissionError, KeyboardInterrupt]:
                with self.subTest(existing_output=existing_output, error=error):
                    if self.output.exists():
                        self.output.unlink()
                    if existing_output:
                        self.output.write_text('Old bibliography')
                    backups = [Path(str(path) + '.bak') for path in [self.output, *texfiles]]
                    for path in texfiles:
                        path.write_text(r'\cite{Alias}')
                    for path in backups:
                        path.write_text('Previous backup')
                    paths = [self.input, self.output, *texfiles, *backups]
                    before = {path: path.read_bytes() if path.exists() else None for path in paths}
                    replace = b.os.replace
                    def fail_second_tex(source, destination):
                        if os.path.realpath(destination) == os.path.realpath(texfiles[1]):
                            raise error('Injected failure')
                        return replace(source, destination)
                    with patch.object(b.os, 'replace', side_effect=fail_second_tex):
                        if error is KeyboardInterrupt:
                            with self.assertRaises(KeyboardInterrupt):
                                self.run_cli('--deduplicate', self.input, '--output', self.output, '-t', *texfiles)
                        else:
                            with self.assertRaises(SystemExit):
                                self.run_cli('--deduplicate', self.input, '--output', self.output, '-t', *texfiles)
                    self.assertEqual({path: path.read_bytes() if path.exists() else None for path in paths}, before)
                    self.assertFalse(list(self.directory.glob('.bibupdate-*')))

    def test_failure_at_every_publication_step_restores_previous_files(self):
        self.input.write_text(paper('First') + paper('Alias'))
        texfiles = [self.directory / 'first.tex', self.directory / 'second.tex']
        paths = [self.output, *texfiles]
        backups = [Path(str(path) + '.bak') for path in paths]
        for failing_step in range(1, 7):
            for path in paths:
                path.write_text('Old bibliography' if path == self.output else r'\cite{Alias}')
            for path in backups:
                path.write_text('Older backup')
            before = {path: path.read_bytes() for path in paths + backups}
            replace = b.os.replace
            calls = []
            def fail_once(source, destination):
                calls.append(destination)
                if len(calls) == failing_step:
                    raise PermissionError('Injected replacement failure')
                return replace(source, destination)
            with self.subTest(step=failing_step), \
                 patch.object(b.os, 'replace', side_effect=fail_once), self.assertRaises(SystemExit):
                self.run_cli('--deduplicate', self.input, '--output', self.output, '-t', *texfiles)
            self.assertEqual({path: path.read_bytes() for path in paths + backups}, before)
            self.assertFalse(list(self.directory.glob('.bibupdate-*')))

    def test_new_tex_backups_are_removed_when_publication_rolls_back(self):
        self.input.write_text(paper('First') + paper('Alias'))
        tex = self.directory / 'paper.tex'
        tex.write_text(r'\cite{Alias}')
        replace = b.os.replace
        def fail_tex(source, destination):
            if os.path.realpath(destination) == os.path.realpath(tex):
                raise PermissionError('Injected failure')
            return replace(source, destination)
        with patch.object(b.os, 'replace', side_effect=fail_tex), self.assertRaises(SystemExit):
            self.run_cli('--deduplicate', self.input, '--output', self.output, '-t', tex)
        self.assertFalse(self.output.exists())
        self.assertFalse(Path(str(tex) + '.bak').exists())
        self.assertEqual(tex.read_text(), r'\cite{Alias}')
        self.assertFalse(list(self.directory.glob('.bibupdate-*')))

    def test_failed_bibliography_replace_restores_an_existing_backup_symlink(self):
        old = self.directory / 'previous.txt'
        old.write_text('Older backup content')
        self.output.write_text('Old output')
        backup = Path(str(self.output) + '.bak')
        create_symlink(self, backup, old)
        replace = b.os.replace
        def fail_output(source, destination):
            if os.path.realpath(destination) == os.path.realpath(self.output):
                raise PermissionError('Injected failure')
            return replace(source, destination)
        with patch.object(b.os, 'replace', side_effect=fail_output), self.assertRaises(PermissionError):
            with patch.object(b, 'options', SimpleNamespace(overwrite=False, outputfile=str(self.output))):
                with b.open_output() as stream:
                    stream.write('New output')
        self.assertTrue(backup.is_symlink())
        self.assertEqual(backup.read_text(), 'Older backup content')
        self.assertEqual(self.output.read_text(), 'Old output')


if __name__ == '__main__':
    unittest.main()
