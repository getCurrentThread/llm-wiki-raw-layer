# -*- coding: utf-8 -*-
"""The scripts of the skills under tools/agent_templates/skills/ pass their own tests, run where they sit, and the
skills name no folder of one machine: a path comes from a template variable or from the home folder."""
import os
import re
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor

from tools import agentkit as K

SKILLS = K.TEMPLATES / "skills"
USER_FOLDER = re.compile(r"[A-Za-z]:\\+Users\\+\w", re.I)

# every PARTS-th test of the file's whole suite, from the i-th: the parts together are all of it
PARTS = 4
PART = """import pathlib, sys, unittest
p, i, n = pathlib.Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
sys.path.insert(0, str(p.parent))
def flat(suite):
    return [t for s in suite for t in (flat(s) if isinstance(s, unittest.TestSuite) else [s])]
tests = flat(unittest.defaultTestLoader.loadTestsFromModule(__import__(p.stem)))
sys.exit(not tests or not unittest.TextTestRunner().run(unittest.TestSuite(tests[i::n])).wasSuccessful())
"""


class Skills(unittest.TestCase):
    def test_each_script_test_passes(self):
        tests = sorted(SKILLS.glob("*/scripts/test_*.py"))
        self.assertTrue(tests)

        def run(job):
            return subprocess.run([sys.executable, "-s", "-B", "-c", PART, str(job[0]), str(job[1]), str(PARTS)],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        jobs = [(p, i) for p in tests for i in range(PARTS)]
        with ThreadPoolExecutor(max(1, (os.cpu_count() or 1) // 2)) as pool:
            runs = list(pool.map(run, jobs))
        self.assertEqual([(p.name, i, r.stderr[-800:]) for (p, i), r in zip(jobs, runs) if r.returncode], [])

    def test_no_file_names_a_user_folder(self):
        named = [p.relative_to(SKILLS).as_posix() for p, _rel in ((SKILLS.parent / t, rel) for t, rel in
                                                                  K.GLOBAL_FILES + K.COPIED_FILES)
                 if USER_FOLDER.search(p.read_text(encoding="utf-8"))]
        self.assertEqual(named, [])
