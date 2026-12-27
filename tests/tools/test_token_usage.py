import json
import tempfile
import unittest
from pathlib import Path

from tools.token_usage import totals


class UsageTest(unittest.TestCase):
    def test_cache_and_output_count_once_without_repeating_the_run_summary(self):
        usage = dict(new=1, cached=3, written=5, output=7, total=16)
        rows = [dict(kind="batch", tokens=usage, calls=2), dict(kind="run", tokens=usage),
                dict(kind="part", tokens=None), dict(claude="timeout"), dict(kind="digest", tokens=usage),
                dict(type="result", usage=dict(input_tokens=4, cache_read_input_tokens=10,
                                               cache_creation_input_tokens=2, output_tokens=8))]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "run.log"
            path.write_text("partial\n" + "\n".join(map(json.dumps, rows)), encoding="utf-8")
            self.assertEqual(totals(path), dict(measured=3, unknown=2, new=6, cached=16, written=12, output=22, total=56))
