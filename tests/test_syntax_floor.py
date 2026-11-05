"""Unit tests for scripts/syntax_floor.py — the consolidated SyntaxFloor deep module.

Covers:
  - Python AST parsing, compile check, undefined names, unused imports
  - Bash syntax checking via nativefloor sandboxing
  - Go syntax checking via nativefloor sandboxing
  - JavaScript / TypeScript never-false-block policy
  - Strict config checking (JSON/TOML)
  - Canonical defect formatting: category="CODE-QUALITY", severities in ("HIGH", "CRITICAL")
  - Actionable fix instructions
  - Input path normalization (dict, list, str)
  - Backward-compatible facades in astlens and syntaxlens
"""
from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from unittest import mock

from scripts import astlens, syntaxlens
from scripts.syntax_floor import SyntaxFloor


class TestSyntaxFloorPython(unittest.TestCase):
    """Python AST parsing, compile check, and semantic linting."""

    def test_valid_python_check_empty(self):
        code = "import os\n\ndef main():\n    return os.getcwd()\n"
        defects = SyntaxFloor.check({"main.py": code})
        self.assertEqual(defects, [])

    def test_invalid_python_syntax_defect(self):
        code = "def broken(:\n    pass\n"
        defects = SyntaxFloor.check({"broken.py": code})
        self.assertEqual(len(defects), 1)
        d = defects[0]
        self.assertEqual(d["category"], "CODE-QUALITY")
        self.assertIn(d["severity"], ("HIGH", "CRITICAL"))
        self.assertTrue(d["location"].startswith("broken.py:"))
        self.assertTrue(d["id"].startswith("SF1-"))
        self.assertIn("syntax", d["fix"].lower())
        # Actionable fix instructions
        self.assertIn("fix", d["fix"].lower())

    def test_invalid_python_undefined_name_defect(self):
        code = "def func():\n    return non_existent_variable\n"
        defects = SyntaxFloor.check({"test_undef.py": code})
        self.assertEqual(len(defects), 1)
        d = defects[0]
        self.assertEqual(d["category"], "CODE-QUALITY")
        self.assertIn(d["severity"], ("HIGH", "CRITICAL"))
        self.assertTrue(d["location"].startswith("test_undef.py:"))
        self.assertIn("non_existent_variable", d["fix"])
        self.assertIn("fix the typo", d["fix"])

    def test_invalid_python_unused_import_defect(self):
        code = "import sys\nimport os\n\ndef func():\n    return os.getcwd()\n"
        defects = SyntaxFloor.check({"test_unused.py": code})
        self.assertEqual(len(defects), 1)
        d = defects[0]
        self.assertEqual(d["category"], "CODE-QUALITY")
        self.assertIn(d["severity"], ("HIGH", "CRITICAL"))
        self.assertTrue(d["location"].startswith("test_unused.py:"))
        self.assertIn("sys", d["fix"])
        self.assertIn("remove", d["fix"].lower())

    def test_python_check_syntax_only(self):
        # check_syntax flags syntax errors but skips semantic passes like unused imports
        code_syntax_err = "def bad(:\n"
        d1 = SyntaxFloor.check_syntax({"bad.py": code_syntax_err})
        self.assertEqual(len(d1), 1)
        self.assertEqual(d1[0]["category"], "CODE-QUALITY")
        self.assertIn(d1[0]["severity"], ("HIGH", "CRITICAL"))

        code_unused = "import sys\nx = 1\n"
        d2 = SyntaxFloor.check_syntax({"ok_syn.py": code_unused})
        self.assertEqual(d2, [])

    def test_python_builtins_not_flagged(self):
        code = "def f(items):\n    return len(list(range(len(items))))\n"
        self.assertEqual(SyntaxFloor.check({"f.py": code}), [])


