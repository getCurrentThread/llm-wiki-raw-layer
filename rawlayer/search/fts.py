"""Tokenizer and query compiler shared by the search indexer and the search query side.

Ported from the knowledge-base corpus engine (kbtext.py, tokenizer "ngram-1") with two match bugs
fixed. Both sides import this module, so the document side and the query side can never drift
apart. Standard library only.

WHY A BIGRAM SHADOW COLUMN
--------------------------
SQLite FTS5's unicode61 tokenizer treats a whole Korean eojeol (stem + particle) as one token, so
"송금을" and "송금" are unrelated, and the trigram tokenizer refuses 2-syllable queries. Instead every
message gets a pre-tokenised shadow column `ng`, indexed by an FTS5 external-content table with
tokenize='ascii' (see fts_ddl()). In `ng`, each run of Korean/CJK characters becomes its
overlapping bigrams, each Latin/digit run becomes one lowercase token:

    "오늘 송금을 했어요"   ->  "오늘 늘송 송금 금을 을했 했어 어요"

(a lone space between two Korean/CJK runs is bridged by the bigram across it, so a term typed without that space
still matches), and a query term is turned into an FTS5 *phrase* over the same tokens.

THE TRUTH (what a search must return -- the tests compare the index against exactly this)
-----------------------------------------------------------------------------------------
norm(s) = NFC(casefold(NFC(s))). Every character of a normalised string is one of
  N  Hangul syllables/jamo, CJK ideographs, hiragana, katakana (the _NGRAM_RANGES below),
  L  ASCII [0-9a-z]  (after casefold, so "OAuth" == "oauth"; "ß" folds to "ss", which is L),
  D  anything else: whitespace, punctuation, symbols, emoji, other scripts (é, Cyrillic, ...).
sq(s) is s without every lone space that has an N character on each side ("회의실 예약" -> "회의실예약"; two spaces,
a newline or punctuation stay).

A query is a list of terms: whitespace-separated words or "quoted phrases" (the curly quotes U+201C/U+201D and
the fullwidth U+FF02 count as '"'); OR between two terms; a leading `-` excludes a term; a trailing `*` on an
unquoted word asks for a prefix. For a term with text T (the `*` removed) let t = norm(T). A term is LITERAL
when it is quoted, or t contains a D character (or has no N/L character at all: "!!", an emoji), or t's only
N/L character is a single N character (a "weak" term). A PAIR term is an unquoted t of exactly two N
characters ("회의"). Then:

  * a literal term matches message m iff some occurrence norm(m)[i:j] == t satisfies the edge rule below
    (`*` lifting its right half: "AES-25*" finds "AES-256");
  * a pair term matches m  iff  t is a substring of norm(m) (not of sq: "회의" does not find "회 의");
  * any other term (t is two or more N/L characters, no D) matches m iff, with s = sq(norm(m)), some
    occurrence s[i:j] == t satisfies the edge rule, `*` lifting its right half.
  The edge rule, over the string s searched:
        - if t[0] is L:                       i == 0 or s[i-1] is not L, and
        - if t[-1] is L and there is no `*`:  j == len(s) or s[j] is not L.

So CJK parts match as substrings ("송금" finds "송금을" and "입금송금"; "송금을" narrows; "회의실예약" finds
"회의실 예약", the space a user may leave out, but a two-character term never spans a space), a Latin/digit
run at a term edge matches a whole run ("api" finds "API 키" but not "rapid" or "apis"; "api*"
finds "apis"; "10월" finds "10월에" but not "210월"), and runs inside a term are fixed by the term
itself. Lossy terms ("C++", "AES-256") and quoted phrases match as typed, with the same Latin edges
(quoted "test" == test; "C++" finds "c++" but not "vc++").

Positive terms combine left to right with AND (the default) and OR, AND binding tighter than OR
(as in FTS5). The result is that combination AND NOT (any excluded term matches), excluded terms
using the same per-term rule as positive ones.

Refused with QueryError: an empty query; more than MAX_TERMS terms; a query without a positive term; a first
term that is excluded; OR next to an excluded term; any query holding SEP (U+E000, below: rs_contains would read it
as a prefix mark); an unquoted `name:` term with a name of two or more letters (looks like an FTS column filter;
"://" URLs and a drive such as "C:/Users" are fine); and a non-literal term with an L run longer than MAX_TERM_RUN
characters. SQLite FTS5 silently cuts every token at 32768 bytes (FTS5_MAX_TOKEN_SIZE), in the
index and in the query alike, so such a run would also match a longer run that merely starts with
it (prefix terms included). Terms with shorter runs are exact whatever the documents hold, and
literal terms are unaffected (a cut token is still a necessary condition, and rs_contains decides).
The Windows command line (32767 characters) cannot carry such a query anyway.

HOW THE INDEX AGREES WITH THE TRUTH (tokenizer "ngram-4")
---------------------------------------------------------
Document tokens (ng_tokens), for the maximal N/L runs of norm(text) in order:
  * an L run -> one token, the run itself;
  * an N run c1..cn -> its bigrams c1c2 .. c(n-1)cn, plus a single-character HEAD token c1 when an
    L run touches it on the left and a TAIL token cn when an L run touches it on the right
    ("10월에" -> "10 월 월에"; "SQL문을" -> "sql 문 문을"; "가a" -> "가 a");
  * between two N runs that a lone space separates, the BRIDGE bigram of the last character before it and the
    first after it ("회의실 예약" -> "회의 의실 실예 예약", the tokens of "회의실예약"): the stream is that of
    sq(norm(m)), where the two runs are one;
  * else SEP (U+E000, a private-use character the 'ascii' tokenizer treats as a token character) between
    two runs, one of them an N run, that dropped (D) characters separated, so runs that were apart never line up as
    a phrase: "가나, 나다" -> "가나 ⟨S⟩ 나다", which the query "가나다" (phrase "가나 나다") does not
    match -- ngram-1 emitted "가나 나다" and returned it. A bridged "가나 나다" -> "가나 나나 나다" does not
    match "가나다" either (sq gives "가나나다"). Two L runs need no SEP: no exact term has two of them side by side.
    (With one, SEP was 46% of the token positions of the claudecode index, and every "AES-256" read them all.)
A row (ng_text) then gets the bigrams it holds only as a bridge, each with a U+E001 at its end:
"회 의" -> "회의 회의⟨B⟩", "회 의, 회의" -> no such token.
A non-literal term is tokenised by the very same rule and issued as one phrase; edge runs of the
term simply get no HEAD/TAIL token, which is what makes their outer side "open". Head/tail tokens
fix the ngram-1 miss where "10월" emitted the lone token "월" while "10월에" held only "월에".
The phrase is exact: no literal check is needed for these terms. A pair term's phrase also matches the bridged
"회 의", so it is issued as ("회의" NOT "회의⟨B⟩"); quoted it has the same truth and goes the same way. A stem that the
search's normalization made is exempt (build_fts_query's `made`: every positive term with that text, a typed one
too); an excluded pair term never is.

A literal term is checked with rs_contains() (see register_functions()) and, when possible,
narrowed through the index by a phrase that is a necessary condition: the term tokenised the same
way (the edge rule closes every Latin run of t, so each is a whole run of m; a `*` makes the last one a prefix).

TITLE COLUMN (opt-in: fts_ddl(title=True))
------------------------------------------
An index whose rows carry a title (a mail subject, a page title) may add a second shadow column
`tng` = title_ng(title, ng): the title's tokens, but only when they occur as one contiguous run of
`ng`, else ''. Every phrase found in `tng` is then also found in `ng`, so the extra column never
changes which rows a query matches (the truth above stays exact); title_rank() makes the FTS
table's `rank` weigh a `tng` match TITLE_WEIGHT times an `ng` match, so title hits rank first.
"""

