# -*- coding: utf-8 -*-
"""The scripts of the skills under tools/agent_templates/skills/ pass their own tests, run where they sit, and the
skills name no folder of one machine: a path comes from a template variable or from the home folder. A skill that runs
unattended is allowed the commands its SKILL.md types, and no other."""
import importlib
import os
import re
import shlex
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from tools import agentkit as K

SKILLS = K.TEMPLATES / "skills"
USER_FOLDER = re.compile(r"[A-Za-z]:\\+Users\\+\w|(?<![\w}])/Users/\w", re.I)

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
        named = [t for t, _rel in K.GLOBAL_FILES + K.COPIED_FILES
                 if USER_FOLDER.search((K.TEMPLATES / t).read_text(encoding="utf-8"))]
        self.assertEqual(named, [])

    def test_the_unattended_calls_allow_the_commands_of_their_skill_and_no_other(self):
        """dontAsk denies a command that no rule covers, and the 06:57 run has nobody to ask: a command changed in
        SKILL.md only, or a rule changed in the script only, fails here."""
        vals, day = K.values([]), "2026-11-02"
        python = shlex.quote(sys.executable) if sys.platform == "darwin" else "python"      # what a Mac's skills type
        for skill, script in (("llm-wiki-morning-brief", "morning_brief"),
                              ("llm-wiki-schedule-refresh", "schedule_refresh")):
            with mock.patch.object(sys, "path", [str(SKILLS / skill / "scripts"), *sys.path]):
                rules = importlib.import_module(script).allowed(day)
            text = K.render(f"skills/{skill}/SKILL.md", vals)
            steps = re.search(r"^## Headless run rules.*?(?=^## Do not)", text, re.S | re.M)[0]
            typed = {re.sub("<(date|today)>", day, c)
                     for c in re.findall(rf"`({re.escape(python)} [^`]*[^`.])`", steps)} - {"python -c"}
            search = f"{python} -s -B manage.py search"
            want = {f"{search}:*" if c.startswith(search + " ") else c for c in typed}
            self.assertGreater(len(want), 1)
            self.assertEqual({r[len("Bash("):-1] for r in rules if r.startswith("Bash")}, want, skill)
            self.assertEqual([r for r in rules if not re.fullmatch(r"(Bash|Edit|Skill)\(.+\)", r)], [])
