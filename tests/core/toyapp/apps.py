# -*- coding: utf-8 -*-
from rawlayer.registry import App, Option


def _flag(v):
    if not isinstance(v, bool):
        raise ValueError("toy_system")
    return v


APP = App("toy", source_keys=("toy_dir",), options=(Option("toy_system", False, _flag),), wiki=("toy", "chat"),
          task_checks=lambda cfg: [] if cfg.toy_system else ["toy_system must be true"])
