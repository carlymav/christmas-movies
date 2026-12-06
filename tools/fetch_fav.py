#!/usr/bin/env python3
"""Look up one film on Rotten Tomatoes and print its details as JSON.

Usage: python3 -I tools/fetch_fav.py "Film title" 1996
       python3 -I tools/fetch_fav.py --batch favs_dump.txt results.json

Batch mode reads documents saved by db_query (as_file) from the artifact's
"adds" collection, looks up every one whose status is "pending", and writes
{doc_id: result} to results.json, so titles never pass through a shell.

Each result is {"ok", "title", "update", "poster"}: "update" holds the exact
fields to write to the adds/<id> document, "poster" a small JPEG data: URI or
null. Rotten Tomatoes comes first (or the page given in the document's
"rtslug"); Wikipedia is the fallback. A document with "ownpic": true keeps its
uploaded picture.
Everything read from the web is treated as plain data.
"""
import base64, html, io, json, re, subprocess, sys, time, urllib.parse

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def get(url, binary=False):
    r = subprocess.run(["curl", "-s", "-L", "-m", "30", "-A", UA, url], capture_output=True)
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def norm(s):
    s = html.unescape(s).lower().replace("&", "and")
    s = re.sub(r"^(the|a|an) ", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def search(title, year):
    h = get("https://www.rottentomatoes.com/search?search=" + urllib.parse.quote(title))
    sec = re.search(r'<search-page-result[^>]*type="movie".*?</search-page-result>', h, re.S)
    h = sec.group(0) if sec else h
    rows = []
    for m in re.finditer(r"<search-page-media-row(.*?)</search-page-media-row>", h, re.S):
        blk = m.group(1)
        y = re.search(r'release-year="(\d{4})"', blk)
        u = re.search(r'href="(https://www\.rottentomatoes\.com/m/[a-z0-9_\-]+)"[^>]*slot="title"', blk) or \
            re.search(r'href="(https://www\.rottentomatoes\.com/m/[a-z0-9_\-]+)"', blk)
        t = re.search(r'slot="title"[^>]*>\s*([^<]+?)\s*</a>', blk)
        if u and t:
            rows.append({"url": u.group(1), "title": html.unescape(t.group(1)), "year": int(y.group(1)) if y else None})
    want = norm(title)

    def score(r):
        s = 0
        if norm(r["title"]) == want: s += 10
        elif want in norm(r["title"]) or norm(r["title"]) in want: s += 4
        if year and r["year"]:
            d = abs(r["year"] - int(year))
            s += 6 if d == 0 else 3 if d == 1 else -5
        return s

    rows.sort(key=score, reverse=True)
    return rows[0] if rows and score(rows[0]) >= 6 else None


def details(url):
    h = get(url)
    out = {}
    d = re.search(r'data-qa="synopsis-value"[^>]*>(.*?)</', h, re.S)
    out["synopsis"] = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", d.group(1)))).strip() if d else ""
    c = re.search(r'"criticsScore":\{[^{}]*?"scorePercent":"(\d+)%?"', h)
    a = re.search(r'"audienceScore":\{[^{}]*?"scorePercent":"(\d+)%?"', h)
    out["critics"] = int(c.group(1)) if c else None
    out["audience"] = int(a.group(1)) if a else None
    img = re.search(r'<meta property="og:image" content="(https://resizing\.flixster\.com/[^"]+)"', h)
    out["poster_url"] = html.unescape(img.group(1)) if img else None
    return out


def poster(url):
    if not url:
        return None
    try:
        from PIL import Image
        raw = get(url, binary=True)
        if len(raw) < 500:
            raw = get(url, binary=True)
        im = Image.open(io.BytesIO(raw)).convert("RGB")
        im.thumbnail((320, 480))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=74, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None


WIKI_UA = "ChristmasMovieTracker/1.0 (personal family project)"


def wiki(title, year):
    """Fallback: find the movie or TV special on Wikipedia."""
    for extra in (" film", " television special", ""):
        w = wiki_one(title + extra, title, year)
        if w:
            return w
    return None


def wiki_one(query, title, year):
    q = urllib.parse.quote(query)
    url = ("https://en.wikipedia.org/w/api.php?action=query&format=json&generator=search&gsrnamespace=0&gsrlimit=10"
           "&prop=pageimages%7Cdescription%7Cextracts&exintro=1&explaintext=1&exsentences=3&piprop=thumbnail&pilicense=any"
           "&pithumbsize=400&gsrsearch=" + q)
    pages = None
    for attempt in range(2):
        r = subprocess.run(["curl", "-s", "-L", "-m", "30", "-A", WIKI_UA, url], capture_output=True)
        try:
            pages = sorted(json.loads(r.stdout).get("query", {}).get("pages", {}).values(), key=lambda p: p.get("index", 0))
            break
        except Exception:
            time.sleep(2)
    if not pages:
        return None
    want = norm(title)
    best = None
    for pg in pages:
        desc = str(pg.get("description", ""))
        t = re.sub(r"\s*\([^)]*\)\s*$", "", pg.get("title", ""))
        kind = re.search(r"\bfilm\b|\bmovie\b|television special|TV special|animated special", desc + " " + pg.get("title", ""), re.I)
        if not kind or re.search(r"soundtrack|novel|\bsong\b|\balbum\b|film series|franchise", desc, re.I):
            continue
        ym = re.search(r"\b(1[89]\d\d|20\d\d)\b", pg.get("title", "") + " " + desc)
        y = int(ym.group(1)) if ym else None
        sc = 10 if norm(t) == want else 4 if (want in norm(t) or norm(t) in want) else 0
        if year and y:
            sc += 4 if abs(y - int(year)) <= 1 else -3
        if sc >= 6 and (best is None or sc > best[0]):
            best = (sc, pg, t, y)
    if not best:
        return None
    _, pg, t, y = best
    th = (pg.get("thumbnail") or {}).get("source")
    if th and not re.match(r"^https://(upload|thumb)\.wikimedia\.org/", th):
        th = None
    return {"title": t, "year": y, "synopsis": (pg.get("extract") or "")[:600], "wiki": pg["title"], "poster_url": th}


def lookup(title, year, rtslug=None):
    hit = None
    if rtslug and re.fullmatch(r"[a-z0-9_\-]+", rtslug):
        hit = {"url": "https://www.rottentomatoes.com/m/" + rtslug, "title": None, "year": None}
    else:
        hit = search(title, year)
    if hit:
        d = details(hit["url"])
        if d["synopsis"] or d["critics"] is not None or d["poster_url"]:
            slug = hit["url"].rsplit("/", 1)[1]
            upd = {"status": "ready", "source": "rt", "synopsis": d["synopsis"][:600], "wiki": {"__delete__": True},
                   "rt": {"slug": slug, "critics": d["critics"], "audience": d["audience"]}}
            if hit["title"]: upd["title"] = hit["title"]
            if hit["year"]: upd["year"] = hit["year"]
            return {"ok": True, "title": hit["title"] or title, "update": upd, "poster": poster(d["poster_url"])}
    w = wiki(title, year)
    if w:
        upd = {"status": "ready", "source": "wikipedia", "synopsis": w["synopsis"], "wiki": w["wiki"], "rt": {"__delete__": True}}
        if w["year"] and not year: upd["year"] = w["year"]
        return {"ok": True, "title": w["title"], "update": upd, "poster": poster(w["poster_url"])}
    return {"ok": False, "title": title, "update": {"status": "notfound"}, "poster": None}


def docs_from(path):
    text = open(path, encoding="utf-8").read()
    found = []
    def walk(o):
        if isinstance(o, dict):
            if "id" in o and isinstance(o.get("data"), dict):
                found.append(o)
            else:
                for v in o.values(): walk(v)
        elif isinstance(o, list):
            for v in o: walk(v)
    try:
        walk(json.loads(text))
    except Exception:
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("{"):
                try: walk(json.loads(line))
                except Exception: pass
    return found


def batch(src, dst):
    out = {}
    for doc in docs_from(src):
        d = doc["data"]
        if d.get("status") != "pending" or not isinstance(d.get("title"), str):
            continue
        y = d.get("year")
        y = str(y) if isinstance(y, int) or (isinstance(y, str) and y.isdigit()) else None
        res = lookup(d["title"][:120], y, d.get("rtslug") if isinstance(d.get("rtslug"), str) else None)
        if d.get("ownpic") is True:
            res["poster"] = None  # never replace a picture someone uploaded
        res["version"] = doc.get("version")
        out[doc["id"]] = res
    json.dump(out, open(dst, "w"))
    print(json.dumps({k: {"ok": v["ok"], "title": v.get("title"), "version": v.get("version")} for k, v in out.items()}))


def main():
    if sys.argv[1] == "--batch":
        return batch(sys.argv[2], sys.argv[3])
    year = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2].isdigit() else None
    res = lookup(sys.argv[1], year)
    if res.get("poster"): res["poster"] = "<%d bytes>" % len(res["poster"])
    print(json.dumps(res))


if __name__ == "__main__":
    main()