import functools
import math
import re
import unicodedata
from operator import add as _concat
from typing import NamedTuple

# Bump TOKENIZER_VERSION when tokenization changes (an index built by another version must be
# rebuilt, never queried). The index code stamps it into its meta table, next to each app's own
# schema_version, and the search code refuses an index whose stamps differ.
TOKENIZER_VERSION = "ngram-4"
FTS_TOKENIZE = "ascii"

# Separator token between runs that dropped characters kept apart. A private-use character: never
# produced by the N/L classes, never part of any other token, a token character for 'ascii'.
SEP = chr(0xE000)
BRIDGED = chr(0xE001)       # ends the token of a bigram that a row holds only across a space

# Name of the SQL function register_functions() installs: rs_contains(text, needle) -> 0/1.
CONTAINS_FN = "rs_contains"

# Scripts written without spaces between words -> expand into bigrams.
_NGRAM_RANGES = (
    (0xAC00, 0xD7A3),  # Hangul syllables
    (0x1100, 0x11FF),  # Hangul jamo
    (0x3130, 0x318F),  # Hangul compatibility jamo
    (0xA960, 0xA97F),  # Hangul jamo extended-A
    (0xD7B0, 0xD7FF),  # Hangul jamo extended-B
    (0x4E00, 0x9FFF),  # CJK unified ideographs
    (0x3400, 0x4DBF),  # CJK ext A
    (0xF900, 0xFAFF),  # CJK compatibility ideographs
    (0x3040, 0x309F),  # Hiragana
    (0x30A0, 0x30FF),  # Katakana
)
_N_CLASS = "".join(f"\\u{lo:04x}-\\u{hi:04x}" for lo, hi in _NGRAM_RANGES)
_RUN_RE = re.compile(f"([{_N_CLASS}]+)|([0-9a-z]+)")
_N_CHAR = re.compile(f"[{_N_CLASS}]")
_LATIN = frozenset("0123456789abcdefghijklmnopqrstuvwxyz")
_COLUMN_FILTER = re.compile(r"^[A-Za-z_]{2,}:.")  # word:value; "Re:" / "TODO:" are text, C:\Users a drive
_QUOTES = {0x201C: '"', 0x201D: '"', 0xFF02: '"'}   # curly and fullwidth double quotes read as '"'
# Longest Latin/digit run a non-literal term may carry: below FTS5's 32768-byte token cut (see the docstring).
MAX_TERM_RUN = 32000
MAX_TERMS = 500         # each term is a clause of one SQL expression, whose depth SQLite caps at 1000


