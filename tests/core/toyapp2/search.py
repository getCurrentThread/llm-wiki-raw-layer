# -*- coding: utf-8 -*-
"""The second toy index: <data_root>\\index\\toy2.sqlite, built and searched like the toy index."""
from tests.core.toyapp import search as toy


class Toy2Index(toy.ToyIndex):
    name = "toy2"


class Toy2Search(toy.ToySearch):
    name = "toy2"


SPEC = Toy2Index()
DRIVER = Toy2Search(SPEC)
