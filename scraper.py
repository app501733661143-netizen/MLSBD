#!/usr/bin/env python3
"""MLSBD scraper: mlsbd.co -> movies.json (Movie Capture format, multi-link).

Safety rules
- Existing items are never deleted; the file only grows / gets updated.
- If the site is down, blocked (Cloudflare) or returns suspicious data,
  the run aborts and the previous files stay untouched.
- Item IDs are permanent (movie_ids.json), starting at 800001.
"""
import concurrent.futures as cf, html, json, os, re, sys, time
from datetime import datetime, timezone
import requests
from bs4 import BeautifulSoup

SITE = "https://mlsbd.co"
API = SITE + "/wp-json/wp/v2/posts"
ID_START = 800001
SUFFIX = "<Capture>"
WATCH = "https://new3.multicloudlinks.com/watch/{}"
OUT, IDS, CACHE, STATE = "movies.json", "movie_ids.json", "savelinks_cache.json", "state.json"
MAX_PAGES = int(os.environ.get("MAX_PAGES") or 0)
MAX_RUNTIME = int(os.environ.get("MAX_RUNTIME", "19800"))   # seconds (5.5 h)
THREADS = int(os.environ.get("THREADS", "16"))
FULL = os.environ.get("FULL_SCAN", "") == "1"
T0 = time.time()

S = requests.Session()
S.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"})
S.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=THREADS + 4))

def load(fn, default):
    try:
        with open(fn, encoding="utf-8") as f: return json.load(f)
    except Exception: return default

def save(fn, data):
    tmp = fn + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f: json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, fn)

def abort(msg):
    print("ABORT (previous files kept):", msg); sys.exit(0)

# ---------- WordPress API ----------
def api_page(page, after=None):
    params = {"per_page": 100, "page": page, "orderby": "modified", "order": "desc",
              "_fields": "id,date,modified,link,title,content"}
    if after: params["modified_after"] = after
    for a in range(5):
        try:
            r = S.get(API, params=params, timeout=90)
            if r.status_code == 400 and page > 1: return [], 0   # past last page
            ct = r.headers.get("content-type", "")
            if r.status_code == 200 and "json" in ct:
                d = r.json()
                if isinstance(d, list): return d, int(r.headers.get("X-WP-TotalPages", "0") or 0)
            last = f"HTTP {r.status_code} {ct}"
        except Exception as e: last = str(e)[:100]
        time.sleep(5 * (a + 1))
    raise RuntimeError(f"page {page}: {last}")

# ---------- post parsing ----------
QRE = re.compile(r"(\d{3,4}p|4k|2160p)", re.I)
def parse_post(p):
    soup = BeautifulSoup(p["content"]["rendered"], "html.parser")
    title = html.unescape(p["title"]["rendered"]).strip()
    title = re.sub(r"\s*[-–]?\s*Download\s*(&|and)\s*Watch\s*Online\s*$", "", title, flags=re.I).strip(" -–")
    img = ""
    pic = soup.select_one(".poster img") or soup.find("img")
    if pic: img = pic.get("src") or pic.get("data-src") or ""
    det = []
    misc = soup.select_one(".misc")
    sections = [t for t in soup.select(".post-section-title.download")]
    is_series = len(sections) > 1 or bool(re.search(r"S\d{1,2}E\d|Season|Episode|EP\d", title, re.I))
    det.append("Type: " + ("Series" if is_series else "Movie"))
    for key, lab in (("Language", "Language"), ("Quality", "Quality"), ("Size", "Size")):
        m = soup.find("strong", string=re.compile(r"^\s*%s\s*:" % key))
        if m and m.next_sibling:
            v = str(m.next_sibling).strip(" :\n")
            if v: det.append(f"{lab}: {html.unescape(v)}")
    if misc:
        v = misc.get_text(" ", strip=True)
        if v: det.append("Info: " + re.sub(r"\s+", " ", v))
    m = soup.find("strong", string=re.compile(r"Cast"))
    if m and m.next_sibling:
        v = str(m.next_sibling).strip(" :\n")
        if v: det.append("Cast: " + html.unescape(v))
    story = soup.select_one(".storyline")
    st = ""
    if story:
        st = re.sub(r"^\s*Storyline\s*:\s*", "", story.get_text(" ", strip=True))
    details = "\n".join(det) + (("\n\n" + st) if st else "")
    # ordered savelinks buttons with labels
    entries, seen, section = [], set(), ""
    for el in soup.find_all(["div", "a"]):
        cls = el.get("class") or []
        if el.name == "div" and "post-section-title" in cls:
            t = el.get_text(" ", strip=True)
            section = re.sub(r"^\s*Download\s*Now\s*", "", t, flags=re.I).strip(" -:")
            continue
        if el.name != "a": continue
        href = el.get("href", "")
        m = re.search(r"savelinks\.me/view/(\w+)", href)
        if not m or m.group(1) in seen: continue
        seen.add(m.group(1))
        txt = el.get_text(" ", strip=True)
        q = QRE.search(txt)
        q = q.group(1) if q else ("Watch" if "watch" in cls else txt[:30])
        label = f"{section} {q}".strip() if is_series and section else q
        entries.append((label, m.group(1)))
    return {"title": title, "img": img, "details": details, "entries": entries}

