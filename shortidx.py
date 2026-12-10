#!/usr/bin/env python3
"""Adds `fts2`: a contentless index for 2-character queries.
CJK / Thai / etc. runs are expanded into overlapping bigrams; other scripts stay as words.
A second column `meta` holds filter tokens (see meta_tokens) like the trigram index does.
Usage: shortidx.py [db]   (also imported by build_index.py and server.py)"""
import os, re, sqlite3, sys, time

NOSPACE = "฀-໿က-႟ក-៿぀-ヿ㐀-䶿一-鿿豈-﫿가-힯ｦ-ﾟ"
RUN = re.compile(f"[{NOSPACE}]+")

def bigrams(m):
    s = m.group(0)
    if len(s) == 1:
        return " " + s + " "
    return " " + " ".join(s[i:i + 2] for i in range(len(s) - 1)) + " "

def to_tokens(text):
    return RUN.sub(bigrams, text)

def query_token(term):
    """2-char term -> FTS5 string literal for fts2"""
    return '"' + to_tokens(term).strip().replace('"', '""') + '"'

def slug(s):
    return re.sub(r"[^0-9a-z]", "", (s or "").lower())

# filter tokens for fts2 (unicode61 tokenizer → plain alnum words with an unlikely prefix)
def m_lang(v): return "qqzl" + slug(v)
def m_country(v): return "qqzc" + slug(v)
def m_role(v): return f"qqzr{int(v)}"
def m_warn(v): return "qqzw" + (slug(v) or "none")

def meta_tokens(language, country, role, warnings):
    ws = [w for w in (warnings or "").split(",") if w] or [""]
    return " ".join([m_lang(language), m_country(country), m_role(role)] + [m_warn(w) for w in ws])

def build(db, log=print):
    t0 = time.time()
    db.executescript("""
    DROP TABLE IF EXISTS fts2;
    CREATE VIRTUAL TABLE fts2 USING fts5(text, meta, content='', detail=none, columnsize=0,
      tokenize='unicode61 remove_diacritics 2');
    """)
    cur = db.execute("SELECT t.rowid, t.text, c.language, c.country, t.role, c.warnings "
                     "FROM turns t JOIN convs c ON c.rowid = t.conv")
    n = 0
    while True:
        rows = cur.fetchmany(50000)
        if not rows:
            break
        db.executemany("INSERT INTO fts2(rowid, text, meta) VALUES(?, ?, ?)",
                       ((r, to_tokens(t or ""), meta_tokens(l, c, ro, w)) for r, t, l, c, ro, w in rows))
        n += len(rows)
        log(f"\rshort index {n:,} turns  {time.time()-t0:.0f}s", end="", flush=True)
    db.execute("INSERT INTO fts2(fts2) VALUES('optimize')")
    db.commit()
    log(f"\nshort index done in {time.time()-t0:.0f}s")

if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "transcripts.db")
    db = sqlite3.connect(path)
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-1000000;")
    build(db)
    db.close()
