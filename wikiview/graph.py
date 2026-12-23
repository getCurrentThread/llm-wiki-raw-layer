# -*- coding: utf-8 -*-
"""The pages of a vault as a graph: how strongly linked pages belong together, the communities they form, and what in
them deserves a look. Everything is computed in the order of the vault's pages, so the same vault gives the same answer.

index, log and overview are left out: they link to every page. A hub (`"hub": true`) is what hub_sync.py takes for one,
a page of synthesis/ with the tag `hub` or a name that ends in 허브."""
import math

import lint_structural as lint

CORE = {"entity", "concept", "source", "synthesis", "query"}
AFFINITY = {("concept", "entity"): 1.2, ("concept", "synthesis"): 1.2, ("entity", "entity"): 0.8,
            ("concept", "concept"): 0.8, ("synthesis", "synthesis"): 0.8, ("entity", "query"): 0.8,
            ("query", "source"): 0.8, ("source", "source"): 0.5, ("query", "query"): 0.5}
TELLING = {("concept", "source"), ("source", "synthesis"), ("entity", "query")}     # pairs of types a link seldom joins
SURPRISING, GAPS, BRIDGES = 5, 8, 3     # how many of each are reported


def graph(vault):
    """{"nodes": [{"key", "title", "type", "degree" (pages it is linked with), "community", "hub"}],
    "edges": [[i, j, weight]] (i < j, places in nodes), "communities": [{"id" (its place), "label", "size",
    "cohesion"}], largest first, "insights"}: see insights()."""
    pages = [page for key, page in vault.pages.items() if lint.base(key) not in lint.AGGREGATE]
    place = {page.key: i for i, page in enumerate(pages)}
    out = [{place[key] for key in page.links if key in place} for page in pages]
    near = [set(targets) for targets in out]
    for i, targets in enumerate(out):
        for j in targets:
            near[j].add(i)
    sources = [set(page.sources) for page in pages]
    edges = [[i, j, round(3.0 * ((j in out[i]) + (i in out[j])) + 4.0 * len(sources[i] & sources[j])
                          + 1.5 * sum(1 / math.log(max(len(near[k]), 2)) for k in sorted(near[i] & near[j]))
                          + affinity(pages[i].type, pages[j].type), 3)]
             for i in range(len(pages)) for j in sorted(near[i]) if i < j]
    community = communities(len(pages), edges)
    nodes = [{"key": page.key, "title": page.title, "type": page.type, "degree": len(near[i]),
              "community": community[i], "hub": _is_hub(page)} for i, page in enumerate(pages)]
    groups = [[] for _ in set(community)]
    for i, c in enumerate(community):
        groups[c].append(i)
    inside = [0] * len(groups)
    for i, j, _ in edges:
        inside[community[i]] += community[i] == community[j]
    return {"nodes": nodes, "edges": edges, "communities": [
        {"id": c, "label": nodes[max(group, key=lambda i: nodes[i]["degree"])]["title"], "size": len(group),
         "cohesion": round(inside[c] / max(math.comb(len(group), 2), 1), 3)} for c, group in enumerate(groups)],
        "insights": insights(nodes, edges)}


def affinity(a, b):
    """What the types of two linked pages add to their weight."""
    return AFFINITY.get(tuple(sorted((a, b))), 1.0 if {a, b} <= CORE else 0.5)


def _is_hub(page):
    return page.key.startswith("synthesis/") and ("hub" in (tag.lower() for tag in page.tags)
                                                  or page.key.endswith("허브"))


def communities(n, edges):
    """The community of each node 0..n-1, numbered from the largest: weighted Louvain at resolution 1. Of two of a size
    the one with the first node comes first."""
    member = list(range(n))
    links, own = [{} for _ in range(n)], [0.0] * n      # own: twice the weight inside a node that stands for several
    for i, j, weight in edges:
        links[i][j] = links[j][i] = weight
    while True:
        to = _settle(links, own)
        names = {c: k for k, c in enumerate(dict.fromkeys(to))}
        if len(names) == len(links):
            break
        member = [names[to[i]] for i in member]
        merged, inner = [{} for _ in names], [0.0] * len(names)
        for i, near in enumerate(links):
            a = names[to[i]]
            inner[a] += own[i]
            for j, weight in near.items():
                b = names[to[j]]
                if a == b:
                    inner[a] += weight
                else:
                    merged[a][b] = merged[a].get(b, 0.0) + weight
        links, own = merged, inner
    sizes = {c: member.count(c) for c in dict.fromkeys(member)}
    rank = {c: k for k, c in enumerate(sorted(sizes, key=lambda c: -sizes[c]))}
    return [rank[c] for c in member]


