# Copyright © 2023-2026 swiftycode

# This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
# This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
# You should have received a copy of the GNU General Public License along with this program. If not, see <https://www.gnu.org/licenses/>.

import os
import sys
import shutil
sys.path=[f"{os.path.dirname(__file__)}/../src"]+sys.path
from clitheme import _generator, _globalvar
from clitheme._generator import db_interface
from clitheme.exec import _substrules_processor
import unittest

def _make_file(substrules: str) -> str:
    return "{header}\n    name test\n{/header}\n{substrules}\n"+substrules+"\n{/substrules}\n"

class TestRegressions(unittest.TestCase):
    def setUp(self):
        self.paths=[]
        os.environ["LANG"]="en_US.UTF-8"
        os.environ.pop("LANGUAGE", None); os.environ.pop("LC_ALL", None)
    def tearDown(self):
        db_interface.close_db()
        for path in self.paths: shutil.rmtree(path, ignore_errors=True)
    def generate(self, content: str):
        result=_generator.generate_data_hierarchy(content)
        self.paths.append(result.dir_path)
        return result

    def test_normalcmdmatch_option(self):
        # "normalcmdmatch" must not be treated as "no"+"rmalcmdmatch"
        result=self.generate(_make_file(
            "(set_options) linebounds\n"
            "<filter_cmd> |ls| normalcmdmatch\n"
            "[subst_string] a\n    default: b\n[/subst_string]\n"
            "[filter_cmds]\n    ls\n[/filter_cmds] normalcmdmatch\n"
            "[subst_string] a\n    default: b\n[/subst_string]"))
        self.assertTrue(result.success, result.messages)

    def test_unterminated_multiline_pattern(self):
        # Should report a syntax error instead of crashing
        result=self.generate(_make_file("[subst_regex>>\n    a\n<<subst_regex]\n    default: b"))
        self.assertFalse(result.success)

    def test_substitution(self):
        result=self.generate(_make_file(
            "[subst_string] foo\n    default: FOO\n[/subst_string] endmatchhere\n"
            "[subst_string] bar\n    default: BAR\n[/subst_string]\n"
            "(set_options) linebounds\n"
            "<filter_cmd> |ls -l| exactcmdmatch\n"
            "[subst_string] baz\n    default: BAZ\n[/subst_string]"))
        self.assertTrue(result.success, result.messages)
        db_interface.db_path=result.dir_path+"/"+_globalvar.db_filename
        match=lambda content, command=None: _substrules_processor.match_content(content, command)[0]
        # endmatchhere applies to the entire line, not just the matched text
        self.assertEqual(match(b"foo bar\nbar"), b"FOO bar\nBAR")
        self.assertEqual(match(b"foo bar\r\nbar foo"), b"FOO bar\r\nbar FOO")
        # exactcmdmatch compares phrases after the command name
        self.assertEqual(match(b"baz", "ls -l"), b"BAZ")
        self.assertEqual(match(b"baz", "/bin/ls -l"), b"BAZ")
        self.assertEqual(match(b"baz", "ls  -l"), b"BAZ")
        self.assertEqual(match(b"baz", "ls -l -a"), b"baz")
        self.assertEqual(match(b"baz", "ls -x"), b"baz")

    def test_line_endings(self):
        result=self.generate(_make_file(
            "[subst_regex] input$\n    default: INPUT\n[/subst_regex]\n"
            "[subst_regex] Error: .*\n    default: E!\n[/subst_regex]"))
        self.assertTrue(result.success, result.messages)
        db_interface.db_path=result.dir_path+"/"+_globalvar.db_filename
        match=lambda content: _substrules_processor.match_content(content)[0]
        # "$" matches before "\r\n" (output from terminals)
        self.assertEqual(match(b"bad input\r\nok"), b"bad INPUT\r\nok")
        self.assertEqual(match(b"bad input\nok"), b"bad INPUT\nok")
        # ".*" doesn't remove the "\r" of "\r\n"
        self.assertEqual(match(b"Error: something\r\nok"), b"E!\r\nok")

    @unittest.skipUnless(os.name=="posix", "Requires POSIX")
    def test_exec_output_redirect(self):
        # Output redirected to a file should not go through a terminal (no "\r\n" newlines)
        import subprocess, tempfile
        with tempfile.TemporaryFile() as output_file, open(os.devnull) as null_input:
            subprocess.run([sys.executable, "-m", "clitheme.exec", "--nosubst", "sh", "-c", "printf 'a\\nb\\n'; [ -t 1 ] && echo tty"],
                stdin=null_input, stdout=output_file, timeout=30,
                env=dict(os.environ, PYTHONPATH=f"{os.path.dirname(__file__)}/../src"))
            output_file.seek(0)
            self.assertEqual(output_file.read(), b"a\nb\n")

    def test_fallback_module(self):
        import importlib.util
        spec=importlib.util.spec_from_file_location("frontend_fallback", f"{os.path.dirname(__file__)}/../frontend_fallback.py")
        assert spec!=None and spec.loader!=None
        fallback=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(fallback)
        f=fallback.FetchDescriptor()
        self.assertEqual(f.retrieve_entry_or_fallback("entry", "text"), "text")
        self.assertEqual(f.reof("entry", "text"), "text")
        self.assertEqual(f.feof("entry", "{a}", a=1), "1")

if __name__=="__main__":
    unittest.main()