@unittest.skipUnless(shutil.which("bash"), "bash binary required")
class TestSyntaxFloorBash(unittest.TestCase):
    """Bash syntax checking via sandboxed native execution."""

    def test_valid_bash_check_empty(self):
        script = "#!/bin/bash\necho 'hello world'\nexit 0\n"
        defects = SyntaxFloor.check({"script.sh": script})
        self.assertEqual(defects, [])

    def test_invalid_bash_syntax_defect(self):
        script = "if [[ ; then\n    echo err\nfi\n"
        defects = SyntaxFloor.check({"bad.sh": script})
        self.assertEqual(len(defects), 1)
        d = defects[0]
        self.assertEqual(d["category"], "CODE-QUALITY")
        self.assertIn(d["severity"], ("HIGH", "CRITICAL"))
        self.assertEqual(d["location"], "bad.sh")
        self.assertIn("bash", d["fix"].lower())
        self.assertIn("fix the syntax error", d["fix"].lower())

    def test_bash_non_execution_sandboxed(self):
        # A script that writes a sentinel must NEVER execute
        with tempfile.TemporaryDirectory() as tmpdir:
            sentinel = os.path.join(tmpdir, "PWNED")
            script = f"touch {sentinel}\n"
            SyntaxFloor.check({"evil.sh": script}, options={"cwd": tmpdir})
            self.assertFalse(os.path.exists(sentinel))


class TestSyntaxFloorGo(unittest.TestCase):
    """Go syntax checking via gofmt."""

    def test_valid_go_check_empty(self):
        go_code = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("ok")\n}\n'
        if shutil.which("gofmt"):
            defects = SyntaxFloor.check({"main.go": go_code})
            self.assertEqual(defects, [])
        else:
            # Tool-independent fallback
            fake_results = [{"ran": True, "signature_matched": False, "timed_out": False}]
            with mock.patch("scripts.nativefloor.run", return_value=fake_results):
                defects = SyntaxFloor.check({"main.go": go_code})
                self.assertEqual(defects, [])

    def test_invalid_go_syntax_defect(self):
        bad_go = "package main\nfunc {\n"
        if shutil.which("gofmt"):
            defects = SyntaxFloor.check({"bad.go": bad_go})
            self.assertEqual(len(defects), 1)
            d = defects[0]
            self.assertEqual(d["category"], "CODE-QUALITY")
            self.assertIn(d["severity"], ("HIGH", "CRITICAL"))
            self.assertEqual(d["location"], "bad.go")
            self.assertIn("fix the syntax error", d["fix"].lower())
        else:
            fake_results = [{"ran": True, "signature_matched": True, "timed_out": False}]
            with mock.patch("scripts.nativefloor.run", return_value=fake_results):
                defects = SyntaxFloor.check({"bad.go": bad_go})
                self.assertEqual(len(defects), 1)
                d = defects[0]
                self.assertEqual(d["category"], "CODE-QUALITY")
                self.assertIn(d["severity"], ("HIGH", "CRITICAL"))
                self.assertIn("gofmt", d["fix"].lower())
                self.assertIn("fix the syntax error", d["fix"].lower())


class TestSyntaxFloorJavaScriptTypeScript(unittest.TestCase):
    """JavaScript / TypeScript policy: never false-block transpile-pervasive code."""

    def test_js_ts_never_dispatched(self):
        cases = {
            "component.jsx": "<Button onClick={handler}>Click</Button>;\n",
            "Button.js": "const Button = () => <button>Click</button>;\n",
            "types.ts": "interface User { name: string; age: number; }\n",
            "view.tsx": "export const View = ({ user }: { user: User }) => <div>{user.name}</div>;\n",
            "module.mjs": "export const x: number = 1;\n",
        }
        for name, src in cases.items():
            defects = SyntaxFloor.check({name: src})
            self.assertEqual(defects, [], f"Expected {name} to not be flagged")