def norm(text: str) -> str:
    """NFC + casefold (+ NFC again): the form every comparison in this module works on."""
    if not text:
        return ""
    if text.isascii():
        return text.lower()
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _kind(ch: str):
    """'N', 'L' or None (dropped) for one character of an already normalised string."""
    if ch in _LATIN:
        return "L"
    if _N_CHAR.match(ch):
        return "N"
    return None


def ng_tokens(text: str, row: bool = False) -> list:
    """Tokens for the n-gram index (CJK bigrams + head/tail, Latin runs, SEP between gaps), one pass over norm(text);
    row: with the BRIDGED tokens a row of the index ends with."""
    if not text:
        return []
    s = norm(text)
    toks, bridges, plain = [], set(), set()
    app, ext = toks.append, toks.extend
    prev_n = None           # the previous run when it is an N run
    end = None              # where the previous run stopped; None before the first
    for m in _RUN_RE.finditer(s):
        start, stop = m.span()
        if m.lastindex == 1:
            run = m.group(1)
            if end is not None:
                if prev_n is not None and start == end + 1 and s[end] == " ":
                    app(prev_n[-1] + run[0])
                    bridges.add(toks[-1])
                elif start != end:
                    app(SEP)
                elif prev_n is None:
                    app(run[0])         # HEAD: a Latin/digit run touches this run on the left
            if len(run) > 1:
                bigrams = list(map(_concat, run, run[1:]))
                ext(bigrams)
                plain.update(bigrams)
            prev_n = run
        else:
            if prev_n is not None:      # SEP, or the TAIL of the N run this Latin/digit run touches
                app(SEP if start != end else prev_n[-1])
            app(m.group(2))
            prev_n = None
        end = stop
    if row:
        toks += [b + BRIDGED for b in sorted(bridges - plain)]
    return toks


