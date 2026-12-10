#!/usr/bin/env python3
"""JSONL -> SQLite (FTS5 trigram) index. Usage: build_index.py <transcripts.jsonl> [out.db]"""
import json, os, re, sqlite3, sys, time

src = sys.argv[1]
out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "transcripts.db")
os.makedirs(os.path.dirname(out), exist_ok=True)
tmp = out + ".building"
for p in (tmp, tmp + "-journal", tmp + "-wal"):
    if os.path.exists(p):
        os.remove(p)

db = sqlite3.connect(tmp)
db.executescript("""
PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-1000000; PRAGMA temp_store=MEMORY;
CREATE TABLE convs(rowid INTEGER PRIMARY KEY, id TEXT NOT NULL, country TEXT, language TEXT,
  n_turns INT, user_chars INT, warnings TEXT, preview TEXT);
CREATE TABLE turns(rowid INTEGER PRIMARY KEY, conv INT NOT NULL, idx INT, role INT, text TEXT);
CREATE TABLE questions(q INTEGER PRIMARY KEY, question TEXT, list TEXT, UNIQUE(question, list));
CREATE TABLE tags(conv INT NOT NULL, q INT, path TEXT, depth INT, main INT);
CREATE TABLE meta(k TEXT PRIMARY KEY, v TEXT);
""")

qids = {}
def qid(question, lst):
    k = (question, lst)
    if k not in qids:
        qids[k] = len(qids) + 1
        db.execute("INSERT INTO questions VALUES(?,?,?)", (qids[k], question, lst))
    return qids[k]

t0 = time.time()
conv_rows, turn_rows, tag_rows = [], [], []
turn_id = 0
def flush():
    db.executemany("INSERT INTO convs VALUES(?,?,?,?,?,?,?,?)", conv_rows)
    db.executemany("INSERT INTO turns VALUES(?,?,?,?,?)", turn_rows)
    db.executemany("INSERT INTO tags VALUES(?,?,?,?,?)", tag_rows)
    conv_rows.clear(); turn_rows.clear(); tag_rows.clear()

_ID = re.compile(rb'"id"\s*:\s*"([^"]*)"')

def lines_by_id(path):
    """The source file is grouped by language/country. Yield lines in id order instead,
    so unfiltered lists and search hits come out mixed rather than Amharic-first."""
    offsets = []
    with open(path, "rb") as f:
        pos = 0
        for line in f:
            m = _ID.search(line, 0, 200)
            offsets.append((m.group(1) if m else b"", pos))
            pos += len(line)
    offsets.sort()
    print(f"indexed {len(offsets):,} line offsets in {time.time()-t0:.0f}s", flush=True)
    with open(path, "rb") as f:
        for _, off in offsets:
            f.seek(off)
            yield f.readline().decode("utf-8")

if True:
    for n, line in enumerate(lines_by_id(src), 1):
        d = json.loads(line)
        turns = d.get("turns") or []
        user_chars, preview = 0, ""
        for i, t in enumerate(turns):
            turn_id += 1
            role = 1 if t.get("role") == "user" else 0
            text = t.get("text") or ""
            turn_rows.append((turn_id, n, t.get("idx", i + 1), role, text))
            if role:
                user_chars += len(text)
                # first substantive user answer (skip "yes"/"ready" style replies)
                if not preview and len(text) >= 25:
                    preview = text[:240]
        seen = set()
        for tg in d.get("tags") or []:
            path = tg.get("path") or []
            key = (tg.get("question"), tg.get("list"), tuple(path))
            if key in seen:
                continue
            seen.add(key)
            tag_rows.append((n, qid(tg.get("question"), tg.get("list")), " › ".join(path), len(path),
                             1 if tg.get("rank") == "main" else 0))
        warns = d.get("content_warnings") or []
        conv_rows.append((n, d.get("id"), d.get("country"), d.get("language"), len(turns), user_chars,
                          ",".join(map(str, warns)), preview))
        if n % 5000 == 0:
            flush()
            print(f"\rloaded {n:,} convs  {time.time()-t0:.0f}s", end="", flush=True)
flush()
print(f"\nloaded all in {time.time()-t0:.0f}s; building secondary indexes...", flush=True)

db.executescript("""
CREATE INDEX turns_conv ON turns(conv, idx);
CREATE UNIQUE INDEX convs_id ON convs(id);
CREATE INDEX convs_country ON convs(country);
CREATE INDEX convs_language ON convs(language);
CREATE INDEX tags_path ON tags(q, path, conv);
CREATE INDEX tags_conv ON tags(conv);
CREATE TABLE tag_counts AS SELECT q, path, depth, count(DISTINCT conv) AS n FROM tags GROUP BY q, path;
""")
print(f"secondary done {time.time()-t0:.0f}s; building full-text index (slow)...", flush=True)
db.executescript("""
-- `meta` carries filter tokens (language / country / role / warnings) so that a common word
-- combined with a rare filter is resolved inside the index instead of scanning millions of hits.
CREATE VIEW fts_src AS SELECT t.rowid AS rid, t.text AS text,
  ('‹l:' || c.language || '› ‹c:' || c.country || '› ‹r:' || t.role || '›' ||
   CASE WHEN c.warnings = '' THEN ' ‹w:none›' ELSE ' ‹w:' || replace(c.warnings, ',', '› ‹w:') || '›' END) AS meta
  FROM turns t JOIN convs c ON c.rowid = t.conv;
CREATE VIRTUAL TABLE fts USING fts5(text, meta, content='fts_src', content_rowid='rid',
  tokenize='trigram remove_diacritics 1', columnsize=0);
INSERT INTO fts(fts) VALUES('rebuild');
INSERT INTO fts(fts) VALUES('optimize');
""")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shortidx
shortidx.build(db)
db.execute("INSERT INTO meta VALUES('source', ?), ('built', ?)", (os.path.abspath(src), time.strftime("%Y-%m-%d %H:%M")))
db.commit()
db.execute("ANALYZE")
db.commit()
db.close()
os.replace(tmp, out)
print(f"done in {time.time()-t0:.0f}s -> {out} ({os.path.getsize(out)/1e9:.2f} GB)")
