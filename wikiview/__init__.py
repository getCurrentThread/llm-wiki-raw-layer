# -*- coding: utf-8 -*-
"""The wiki vaults (Obsidian folders below <DATA_PARENT>) read as a model (vault.py) and searched (find.py).

The rules of a page -- what its links resolve to, what its frontmatter says -- are those of the skills' scripts, which
run installed, without this package. So the package imports them from where they sit."""
import sys
from pathlib import Path

_SKILLS = Path(__file__).resolve().parent.parent / "tools" / "agent_templates" / "skills"
sys.path += [str(_SKILLS / skill / "scripts") for skill in ("llm-wiki-lint", "llm-wiki-ingest")]