class TestSyntaxFloorConfig(unittest.TestCase):
    """Strict configuration parsing (JSON, TOML)."""

    def test_valid_package_json_clean(self):
        defects = SyntaxFloor.check({"package.json": '{"name": "test-pkg", "version": "1.0.0"}'})
        self.assertEqual(defects, [])

    def test_invalid_package_json_defect(self):
        defects = SyntaxFloor.check({"package.json": "{ not valid json"})
        self.assertEqual(len(defects), 1)
        d = defects[0]
        self.assertEqual(d["category"], "CODE-QUALITY")
        self.assertIn(d["severity"], ("HIGH", "CRITICAL"))
        self.assertEqual(d["location"], "package.json")
        self.assertIn("syntax", d["fix"].lower())

    def test_non_strict_config_skipped(self):
        # tsconfig.json allows comments and trailing commas — not strict JSON
        tsconfig = '{\n  // comment\n  "compilerOptions": { "strict": true, },\n}\n'
        self.assertEqual(SyntaxFloor.check({"tsconfig.json": tsconfig}), [])


class TestSyntaxFloorInputHandling(unittest.TestCase):
    """Input normalization: dict, list of file paths, single path string."""

    def test_sequence_paths_input(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            f1 = os.path.join(tmpdir, "good.py")
            f2 = os.path.join(tmpdir, "bad.py")
            with open(f1, "w") as fh:
                fh.write("x = 1\n")
            with open(f2, "w") as fh:
                fh.write("def f(:\n")

            defects = SyntaxFloor.check([f1, f2], options={"cwd": tmpdir})
            self.assertEqual(len(defects), 1)
            self.assertEqual(defects[0]["category"], "CODE-QUALITY")
            self.assertIn(defects[0]["severity"], ("HIGH", "CRITICAL"))

    def test_single_str_path_input(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            f = os.path.join(tmpdir, "test.py")
            with open(f, "w") as fh:
                fh.write("def f(:\n")
            defects = SyntaxFloor.check(f, options={"cwd": tmpdir})
            self.assertEqual(len(defects), 1)
            self.assertEqual(defects[0]["category"], "CODE-QUALITY")

    def test_malformed_keys_ignored(self):
        # Non-string keys in dict must not cause TypeError
        defects = SyntaxFloor.check({123: "foo", "ok.py": "x = 1\n"})
        self.assertEqual(defects, [])


class TestSyntaxFloorFacadesAndLegacy(unittest.TestCase):
    """Backward compatibility facades in astlens and syntaxlens."""

    def test_astlens_lint_facade_delegates(self):
        defects = astlens.lint({"broken.py": "def f(:\n"})
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0]["category"], "DOES-IT-RUN")
        self.assertEqual(defects[0]["severity"], "HIGH")
        self.assertTrue(defects[0]["id"].startswith("AST1-"))

    def test_syntaxlens_check_facade_delegates(self):
        defects = syntaxlens.check({"package.json": "{ not json"}, cwd=".")
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0]["category"], "DOES-IT-RUN")
        self.assertEqual(defects[0]["severity"], "HIGH")
        self.assertTrue(defects[0]["id"].startswith("SYN1-"))

    def test_legacy_option_preserves_astlens_shapes(self):
        defects = SyntaxFloor.check(
            {"m.py": "import os\nx = 1\n"},
            options={"legacy": True, "python_only": True, "facade": "astlens"},
        )
        self.assertEqual(len(defects), 1)
        self.assertEqual(defects[0]["category"], "CODE-QUALITY")
        self.assertEqual(defects[0]["severity"], "MEDIUM")
        self.assertTrue(defects[0]["id"].startswith("AST1-"))


class TestSyntaxFloorDeterminism(unittest.TestCase):
    """Deterministic ordering and unique IDs."""

    def test_deterministic_ordering_and_unique_ids(self):
        files = {
            "z.py": "def f(:\n",
            "a.py": "def g(:\n",
            "package.json": "{ broken",
        }
        res1 = SyntaxFloor.check(files)
        res2 = SyntaxFloor.check(files)
        self.assertEqual(res1, res2)

        locations = [d["location"] for d in res1]
        self.assertEqual(locations, sorted(locations))
        ids = [d["id"] for d in res1]
        self.assertEqual(len(ids), len(set(ids)))
        for i, did in enumerate(ids, start=1):
            self.assertTrue(did.startswith(f"SF{i}-"))


if __name__ == "__main__":
    unittest.main()