# ---------- savelinks -> multicloudlinks ----------
MCRE = re.compile(r"https?://[a-z0-9]*\.?multicloudlinks\.com/(?:view|watch)/(\w+)")
def resolve(code):
    for a in range(3):
        try:
            r = S.get(f"https://savelinks.me/view/{code}", timeout=40)
            if r.status_code == 404: return code, []
            if r.status_code == 200 and "View Links" in r.text:
                return code, list(dict.fromkeys(MCRE.findall(r.text)))
        except Exception: pass
        time.sleep(2 * (a + 1))
    return code, None    # unknown -> retry next run

def build_link(entries, cache):
    parts = []
    for label, sl in entries:
        codes = cache.get(sl) or []
        for i, c in enumerate(codes):
            lab = label if i == 0 else f"{label} ({i+1})"
            parts.append((lab, WATCH.format(c) + SUFFIX))
    # drop duplicate URLs (e.g. "Watch Online" button = same file)
    out, seen = [], set()
    for lab, u in parts:
        if u in seen: continue
        seen.add(u); out.append((lab, u))
    if not out: return ""
    if len(out) == 1: return out[0][1]
    return ",)".join(f"{lab},,{u}" for lab, u in out)

def fmt_date(s):
    try:
        d = datetime.fromisoformat(s)
        return d.strftime("%d-%b-%Y %I:%M:%S") + d.strftime("%p").lower()
    except Exception: return s

def main():
    old = load(OUT, [])
    ids = load(IDS, {})
    cache = load(CACHE, {})
    state = load(STATE, {})
    pending = state.get("pending", {})          # post_id -> parsed post waiting for links
    by_id = {}
    rev = {v: k for k, v in ids.items()}
    for it in old:
        pid = rev.get(it["id"])
        if pid: by_id[pid] = it

    after = None if (FULL or not state.get("last_modified")) else state["last_modified"]
    print("mode:", "full" if not after else f"incremental since {after}")
    first, total_pages = api_page(1, after)
    if not after and not MAX_PAGES and total_pages < max(1, len(ids) // 200):
        abort(f"site reports only {total_pages} pages")
    posts, page = list(first), 1
    if MAX_PAGES: total_pages = min(total_pages, MAX_PAGES)
    while page < total_pages:
        page += 1
        try: d, _ = api_page(page, after)
        except Exception as e: abort(str(e))
        if not d: break
        posts += d
        if page % 25 == 0: print("pages", page, "/", total_pages, flush=True)
    print("posts fetched:", len(posts))
    newest_mod = max([p["modified"] for p in posts], default=state.get("last_modified"))

    for p in posts:
        pp = parse_post(p)
        if not pp["entries"]: continue
        pp["date"] = p["date"]; pp["link_page"] = p["link"]
        pending[str(p["id"])] = pp

    # resolve unknown savelinks codes (time-boxed)
    need = list(dict.fromkeys(sl for pp in pending.values() for _, sl in pp["entries"] if sl not in cache))
    print("savelinks to resolve:", len(need), flush=True)
    done = 0
    with cf.ThreadPoolExecutor(THREADS) as ex:
        futs = []
        for sl in need:
            futs.append(ex.submit(resolve, sl))
        for f in cf.as_completed(futs):
            code, res = f.result()
            if res is not None: cache[code] = res
            done += 1
            if done % 2000 == 0:
                print("resolved", done, "/", len(need), flush=True); save(CACHE, cache)
            if time.time() - T0 > MAX_RUNTIME:
                print("time budget reached, continuing next run"); ex.shutdown(cancel_futures=True); break

    next_id = max([int(v) for v in ids.values()] + [ID_START - 1]) + 1
    added = updated = 0
    for pid, pp in list(pending.items()):
        unresolved = [sl for _, sl in pp["entries"] if sl not in cache]
        link = build_link(pp["entries"], cache)
        if not link:
            if not unresolved: pending.pop(pid)       # confirmed: no online link
            continue
        if pid not in ids:
            ids[pid] = str(next_id); next_id += 1; added += 1
        else: updated += 1
        prev = by_id.get(pid, {})
        by_id[pid] = {"id": ids[pid], "title": pp["title"], "details": pp["details"],
                      "img": pp["img"] or prev.get("img", ""), "link": link,
                      "date": fmt_date(pp["date"]), "_d": pp["date"]}
        if not unresolved: pending.pop(pid)
    out = list(by_id.values())
    for it in out:
        if "_d" not in it:
            it["_d"] = datetime.strptime(it["date"], "%d-%b-%Y %I:%M:%S%p").isoformat() if it.get("date") else ""
    out.sort(key=lambda x: (x["_d"], int(x["id"])), reverse=True)
    for it in out: it.pop("_d", None)
    if len(out) < len(old):
        abort(f"output shrank {len(old)} -> {len(out)}")
    save(OUT, out); save(IDS, ids); save(CACHE, cache)
    state.update({"last_modified": newest_mod, "pending": pending, "last_run": datetime.now(timezone.utc).isoformat(),
                  "items": len(out)})
    save(STATE, state)
    print(f"done: {len(out)} items (+{added} new, {updated} updated), pending {len(pending)}")

if __name__ == "__main__":
    main()
