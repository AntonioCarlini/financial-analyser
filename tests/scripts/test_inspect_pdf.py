import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.inspect_pdf import mask

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "inspect_pdf.py"
FIXTURE = Path(__file__).parent / "fixtures" / "Statement-Zoe-12345678.pdf"

# Things that must never appear in --mask output. Each is in the fixture's
# file name, metadata, body text and/or table.
SENSITIVE = ["Zoe", "Zoë", "Núñez", "12345678", "1,234.56", "12/03/2026"]


def run(*args):
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPT), *map(str, args)],
        capture_output=True, text=True, encoding="utf-8", env=env,
    )


class MaskTests(unittest.TestCase):
    def test_letters_and_digits_replaced(self):
        self.assertEqual(mask("Ab 12/03 £1,234.56"), "XX 99/99 £9,999.99")

    def test_accented_letters_masked(self):
        self.assertEqual(mask("Zoë Núñez"), "XXX XXXXX")

    def test_whitespace_and_punctuation_kept(self):
        self.assertEqual(mask("  a  -  1  "), "  X  -  9  ")


class CliTests(unittest.TestCase):
    def test_plain_run_shows_page_count(self):
        r = run(FIXTURE)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Pages:    2", r.stdout)

    def test_plain_run_contains_sensitive_strings(self):
        """Positive control: without it, the leak test below could pass
        vacuously (e.g. if extraction silently returned nothing)."""
        r = run(FIXTURE, "--tables")
        self.assertEqual(r.returncode, 0, r.stderr)
        for s in ["Núñez", "12345678", "1,234.56", "12/03/2026"]:
            self.assertIn(s, r.stdout)
        self.assertIn("--- page 1 table 1", r.stdout)

    def test_mask_leaks_nothing(self):
        r = run(FIXTURE, "--mask", "--tables")
        self.assertEqual(r.returncode, 0, r.stderr)
        for s in SENSITIVE:
            self.assertNotIn(s, r.stdout)

    def test_pages_flag_previews_second_page(self):
        r = run(FIXTURE, "--pages", "2")
        self.assertIn("=== page 2 preview", r.stdout)

    def test_lines_flag_truncates(self):
        r = run(FIXTURE, "--lines", "1")
        self.assertIn("more non-blank lines not shown", r.stdout)

    def test_missing_file_exits_1(self):
        r = run(FIXTURE.with_name("nope.pdf"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("file not found", r.stderr)

    def test_save_text_writes_unmasked_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "nested" / "statement.txt"
            r = run(FIXTURE, "--save-text", out)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(out.is_file())
            text = out.read_text(encoding="utf-8")
            self.assertIn("--- page 1 ---", text)
            self.assertIn("--- page 2 ---", text)
            self.assertIn("Núñez", text)


if __name__ == "__main__":
    unittest.main()