def ng_text(text: str) -> str:
    """The string stored in the `ng` shadow column."""
    return " ".join(ng_tokens(text, row=True))


def is_weak_term(term: str) -> bool:
    """True if `term`'s only indexable character is a single CJK character.

    Such a term has no bigram, so the index cannot narrow it; callers scan with rs_contains().
    """
    sig = [c for c in norm(term) if _kind(c)]
    return len(sig) == 1 and sig[0] not in _LATIN


def is_indexed(term: str) -> bool:
    """True if the index holds something of `term` that narrows a search; else only a scan finds it."""
    return any(tok != SEP for tok in ng_tokens(term))


def _loses_characters(term: str) -> bool:
    """True if tokenising this term drops characters, so it can only be matched literally.

    "C++" tokenises to just "c", which would match every standalone "c" -- and miss "vc++".
    """
    return any(not ch.isspace() and _kind(ch) is None for ch in norm(term))


class QueryError(ValueError):
    """Raised for a user query that cannot be translated into an FTS5 expression."""


def _split_terms(query: str) -> list:
    """Split a user query into (op, is_phrase, text) terms, op in AND / OR / NOT.

    Supported surface syntax, deliberately small:
      바나나 우유        two required terms (AND)
      "정기 회의"        quoted phrase, matched literally
      회의 OR 미팅       alternation
      회의 -취소         exclude the second term
      api*               prefix (an unquoted word ending in *)
    """
    query = query.translate(_QUOTES)
    terms = []
    pending_op = "AND"
    i = 0
    n = len(query)
    while i < n:
        ch = query[i]
        if ch.isspace():
            i += 1
            continue
        neg = False
        if ch == "-" and i + 1 < n and not query[i + 1].isspace():
            neg = True
            i += 1
        if i < n and query[i] == '"':
            j = query.find('"', i + 1)
            if j == -1:
                raise QueryError('unbalanced quote in query -- close the " or drop it')
            text, is_phrase = query[i + 1:j], True
            i = j + 1
        else:
            j = i
            while j < n and not query[j].isspace():
                j += 1
            text, is_phrase = query[i:j], False
            i = j
        if not neg and not is_phrase and text == "OR":
            if terms:
                if terms[-1][0] == "NOT":
                    raise QueryError("OR cannot follow an excluded (-) term -- exclusions apply "
                                     "to the whole query; put them at the end")
                pending_op = "OR"
            continue
        if not text.strip():
            continue
        if neg and pending_op == "OR":
            raise QueryError("OR cannot precede an excluded (-) term -- exclusions apply to the "
                             "whole query; put them at the end")
        terms.append(("NOT" if neg else pending_op, is_phrase, text))
        pending_op = "AND"
    return terms


class Mark(NamedTuple):
    """A positive term as occurrences() looks for it in a text."""
    term: int           # the number of the typed term it stands for (the forms of one typed term share it)
    text: str           # folded as occurrences() folds a text, without the `*`
    spaced: bool        # a lone space may stand between two of its N characters
    prefix: bool        # its right edge is open
    group: int          # the number of the OR group it stands in


class Query(NamedTuple):
    """A translated query. Apply it with sql_parts() (or exactly as sql_parts() does).

    fts          FTS5 expression over the n-gram index: exact for ordinary terms, a necessary
                 condition for literal ones. Empty means nothing can narrow (with OR: one of its groups) -- the
                 caller scans.
    verify       Normalised literal substrings every hit must contain (rs_contains(text, ?)). Empty with OR.
    exclude      Normalised literal substrings no hit may contain (NOT rs_contains(text, ?)).
    weak         Normalised single-CJK-character terms: checked like verify, listed separately so
                 the caller can warn that they force a scan. Empty with OR.
    marks        A Mark per positive term, for snippets.
    exclude_fts  FTS5 expression for excluded non-literal terms; a hit's rowid must not be in
                 (SELECT rowid FROM <fts> WHERE <fts> MATCH exclude_fts). Empty when none.
    alt          With OR and a literal term: one (FTS5 expression or "", [needles]) per OR
                 group; a hit must match some group's expression and contain all of its needles. Empty otherwise
                 (the needles of an OR-free query are in verify and weak).
    """
    fts: str
    verify: list
    exclude: list
    weak: list
    marks: list
    exclude_fts: str = ""
    alt: tuple = ()


