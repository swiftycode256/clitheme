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

if __name__=="__main__":
    unittest.main()