def _settle(links, own):
    """One level of Louvain: each node in turn moves to the neighbouring community that gains the most modularity, until
    none gains. The community of each node, named after one of the nodes."""
    strength = [sum(near.values()) + own[i] for i, near in enumerate(links)]
    total, held, to = sum(strength), strength[:], list(range(len(links)))
    moved = total > 0
    while moved:
        moved = False
        for i, near in enumerate(links):
            home, shared = to[i], {to[i]: 0.0}
            for j, weight in near.items():
                shared[to[j]] = shared.get(to[j], 0.0) + weight
            held[home] -= strength[i]
            gain = {c: weight - strength[i] * held[c] / total for c, weight in shared.items()}
            best = max(gain, key=gain.get)
            if gain[best] <= gain[home] + 1e-9:         # a tie, or the noise of adding floats, would go round for ever
                best = home
            held[best] += strength[i]
            moved, to[i] = moved or best != home, best
    return to


def insights(nodes, edges):
    """{"surprising": [{"kind", "pages": [i, j], "score", "reasons"}], "gaps": [{"kind", "pages", ...}]}, pages as
    places in nodes.

    surprising: the links that score most, 3 or more, the heavier first of two alike. Reasons: "community" (+3: it
    crosses one), "types" (+2 for TELLING, +1 for another difference), "degree" (+2: a page of at most 2 links meets one
    with at least half the most).
    gaps: "isolated" (one entry for all pages of at most 1 link), "sparse" (a community of 3 or more pages with under 2
    links each inside it), "bridge" (neighbours in 3 or more "communities"; the ones with most).

    Hubs and schedule pages would fill these lists: a hub links to all of its topic, a schedule page to whatever falls
    on its day. So neither is ever named, and "the most" links are those of another page."""
    near = [[] for _ in nodes]
    for i, j, _ in edges:
        near[i].append(j)
        near[j].append(i)
    named = [i for i, node in enumerate(nodes) if not node["hub"] and node["type"] != "schedule"]
    most, group = max((nodes[i]["degree"] for i in named), default=0), {}
    for i in named:
        group.setdefault(nodes[i]["community"], []).append(i)

    def score(i, j):
        a, b = nodes[i], nodes[j]
        types = tuple(sorted((a["type"], b["type"])))
        low, high = sorted((a["degree"], b["degree"]))
        points = {"community": 3 * (a["community"] != b["community"]),
                  "types": 2 if types in TELLING else int(types[0] != types[1]),
                  "degree": 2 * (low <= 2 and high >= most / 2)}
        return {"kind": "surprising", "pages": [i, j], "score": sum(points.values()),
                "reasons": [why for why, p in points.items() if p]}
    known = set(named)
    links = [score(i, j) for i, j, _ in sorted(edges, key=lambda edge: -edge[2]) if i in known and j in known]
    surprising = sorted((link for link in links if link["score"] >= 3), key=lambda link: -link["score"])

    isolated = [i for i in named if nodes[i]["degree"] <= 1]
    reach = {i: len({nodes[j]["community"] for j in near[i]}) for i in named}
    bridges = sorted((i for i in named if reach[i] >= 3), key=lambda i: (-reach[i], -nodes[i]["degree"]))[:BRIDGES]
    sparse = [pages for c, pages in sorted(group.items())
              if len(pages) >= 3 and sum(nodes[j]["community"] == c for i in pages for j in near[i]) < 2 * len(pages)]
    gaps = [{"kind": "isolated", "pages": isolated}] if isolated else []
    return {"surprising": surprising[:SURPRISING], "gaps": [
        *gaps, *({"kind": "sparse", "pages": pages} for pages in sparse[:GAPS - len(gaps) - len(bridges)]),
        *({"kind": "bridge", "pages": [i], "communities": reach[i]} for i in bridges)]}


_made = {}      # vault name -> (its version, its graph)


def _graph(site, query, _body):
    vault = site.vault(query.get("vault", ""))
    if _made.get(vault.name, ("",))[0] != vault.version:
        _made[vault.name] = vault.version, graph(vault)
    return 200, _made[vault.name][1]


ROUTES = {("GET", "/api/graph"): _graph}