def _phrase(toks: list, prefix: bool = False) -> str:
    return '"' + " ".join(toks) + '"' + ("*" if prefix else "")


def build_fts_query(query: str, made=None) -> Query:
    """Translate a user query into an index expression plus literal checks (see module docs). made: {term: the typed
    term normalization made it of} (normalize.rewrite). Such a term is not held to the pair rule, so that the
    rewritten query still finds every row of the typed one ("송금을" finds "송 금을", so its stem "송금" must)."""
    made = made or {}
    if SEP in query:        # a needle ending in SEP is a prefix term's (contains())
        raise QueryError("U+E000 is the index's own separator character and cannot be searched for")
    terms = _split_terms(query)
    if not terms:
        raise QueryError("empty query")
    if len(terms) > MAX_TERMS:
        raise QueryError(f"more than {MAX_TERMS} terms -- search for fewer")
    if terms[0][0] == "NOT":
        raise QueryError('a query cannot start with an excluded (-) term -- put a positive term first, '
                         'or quote it ("-word") to search for the text itself')
    # OR-separated groups of AND-ed terms, each (the exact terms' phrases, the phrases its literal terms need, the
    # needles rs_contains must find)
    groups = [([], [], [])]
    exclude, weak, marks, exclude_phrases = [], [], [], []
    numbers = {}        # typed term -> its Mark.term
    for op, is_phrase, text in terms:
        if not is_phrase and _COLUMN_FILTER.match(text) and "://" not in text:
            raise QueryError(
                f"{text!r} looks like an FTS column filter, which this query language does not "
                f"support and which would silently match nothing. Filter with the search's flags instead "
                f"(see --help), or quote it to search for the text.")
        # A trailing '*' asks for prefix matching on a trailing Latin run ("api*" -> apis).
        # Korean rarely needs it: bigrams already match substrings.
        prefix = not is_phrase and text.endswith("*") and len(text) > 1     # a lone "*" is text
        if prefix:
            text = text[:-1]
        t = norm(text)
        toks = ng_tokens(t)
        # an excluded term is never bridged: excluding "송 금" as well would hide rows the typed query shows
        pair = len(t) == 2 and all(_kind(c) == "N" for c in t) and (is_phrase or op == "NOT" or text not in made)
        literal = not pair and (is_phrase or _loses_characters(text) or is_weak_term(text))
        if not literal and any(len(tok) > MAX_TERM_RUN for tok in toks):     # an L run is one token
            raise QueryError(f"a Latin/digit run longer than {MAX_TERM_RUN} characters cannot be matched "
                             f"exactly (SQLite FTS5 cuts longer tokens) -- search for a shorter part of it")
        if op == "OR":
            groups.append(([], [], []))
        exact, narrow, needles = groups[-1]
        prefix = prefix and t[-1] in _LATIN
        if op != "NOT":
            number = numbers.setdefault((is_phrase, prefix, made.get(text, text)), len(numbers))
            folded = unicodedata.normalize("NFC", text).casefold()
            marks.append(Mark(number, folded, not (literal or pair), prefix, len(groups) - 1))
        if literal:
            needle = t + SEP if prefix else t       # a trailing SEP tells rs_contains the right edge is open ("AES-25*")
            if op == "NOT":
                exclude.append(needle)
                continue
            needles.append(needle)
            if is_weak_term(text):
                weak.append(needle)
            # t's tokens are consecutive in a matching m's: each Latin run of t is a whole run there (edge rule)
            ph = _phrase(toks, prefix) if is_indexed(t) else ""
            if ph and ph not in narrow:
                narrow.append(ph)
            continue
        ph = f'("{t}" NOT "{t}{BRIDGED}")' if pair else _phrase(toks, prefix)
        (exclude_phrases if op == "NOT" else exact).append(ph)
    alt = tuple((" AND ".join(exact + narrow), needles) for exact, narrow, needles in groups)
    if len(alt) == 1:
        (fts, needles), = alt
        return Query(fts, [n for n in needles if n not in weak], exclude, weak, marks, " OR ".join(exclude_phrases))
    fts = " OR ".join(expr for expr, _ in alt) if all(expr for expr, _ in alt) else ""      # AND binds tighter
    return Query(fts, [], exclude, [], marks, " OR ".join(exclude_phrases), alt if any(n for _, n in alt) else ())


