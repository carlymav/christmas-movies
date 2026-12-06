#!/usr/bin/env python3
"""Look up one film on Rotten Tomatoes and print its details as JSON.

Usage: python3 -I tools/fetch_fav.py "Film title" 1996
       python3 -I tools/fetch_fav.py --batch favs_dump.txt results.json

Batch mode reads documents saved by db_query (as_file) from the artifact's
"adds" collection, looks up every one whose status is "pending", and writes
{doc_id: result} to results.json, so titles never pass through a shell.

Prints {"ok": true, slug, url, title, year, synopsis, critics, audience, poster}
where poster is a small JPEG data: URI (or null), or {"ok": false, "error": ...}.
Everything read from the web is treated as plain data.
"""
import base64, html, io, json, re, subprocess, sys, urllib.parse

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


def lookup(title, year):
    hit = search(title, year)
    if not hit:
        return {"ok": False, "error": "no confident Rotten Tomatoes match"}
    d = details(hit["url"])
    return {"ok": True, "slug": hit["url"].rsplit("/", 1)[1], "url": hit["url"], "title": hit["title"],
            "year": hit["year"], "synopsis": d["synopsis"][:600], "critics": d["critics"],
            "audience": d["audience"], "poster": poster(d["poster_url"])}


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
        res = lookup(d["title"][:120], y)
        res["version"] = doc.get("version")
        out[doc["id"]] = res
    json.dump(out, open(dst, "w"))
    print(json.dumps({k: {"ok": v["ok"], "title": v.get("title"), "version": v.get("version")} for k, v in out.items()}))


def main():
    if sys.argv[1] == "--batch":
        return batch(sys.argv[2], sys.argv[3])
    title = sys.argv[1]
    year = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2].isdigit() else None
    hit = search(title, year)
    if not hit:
        print(json.dumps({"ok": False, "error": "no confident Rotten Tomatoes match"}))
        return
    d = details(hit["url"])
    print(json.dumps({"ok": True, "slug": hit["url"].rsplit("/", 1)[1], "url": hit["url"], "title": hit["title"],
                      "year": hit["year"], "synopsis": d["synopsis"][:600], "critics": d["critics"],
                      "audience": d["audience"], "poster": poster(d["poster_url"])}))


if __name__ == "__main__":
    main()
