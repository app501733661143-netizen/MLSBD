#!/usr/bin/env python3
"""MLSBD scraper: mlsbd.co -> movies.json (Movie Capture format, multi-link).

Safety rules
- Existing items are never deleted; the file only grows / gets updated.
- If the site is down, blocked (Cloudflare) or returns suspicious data,
  the run aborts and the previous files stay untouched.
- Item IDs are permanent (movie_ids.json), starting at 800001.

Servers
- Server 1 = Pixeldrain direct link (no <Capture>), taken from the gdxfiles
  mirror listed on each savelinks page. Only video files are kept.
    pixeldrain.com/u/ID -> https://pixeldrain.com/api/file/ID?download
    pixeldrain.com/d/ID -> https://pixeldrain.com/api/filesystem/ID?attach
- Server 2 = multicloudlinks watch page + <Capture> (always kept as backup).
- Pixeldrain links are re-checked only every PX_RECHECK_DAYS (default 7),
  in small batches, so the sites are not loaded every day. A deleted file is
  dropped and Server 2 remains.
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
HOSTS, PXDB, ENTRIES = "hosts_cache.json", "pixeldrain.json", "entries.json"
HOSTS_PER_RUN = int(os.environ.get("HOSTS_PER_RUN", "1500"))   # savelinks pages re-read per run
GDX_PER_RUN = int(os.environ.get("GDX_PER_RUN", "800"))        # gdxfiles status checks per run
PX_PER_RUN = int(os.environ.get("PX_PER_RUN", "800"))          # pixeldrain alive checks per run
GDX_RETRY_H = float(os.environ.get("GDX_RETRY_HOURS", "24"))   # retry files not yet on pixeldrain
PX_RECHECK_DAYS = float(os.environ.get("PX_RECHECK_DAYS", "7"))
SMALL_THREADS = int(os.environ.get("SMALL_THREADS", "6"))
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
GDXRE = re.compile(r"https?://(?:www\.)?gdxfiles\.com/file/(\w+)")
PXRE = re.compile(r"https?://(?:www\.)?pixeldrain\.(?:com|net)/([ud])/(\w+)")
def resolve(code):
    """savelinks page -> (code, multicloud codes, {'gdx': [...], 'px': [...]})"""
    for a in range(3):
        try:
            r = S.get(f"https://savelinks.me/view/{code}", timeout=40)
            if r.status_code == 404: return code, [], {"gdx": [], "px": []}
            if r.status_code == 200 and "View Links" in r.text:
                t = r.text
                return code, list(dict.fromkeys(MCRE.findall(t))), {
                    "gdx": list(dict.fromkeys(GDXRE.findall(t))),
                    "px": list(dict.fromkeys(f"{k}:{i}" for k, i in PXRE.findall(t)))}
        except Exception: pass
        time.sleep(2 * (a + 1))
    return code, None, None    # unknown -> retry next run

# ---------- Pixeldrain (Server 1) ----------
def now(): return time.time()

def px_url(ref):
    kind, pid = ref.split(":", 1)
    if kind == "u": return f"https://pixeldrain.com/api/file/{pid}?download"
    return f"https://pixeldrain.com/api/filesystem/{pid}?attach"

VIDEO_EXT = (".mkv", ".mp4", ".avi", ".webm", ".mov", ".m4v", ".ts", ".flv", ".wmv", ".mpg", ".mpeg", ".3gp")
def px_check(ref):
    """'ok' = playable video, 'dead' = deleted / not a video, None = unknown (retry later)"""
    kind, pid = ref.split(":", 1)
    url = (f"https://pixeldrain.com/api/file/{pid}/info" if kind == "u"
           else f"https://pixeldrain.com/api/filesystem/{pid}?stat")
    for a in range(2):
        try:
            r = S.get(url, timeout=30)
            if r.status_code == 404: return ref, "dead"
            if r.status_code == 200:
                d = r.json()
                if kind == "d":
                    p = (d.get("path") or [{}])[d.get("base_index", 0)]
                    name, mime = p.get("name", ""), p.get("file_type", "")
                    if p.get("type") != "file": return ref, "dead"
                else:
                    name, mime = d.get("name", ""), d.get("mime_type", "")
                ok = mime.startswith("video/") or name.lower().endswith(VIDEO_EXT)
                return ref, ("ok" if ok else "dead")
        except Exception: pass
        time.sleep(3 * (a + 1))
    return ref, None

def gdx_status(gid):
    """ask gdxfiles if this file already has a Pixeldrain copy (read-only, never triggers uploads)"""
    try:
        r = S.get(f"https://gdxfiles.com/file/pixeldrain/{gid}/status", timeout=30,
                  headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"})
        if r.status_code == 404: return gid, "gone", ""
        d = r.json()
        st = d.get("status") or ""
        m = PXRE.search(d.get("download_url") or "")
        if st == "completed" and m: return gid, "completed", f"{m.group(1)}:{m.group(2)}"
        return gid, st or "unknown", ""
    except Exception:
        return gid, None, ""

def run_pool(fn, items, label, threads=SMALL_THREADS):
    out = []
    if not items: return out
    print(f"{label}: {len(items)}", flush=True)
    with cf.ThreadPoolExecutor(threads) as ex:
        for res in ex.map(fn, items):
            out.append(res)
            if time.time() - T0 > MAX_RUNTIME: break
    return out

def update_servers(entries_by_pid, hosts, pxdb, cache):
    """refresh gdxfiles ids, pixeldrain copies and pixeldrain liveness (small batches)."""
    gdb, live = pxdb.setdefault("gdx", {}), pxdb.setdefault("px", {})
    codes = list(dict.fromkeys(sl for ents in entries_by_pid.values() for _, sl in ents if cache.get(sl)))
    # a) savelinks pages that were cached before Server 1 existed
    need = [sl for sl in codes if sl not in hosts][:HOSTS_PER_RUN]
    for code, mc, h in run_pool(resolve, need, "savelinks host refresh"):
        if h is not None: hosts[code] = h
    # b) gdxfiles -> pixeldrain copy
    t = now()
    gids = list(dict.fromkeys(g for sl in codes for g in (hosts.get(sl) or {}).get("gdx", [])))
    todo = [g for g in gids if not gdb.get(g, {}).get("px")
            and t - gdb.get(g, {}).get("t", 0) > GDX_RETRY_H * 3600]
    todo.sort(key=lambda g: gdb.get(g, {}).get("t", 0))
    for gid, st, ref in run_pool(gdx_status, todo[:GDX_PER_RUN], "gdxfiles status"):
        if st is None: continue
        e = gdb.setdefault(gid, {}); e.update({"st": st, "t": now()})
        if ref and live.get(ref, {}).get("st") != "dead":
            e["px"] = ref; live.setdefault(ref, {"st": "new", "t": 0})
    # c) pixeldrain alive check: new links now, known links every PX_RECHECK_DAYS
    refs = list(dict.fromkeys([e["px"] for e in gdb.values() if e.get("px")] +
                              [r for sl in codes for r in (hosts.get(sl) or {}).get("px", [])]))
    for r in refs: live.setdefault(r, {"st": "new", "t": 0})
    due = [r for r in refs if live[r]["st"] == "new" or
           (live[r]["st"] == "ok" and t - live[r]["t"] > PX_RECHECK_DAYS * 86400)]
    due.sort(key=lambda r: (live[r]["st"] != "new", live[r]["t"]))
    dead = 0
    for ref, st in run_pool(px_check, due[:PX_PER_RUN], "pixeldrain check"):
        if st is None: continue
        live[ref] = {"st": st, "t": now()}
        if st == "dead":
            dead += 1
            for e in gdb.values():          # let gdxfiles offer a fresh copy later
                if e.get("px") == ref: e["px"] = ""; e["t"] = now()
    print("pixeldrain: ok", sum(1 for v in live.values() if v["st"] == "ok"), "| dead now", dead, flush=True)

def server1(sl, hosts, pxdb):
    h = hosts.get(sl) or {}
    refs = list(h.get("px", [])) + [pxdb["gdx"].get(g, {}).get("px", "") for g in h.get("gdx", [])]
    return [px_url(r) for r in dict.fromkeys(refs) if r and pxdb["px"].get(r, {}).get("st") == "ok"]

def build_link(entries, cache, hosts=None, pxdb=None):
    parts = []
    for label, sl in entries:
        codes = cache.get(sl) or []
        if not codes: continue                      # only items that are playable online
        px = server1(sl, hosts, pxdb) if hosts is not None else []
        for i, c in enumerate(codes):
            lab = label if i == 0 else f"{label} ({i+1})"
            if px:
                if i == 0:
                    for j, u in enumerate(px):
                        parts.append((f"{lab} Server 1" + (f" ({j+1})" if j else ""), u))
                parts.append((f"{lab} Server 2", WATCH.format(c) + SUFFIX))
            else:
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
    hosts = load(HOSTS, {})
    pxdb = load(PXDB, {"gdx": {}, "px": {}})
    entries = load(ENTRIES, {})                 # post_id -> [[label, savelinks code], ...]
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
            code, res, h = f.result()
            if res is not None: cache[code] = res; hosts[code] = h
            done += 1
            if done % 2000 == 0:
                print("resolved", done, "/", len(need), flush=True); save(CACHE, cache)
            if time.time() - T0 > MAX_RUNTIME:
                print("time budget reached, continuing next run"); ex.shutdown(cancel_futures=True); break

    # items saved before entries.json existed: read their posts once (100 per request)
    miss = [pid for pid in ids if pid not in entries and pid not in pending]
    for i in range(0, len(miss), 100):
        try:
            r = S.get(API, params={"include": ",".join(miss[i:i+100]), "per_page": 100,
                                   "_fields": "id,date,modified,link,title,content"}, timeout=90)
            for p in (r.json() if r.status_code == 200 else []):
                entries[str(p["id"])] = parse_post(p)["entries"]
        except Exception as e: print("entries backfill:", str(e)[:80])
    for pid, pp in pending.items(): entries[pid] = pp["entries"]
    update_servers({p: e for p, e in entries.items() if p in ids or p in pending}, hosts, pxdb, cache)

    next_id = max([int(v) for v in ids.values()] + [ID_START - 1]) + 1
    added = updated = 0
    for pid, pp in list(pending.items()):
        unresolved = [sl for _, sl in pp["entries"] if sl not in cache]
        link = build_link(pp["entries"], cache, hosts, pxdb)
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
    # refresh Server 1 / Server 2 on every existing item
    relinked = 0
    for pid, it in by_id.items():
        if pid in pending or pid not in entries: continue
        link = build_link(entries[pid], cache, hosts, pxdb)
        if link and link != it.get("link"): it["link"] = link; relinked += 1
    print("links refreshed:", relinked)
    out = list(by_id.values())
    for it in out:
        if "_d" not in it:
            it["_d"] = datetime.strptime(it["date"], "%d-%b-%Y %I:%M:%S%p").isoformat() if it.get("date") else ""
    out.sort(key=lambda x: (x["_d"], int(x["id"])), reverse=True)
    for it in out: it.pop("_d", None)
    if len(out) < len(old):
        abort(f"output shrank {len(old)} -> {len(out)}")
    save(OUT, out); save(IDS, ids); save(CACHE, cache)
    save(HOSTS, hosts); save(PXDB, pxdb); save(ENTRIES, entries)
    state.update({"last_modified": newest_mod, "pending": pending, "last_run": datetime.now(timezone.utc).isoformat(),
                  "items": len(out)})
    save(STATE, state)
    print(f"done: {len(out)} items (+{added} new, {updated} updated), pending {len(pending)}")

if __name__ == "__main__":
    main()