def like_pattern(term: str) -> str:
    """A LIKE '%term%' pattern with the wildcards in `term` escaped (pair with ESCAPE '\\').

    For metadata filters (room, sender, channel). Message text is matched with rs_contains().
    """
    for ch in ("\\", "%", "_"):
        term = term.replace(ch, "\\" + ch)
    return f"%{term}%"


def contains(text, needle) -> int:
    """rs_contains(text, needle): 1 if the (already normalised) needle occurs in norm(text) at a place where a
    Latin/digit character at either end of the needle is not continued by one in the text (the edge rule)."""
    if text is None or needle is None:
        return 0
    s = norm(text)
    right = not needle.endswith(SEP)                # the mark of a prefix term (build_fts_query)
    if not right:
        needle = needle[:-1]
    if needle not in s:
        return 0
    left, right = needle[:1] in _LATIN, right and needle[-1:] in _LATIN
    if not (left or right):
        return 1
    i = s.find(needle)
    while i >= 0:
        j = i + len(needle)
        if (not left or i == 0 or s[i - 1] not in _LATIN) and (not right or j == len(s) or s[j] not in _LATIN):
            return 1
        i = s.find(needle, i + 1)
    return 0


_CONJOINING = re.compile("[\u1100-\u11ff\ua960-\ua97f\ud7b0-\ud7ff]")


def contains_syllables(text, needle) -> int:
    """rs_contains_syl(text, needle) == contains(text, needle) for a needle of Hangul syllables only, reading the text
    once: a raw occurrence followed by the end, a character below U+0300 or another syllable is one in norm(text) too
    (nothing there composes with it), and a text without one and without conjoining jamo has none in norm(text)."""
    if text is None:
        return 0
    i = text.find(needle)
    if i < 0:
        return contains(text, needle) if _CONJOINING.search(text) else 0
    j = i + len(needle)
    nxt = ord(text[j]) if j < len(text) else 0
    return 1 if nxt < 768 or 44032 <= nxt <= 55203 else contains(text, needle)


def register_functions(con) -> None:
    """Install rs_contains() and rs_contains_syl() on a sqlite3 connection. Required before running sql_parts() SQL."""
    con.create_function(CONTAINS_FN, 2, contains, deterministic=True)
    con.create_function(CONTAINS_FN + "_syl", 2, contains_syllables, deterministic=True)


def fts_ddl(content_table: str, title: bool = False) -> str:
    """CREATE statement for <content_table>_fts, the external-content FTS5 index over `content_table`.ng (and
    .tng with title)."""
    return (f"CREATE VIRTUAL TABLE {content_table}_fts USING fts5({'ng, tng' if title else 'ng'}, "
            f"content='{content_table}', content_rowid='id', tokenize='{FTS_TOKENIZE}')")


TITLE_WEIGHT = 3.0


def title_ng(title: str, ng: str) -> str:
    """The `tng` value of a row: the title's ng_tokens() if they are one contiguous run of `ng`, else ''."""
    t = " ".join(ng_tokens(title))
    return t if t and f" {t} " in f" {ng} " else ""


def title_rank(fts_table: str) -> str:
    """Statement that stores the rank function of a title index (run once, after fts_ddl(title=True))."""
    return f"INSERT INTO {fts_table}({fts_table}, rank) VALUES('rank', 'bm25(1.0, {TITLE_WEIGHT})')"


