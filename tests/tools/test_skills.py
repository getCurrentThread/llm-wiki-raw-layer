# -*- coding: utf-8 -*-
"""The scripts of the skills under tools/agent_templates/skills/ pass their own tests, run where they sit, and the
skills name no folder of one machine: a path comes from a template variable or from the home folder."""
import re
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

from tools import agentkit as K

SKILLS = K.TEMPLATES / "skills"
USER_FOLDER = re.compile(r"[A-Za-z]:\\+Users\\+\w", re.I)


class Skills(unittest.TestCase):
    def test_each_script_test_passes(self):
        tests = sorted(SKILLS.glob("*/scripts/test_*.py"))
        self.assertTrue(tests)

        def run(p):
            return subprocess.run([sys.executable, "-s", "-B", str(p)], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", check=False)
        with ThreadPoolExecutor(len(tests)) as pool:
            runs = list(pool.map(run, tests))
        self.assertEqual([(p.name, r.stderr[-800:]) for p, r in zip(tests, runs) if r.returncode], [])

    def test_no_file_names_a_user_folder(self):
        named = [p.relative_to(SKILLS).as_posix() for p, _rel in ((SKILLS.parent / t, rel) for t, rel in
                                                                  K.GLOBAL_FILES + K.COPIED_FILES)
                 if USER_FOLDER.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(named, [])
