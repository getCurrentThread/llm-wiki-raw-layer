# -*- coding: utf-8 -*-
"""Full-text search over the raw ledger, one FTS5 index per app (<data_root>/index/<label>.sqlite).

An app's search.py is a source module: SPEC (an index.SourceIndex; index.SimpleIndex for the usual shape) and
DRIVER (a driver.SearchDriver), or in its place the module's own add_arguments(parser) and run(args). The indexing side (index: catch-up by
manifest seq, rebuild, lock) and the tokenizer and query compiler (fts) are shared, so indexing and querying
cannot drift apart. An app whose search.py holds APP (a dict) runs on rawlayer/core/search.py instead (driver.main
hands it over); this package goes when the last app has moved there."""