def _contains_sql(col: str, needle: str):
    """(sql, params) of rs_contains(col, needle); a needle of Hangul syllables only goes to rs_contains_syl(), which
    reads a long text once where the Python call normalises it first."""
    fn = CONTAINS_FN + "_syl" if needle and all("가" <= c <= "힣" for c in needle) else CONTAINS_FN
    return f"{fn}({col}, ?)", [needle]


def sql_parts(q: Query, content_table: str, fts_table: str = "", *, text_col: str = "message"):
    """(from_sql, where_list, params) selecting exactly the rows that match `q`.

    from_sql drives from the FTS table when q.fts is set (so ORDER BY bm25(<fts_table>) works),
    else it is the bare content table; either way the content table is aliased `t`. The caller
    appends its own filters to where_list/params and runs
        SELECT ... FROM {from_sql} WHERE {' AND '.join(where_list) or '1'}
    on a connection that went through register_functions().
    """
    fts_table = fts_table or content_table + "_fts"
    t = "t"
    where, params = [], []
    if q.fts:
        frm = f"{fts_table} JOIN {content_table} {t} ON {t}.id = {fts_table}.rowid"
        where.append(f"{fts_table} MATCH ?")
        params.append(q.fts)
    else:
        frm = f"{content_table} {t}"
    col = text_col if "(" in text_col else f"{t}.{text_col}"       # a column of t, or an expression over t

    def has(needle):
        sql, ps = _contains_sql(col, needle)
        params.extend(ps)
        return sql

    where += [has(needle) for needle in list(q.verify) + list(q.weak)]
    if q.alt:
        ors = []
        for expr, needles in q.alt:
            params += [expr] if expr else []
            held = [f"{t}.id IN (SELECT rowid FROM {fts_table} WHERE {fts_table} MATCH ?)"] if expr else []
            ors.append(" AND ".join(held + [has(needle) for needle in needles]))
        where.append("(" + " OR ".join(f"({o})" for o in ors) + ")")
    where += [f"NOT {has(needle)}" for needle in q.exclude]
    if q.exclude_fts:
        where.append(f"{t}.id NOT IN "
                     f"(SELECT rowid FROM {fts_table} WHERE {fts_table} MATCH ?)")
        params.append(q.exclude_fts)
    return frm, where, params


def _fold_map(s: str):
    """(casefold(s), owner) where owner[k] is the index in s of the character that produced folded
    character k ("ß" -> "ss" gives two folded characters owned by one original). Matching uses
    casefold (norm()), so snippets must find what the search found: "STRASSE" for "straße"."""
    folded = s.casefold()
    if len(folded) == len(s):           # no character folds to nothing, so each one folded to one
        return folded, range(len(s))
    out, owner = [], []
    for i, c in enumerate(s):
        f = c.casefold()
        out.append(f)
        owner.extend([i] * len(f))
    return "".join(out), owner


@functools.lru_cache(256)
def _pattern(text: str, spaced: bool, prefix: bool):
    """What finds a Mark in a folded text whose whitespace is single spaces: the truth's edge rule and bridge."""
    text = re.sub(r"\s+", " ", text)
    kinds = [_kind(c) for c in text]
    body = "".join(re.escape(c) + (" ?" if spaced and a == b == "N" else "")
                   for c, a, b in zip(text, kinds, kinds[1:] + [None]))
    return re.compile(("(?<![0-9a-z])" if kinds[0] == "L" else "") + body
                      + ("(?![0-9a-z])" if kinds[-1] == "L" and not prefix else ""))


def flatten(text: str) -> str:
    """The text as snippets show it: NFC, every run of whitespace one space."""
    return " ".join(unicodedata.normalize("NFC", text or "").split())


def occurrences(flat: str, marks) -> list:
    """Every (start, end, term) at which one of marks occurs in a flattened text, by end. A line break in the text reads
    as a space here, so a phrase across one is found although the search does not count it."""
    folded, owner = _fold_map(flat)
    out = set()
    for term, *look in {m[:4] for m in marks}:
        for hit in _pattern(*look).finditer(folded):
            k, e = hit.span()
            out.add((owner[k], owner[e - 1] + 1, term))
    return sorted(out, key=lambda o: (o[1], o[0], o[2]))


def best_window(found, width: int):
    """(terms, start, end) of the stretch of at most width characters that holds most different terms of
    occurrences(), then the shortest, then the first; (empty set, 0, 0) when none fits."""
    last, best, key = {}, (frozenset(), 0, 0), (0, 0)
    for a, b, term in found:            # by end: for a stretch that ends at b each term's latest start is the nearest
        last[term] = max(a, last.get(term, 0))
        starts = {t: s for t, s in last.items() if b - s <= width}
        if starts and (len(starts), min(starts.values()) - b) > key:
            key = len(starts), min(starts.values()) - b
            best = frozenset(starts), min(starts.values()), b
    return best


def shortfall(text: str, marks, relaxed: bool):
    """A sort key, best first: how far a row a search returned falls short of the query of marks. First the share of
    the terms it lacks, of the OR group it lacks least of: 0 unless the search was relaxed. Then, for a query without
    OR, how far apart the terms it holds stand: 0 within 20 characters, 1 within 60, 2 within 140, 3 within 300, 4
    within 620, 5 beyond or when the text does not hold them (a file name may)."""
    groups = {}
    for m in marks:
        groups.setdefault(m.group, set()).add(m.term)
    terms, *others = {frozenset(g) for g in groups.values()}      # the forms of one term make groups of the same terms
    if not relaxed and (others or len(terms) == 1):
        return 0.0, 0
    found = occurrences(flatten(text), marks)
    held = {term for *_, term in found}
    lacks = min(len(g - held) / len(g) for g in (terms, *others)) if relaxed else 0.0
    if others or relaxed and len(held) < 2:
        return lacks, 0
    near, a, b = best_window(found, 620)
    return lacks, int(math.log2(1 + (b - a - 1) / 20)) if len(near) == len(held if relaxed else terms) else 5


def highlight(message: str, marks, width: int = 140, mark=("[", "]")) -> str:
    """A snippet of at most width characters (the marks and "…" aside) that shows as many of the terms in marks (a
    Query's) as it can, each occurrence marked: the best_window(), or two of half the width when they show more.

    Rendered from the original message rather than FTS5's snippet(), which would return the bigram-mangled shadow
    column. Where occurrences overlap the longest is marked (no nested marks). Without an occurrence: the text's head,
    after its leading @mentions.
    """
    flat = flatten(message)
    found = occurrences(flat, marks) if flat and marks else []
    half = width // 2
    parts = [best_window(found, width)]
    if len(parts[0][0]) < len({term for *_, term in found}):
        first = best_window(found, half)
        second = best_window([o for o in found if o[2] not in first[0]], half)
        if len(first[0]) + len(second[0]) > len(parts[0][0]):
            parts, width = sorted((first, second), key=lambda w: w[1]), half
    if not found:
        lo = len(re.match(r"(?:@\S+(?: |$))*", flat).group())
        starts = [0 if lo >= len(flat) else lo]
    else:                               # min(found): every occurrence is longer than the width
        starts = [min(max(a - width // 3, min(a, b - width)), len(flat) - width)
                  for a, b in ([w[1:] for w in parts] if parts[0][0] else [min(found)[:2]])]
    out, end = "", 0
    for lo in starts:
        lo = max(end, lo)
        hi = min(len(flat), lo + width)
        shown, pos = [], lo
        for x, y, _ in sorted((o for o in found if lo <= o[0] and o[1] <= hi), key=lambda o: (o[0] - o[1], o[0])):
            if all(y <= p or x >= q for p, q in shown):
                shown.append((x, y))
        out += "…" * (lo > end)
        for x, y in sorted(shown):
            out += flat[pos:x] + mark[0] + flat[x:y] + mark[1]
            pos = y
        out += flat[pos:hi]
        end = hi
    return out + "…" * (end < len(flat))
