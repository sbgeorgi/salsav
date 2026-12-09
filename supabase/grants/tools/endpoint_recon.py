"""Endpoint recon: find how the edge function can read a funder's LIVE opportunities, not just its landing page.

python supabase/grants/tools/endpoint_recon.py URL [--name "Funder"] [--no-chrome] [--no-templates] [--out report.json]
python supabase/grants/tools/endpoint_recon.py --rebuild-templates   (regenerates collect/templates.json from verified cfgs, offline)

Run this for EVERY new funder before registering it (the discovery swarm's "probe" stage), and for any funder whose
refresh returns thin text or errors. It never guesses: every proposed adapter_config is replayed with a plain HTTP client
(no cookies, same as the edge function) and only kept when it returns real items.

Stages
  A  plain fetch of the page: text length, <link rel=alternate> feeds, robots Sitemap:, embedded JSON (__NEXT_DATA__, ld+json)
  B  headless Chrome on port 9333 (the signed-in SEO profile browser, `python tools/browser.py up` in nomadswipe-growth):
     loads the page, records every XHR/fetch/JSON/XML response, rendered text length
  C  replay candidates (A+B+common CMS paths) with plain urllib; a candidate passes when it parses to a list of >=2 dicts
     with a title-like field. Emits a ready `adapter`, `feed_url`, `adapter_config` (json_api) or rss.
  A json_api/feed candidate must ALSO pass the opportunity gate (>=30% of first 10 items match grant/funding/call/... or a
  deadline field is populated); blog/news/generic lists, token/session URLs and cookie-only endpoints go to `rejected_candidates`.
  WordPress: generic posts/pages are not probed; only opportunity-ish custom post types (/wp-json/wp/v2/types) are, and
  `wp_page_text_len` reports the page's full text length from /wp-json/wp/v2/pages?slug= (evidence, never a proposal).
  EU Funding & Tenders topic-details URLs -> verdict eu_ft with a live-verified SEDIA `query` (terms on identifier).
Verdict: one of  rss | json_api | eu_ft | html_ok | needs_render | blocked | none  plus `confidence`, `why` and `evidence`.
  html_ok      plain text >= 1500 chars (and rendered < 2x plain) -> adapter html (edge function reads it as is)
  needs_render only Chrome sees the content and no endpoint was found -> keep adapter html, flag `render_only` (a Chrome
               ingest job, not the edge function, must feed it) - say so in the funder's notes, never claim live coverage.
"""
import argparse, html, json, os, random, re, subprocess, sys, tempfile, time, urllib.parse, urllib.request, uuid
from html.parser import HTMLParser

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36 SALSAV-grants-recon"
JUNK = re.compile(r"google-analytics|googletagmanager|doubleclick|facebook|hotjar|clarity\.ms|segment\.|sentry|newrelic|"
                  r"cookiebot|onetrust|fonts\.|gstatic|recaptcha|linkedin\.com|twitter|tiktok|optimizely|hubspot|"
                  r"/collect\b|/beacon|/pixel|consent|adobedtm|akamai|cloudflare", re.I)
TITLEY = ("title", "name", "headline", "label", "heading", "subject")
URLY = ("url", "link", "permalink", "href", "slug", "path", "uri")
DESCY = ("description", "summary", "excerpt", "teaser", "abstract", "body", "content", "synopsis")
DEADY = ("deadline", "closedate", "close_date", "closing", "enddate", "end_date", "due", "duedate", "expires", "closedate")
OPP = re.compile(r"grant|call for|funding|fund\b|apply|application|rfp|rfa|solicitation|opportunit|award|prize|challenge|"
                 r"fellowship|deadline|proposal", re.I)
BAD_URL = re.compile(r"p_auth|csrf|token=|sessionid|jsessionid|authenticity", re.I)  # session-bound URLs die after the visit
WP_TYPE = re.compile(r"grant|fund|opportunit|call|rfp|program|prize|award|fellowship", re.I)
EU_SEARCH = "https://api.tech.ec.europa.eu/search-api/prod/rest/search?apiKey=SEDIA&text=*&pageSize=5&pageNumber=1"
EU_TOPIC = re.compile(r"/topic-details/([A-Za-z0-9_.\-]+)")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def get(url, timeout=25, accept="*/*", method="GET", data=None, headers=None):
    """Retries status 0 (timeout, DNS), 429 and 5xx twice with jittered backoff; other statuses return at once."""
    for attempt in range(3):
        st, ct, raw = _get1(url, timeout, accept, method, data, headers)
        if st not in (0, 429) and st < 500:
            return st, ct, raw
        if attempt < 2:
            time.sleep((2 ** attempt) * 2 + random.random())
    return st, ct, raw


def _get1(url, timeout=25, accept="*/*", method="GET", data=None, headers=None):
    h = {"User-Agent": UA, "Accept": accept, "Accept-Language": "en"}
    h.update(headers or {})
    req = urllib.request.Request(url, headers=h, method=method, data=data)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(4_000_000)
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", "") if e.headers else "", b""
    except Exception as e:  # timeouts, DNS, TLS: recorded, not retried here
        return 0, f"{type(e).__name__}: {e}", b""


def text_of(raw):
    t = raw.decode("utf-8", "replace")
    t = re.sub(r"(?is)<(script|style|noscript|svg|template)\b.*?</\1>", " ", t)
    t = html.unescape(re.sub(r"(?s)<[^>]+>", " ", re.sub(r"(?s)<!--.*?-->", " ", t)))
    return re.sub(r"\s+", " ", t).strip()


def find_list(obj, depth=0, path=""):
    """Largest list of dicts anywhere in the JSON, returns (path, list)."""
    best = ("", [])
    if depth > 6:
        return best
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj[:5]) and len(obj) > len(best[1]):
            best = (path, obj)
        for i, x in enumerate(obj[:3]):
            c = find_list(x, depth + 1, f"{path}.{i}" if path else str(i))
            if len(c[1]) > len(best[1]):
                best = c
    elif isinstance(obj, dict):
        for k, v in obj.items():
            c = find_list(v, depth + 1, f"{path}.{k}" if path else k)
            if len(c[1]) > len(best[1]):
                best = c
    return best


def pick(keys, names):
    low = {k.lower(): k for k in keys}
    for n in names:
        if n in low:
            return low[n]
    for n in names:
        for lk, k in low.items():
            if n in lk:
                return k
    return None


def flat_title(v):
    return v.get("rendered") if isinstance(v, dict) and "rendered" in v else v


def flat(v):
    return re.sub(r"<[^>]+>", " ", str(flat_title(v) or ""))


def score_json(raw, url=""):
    """Return a json_api adapter_config candidate if the body is a JSON list of OPPORTUNITY-like dicts.
    A list that fails the opportunity gate comes back as {"rejected": reason, ...} and must never be proposed."""
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return None
    path, items = find_list(data)
    if len(items) < 2:
        return None
    keys = set().union(*[set(i.keys()) for i in items[:10]])
    t = pick(keys, TITLEY)
    if not t:
        return None
    titles = [str(flat_title(i.get(t)) or "") for i in items[:10]]
    if sum(1 for x in titles if len(x) > 8) < 2:
        return None
    m = {"title": t if not isinstance(items[0].get(t), dict) else f"{t}.rendered"}
    u, d, dl = pick(keys, URLY), pick(keys, DESCY), pick(keys, DEADY)
    idk = pick(keys, ("id", "guid", "nid", "uuid", "opportunityid", "number"))
    for k, v in (("url", u), ("description", d), ("deadline", dl), ("external_id", idk)):
        if v:
            m[k] = v if not isinstance(items[0].get(v), dict) else f"{v}.rendered"
    head = items[:10]
    ratio = sum(1 for i in head if OPP.search(" ".join(flat(i.get(k)) for k in (t, d) if k))) / len(head)
    dead = bool(dl) and any(i.get(dl) not in (None, "", [], {}) for i in head)
    out = {"items_path": path, "map": m, "n_items": len(items), "sample_titles": [x[:80] for x in titles[:3]],
           "opp_ratio": round(ratio, 2), "deadline_field": dead}
    if ratio < 0.3 and not dead:
        out["rejected"] = "news/blog" if re.search(r"/posts\b|/news|/blog|/articles", url, re.I) else "not opportunity-like"
    return out


def stage_a(url):
    out = {"url": url}
    st, ct, raw = get(url, accept="text/html,application/xhtml+xml")
    out.update(status=st, ctype=ct[:60], bytes=len(raw))
    body = raw.decode("utf-8", "replace")
    out["text_len"] = len(text_of(raw)) if raw else 0
    base = f"{urllib.parse.urlsplit(url).scheme}://{urllib.parse.urlsplit(url).netloc}"
    cands = []
    for m in re.finditer(r'<link[^>]+type=["\']application/(?:rss|atom)\+xml["\'][^>]*>', body, re.I):
        h = re.search(r'href=["\']([^"\']+)', m.group(0))
        if h:
            cands.append(("feed", urllib.parse.urljoin(url, html.unescape(h.group(1)))))
    for h in re.findall(r'href=["\']([^"\']+\.(?:rss|xml)(?:\?[^"\']*)?)["\']', body, re.I)[:5]:
        cands.append(("feed", urllib.parse.urljoin(url, html.unescape(h))))
    if "/wp-content/" in body or "wp-json" in body:
        out["cms"] = "wordpress"
        # generic posts/pages are blog noise; probe only opportunity-ish custom post types
        st3, _, tb = get(f"{base}/wp-json/wp/v2/types")
        try:
            types = json.loads(tb) if st3 == 200 else {}
        except Exception:
            types = {}
        for ty in types.values() if isinstance(types, dict) else []:
            rb = ty.get("rest_base")
            if rb and (WP_TYPE.search(str(ty.get("slug"))) or WP_TYPE.search(str(ty.get("name")))):
                cands.append(("json", f"{base}/wp-json/wp/v2/{rb}?per_page=20&_fields=id,link,title,excerpt,date"))
        slug = urllib.parse.urlsplit(url).path.strip("/").split("/")[-1]
        if slug:
            st4, _, pb = get(f"{base}/wp-json/wp/v2/pages?slug={urllib.parse.quote(slug)}&_fields=link,title,content")
            try:
                pg = json.loads(pb) if st4 == 200 else []
                if pg:  # evidence only: full page text is reachable, never proposed as json_api
                    out["wp_page_text_len"] = len(text_of(str(flat_title(pg[0].get("content")) or "").encode()))
            except Exception:
                pass
    if "drupal" in body.lower():
        out["cms"] = "drupal"
        cands.append(("json", f"{base}/jsonapi/node/article?page[limit]=20"))
    nd = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', body, re.S)
    if nd:
        out["next_data"] = True
        s = score_json(nd.group(1).encode())
        if s and not s.get("rejected"):
            out["embedded_json"] = s
    bid = re.search(r'"buildId"\s*:\s*"([^"]+)"', body)
    if bid:
        cands.append(("json", f"{base}/_next/data/{bid.group(1)}/{urllib.parse.urlsplit(url).path.strip('/') or 'index'}.json"))
    ld = re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', body, re.S)
    out["ld_json_blocks"] = len(ld)
    st2, _, rb = get(f"{base}/robots.txt")
    maps = re.findall(r"(?im)^sitemap:\s*(\S+)", rb.decode("utf-8", "replace")) if st2 == 200 else []
    for sm in (maps or [f"{base}/sitemap.xml"])[:3]:
        cands.append(("sitemap", sm))
    out["robots_status"] = st2
    out["_html"], out["_maps"] = body, maps  # consumed by propose(); not printed
    out["candidates"] = list(dict.fromkeys(cands))
    return out


def stage_b(url, wait_ms=6000):
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        return {"error": f"playwright import: {e}"}
    caps, text_len, links = [], 0, []
    try:
        with sync_playwright() as p:
            br = p.chromium.connect_over_cdp("http://127.0.0.1:9333")
            ctx = br.contexts[0] if br.contexts else br.new_context()
            pg = ctx.new_page()

            def on_resp(r):
                try:
                    ct = (r.headers.get("content-type") or "").lower()
                    rq = r.request
                    if rq.resource_type in ("xhr", "fetch") or "json" in ct or "xml" in ct:
                        if not JUNK.search(r.url):
                            caps.append({"url": r.url, "method": rq.method, "status": r.status, "ctype": ct[:40],
                                         "post": (rq.post_data or "")[:300] if rq.method != "GET" else None})
                except Exception:
                    pass

            pg.on("response", on_resp)
            try:
                pg.goto(url, wait_until="networkidle", timeout=45000)
            except Exception as e:
                caps.append({"error": f"goto: {type(e).__name__}"})
            pg.wait_for_timeout(wait_ms)
            try:
                t = pg.inner_text("body")
                text_len = len(t)
                links = pg.evaluate("[...document.links].map(a=>a.href).filter(h=>h.startsWith('http'))")[:300]
            except Exception:
                pass
            pg.close()
    except Exception as e:
        return {"error": f"chrome: {type(e).__name__}: {str(e)[:150]} (run: python tools/browser.py up in nomadswipe-growth)"}
    seen, uniq = set(), []
    for c in caps:
        k = (c.get("method"), c.get("url"))
        if k not in seen:
            seen.add(k)
            uniq.append(c)
    return {"rendered_text_len": text_len, "n_links": len(links), "captured": uniq[:60]}


def replay(c):
    kind, u = c
    st, ct, raw = get(u, accept="application/json,application/xml,text/xml,*/*")
    r = {"kind": kind, "url": u, "status": st, "ctype": ct[:40], "bytes": len(raw)}
    if st != 200 or not raw:
        return r
    head = raw[:300].decode("utf-8", "replace").lower()
    if kind == "sitemap" or "<urlset" in head or "<sitemapindex" in head:
        locs = re.findall(r"<loc>([^<]+)</loc>", raw.decode("utf-8", "replace"))
        r["sitemap_urls"] = len(locs)
        r["sitemap_hits"] = [x for x in locs if re.search(r"grant|fund|call|opportunit|rfp|apply|prize|award|program", x, re.I)][:8]
        return r
    if "<rss" in head or "<feed" in head or "<rdf" in head:
        r["feed_items"] = len(re.findall(r"<(?:item|entry)[\s>]", raw.decode("utf-8", "replace")))
        return r
    s = score_json(raw, u)
    if s:
        r["rejected" if s.get("rejected") else "json_api"] = s.get("rejected") or s
        if s.get("rejected"):
            r["sample_titles"] = s["sample_titles"]
    return r


def eu_ft_probe(ident):
    """Verified live 2026-11: SEDIA search with a structured `query` part returns exactly the topic.
    Multipart like the portal (FormData+Blob): `query` JSON part + `languages`. text=<identifier> does NOT narrow (13k hits)."""
    q = {"terms": {"identifier": [ident]}}
    b = uuid.uuid4().hex
    parts = [("query", q), ("languages", ["en"])]
    nl = chr(13) + chr(10)
    body = "".join(f'--{b}{nl}Content-Disposition: form-data; name="{n}"; filename="blob"{nl}Content-Type: application/json{nl}{nl}'
                   f'{json.dumps(v)}{nl}' for n, v in parts).encode() + f"--{b}--{nl}".encode()
    st, _, raw = get(EU_SEARCH, method="POST", data=body, accept="application/json", headers={"Content-Type": f"multipart/form-data; boundary={b}"})
    try:
        rs = json.loads(raw).get("results", [])
    except Exception:
        rs = []
    hit = [r for r in rs if ident in (r.get("metadata", {}).get("identifier") or [])]
    if st != 200 or len(rs) != 1 or not hit:
        return {"ok": False, "status": st, "n_results": len(rs)}
    m = hit[0]["metadata"]
    return {"ok": True, "query": q, "request": f"POST {EU_SEARCH} multipart: query={json.dumps(q)}, languages=[\"en\"]",
            "result_paths": {"title": "results.0.metadata.title.0", "deadline": "results.0.metadata.deadlineDate (list: one per stage)",
                             "status": "results.0.metadata.status.0 (31094501=open,31094502=forecasted,31094503=closed)"},
            "title": (m.get("title") or [""])[0], "deadlines": m.get("deadlineDate"), "status": (m.get("status") or [""])[0]}


# ---- stages a-e: structured routes from one page; every proposal is replayed through the REAL engine ----
HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE_ROOT = next(d for d in (os.path.dirname(HERE), os.path.dirname(os.path.dirname(HERE)))
                   if os.path.isdir(os.path.join(d, "functions", "grants-refresh")))
MAX_ENGINE = 8  # sequential replays per funder: each node process has its own politeness clock
STAGE_RANK = {"embedded": 1, "sitemap": 2, "list": 3, "portal": 3, "self": 4, "template": 3}
CALL_W = re.compile(r"grant|call|rfp|rfa|solicitation|prize|challenge|fellowship|funding|opportunit|apply", re.I)
CALL_MATCH = r"\b(grant|call|rfp|rfa|solicitation|prize|challenge|fellowship|funding|opportunit|apply)"
DATE_W = re.compile(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2}\b|\b20\d{2}-\d{2}-\d{2}\b", re.I)
PORTAL = re.compile(r"https?://[^\s\"'<>]*?(?:smapply\.io|surveymonkey\.com|submittable\.com|fluxxlabs\.com|smartsimple\.com"
                    r"|goodgrants\.com|openwater\.(?:cc|com))[^\s\"'<>]*", re.I)
LIST_LINK = re.compile(r"funding|grants?\b|opportunit|calls?\b|rfps?\b|apply|solicitation", re.I)
SELF_DATE = r"(?:[A-Z][a-z]+\.? \d{1,2}(?:st|nd|rd|th)?,? 20\d{2}|\d{1,2} [A-Z][a-z]+ 20\d{2})"
SELF_RX = r"(?:deadline|due|closing|closes)[^<\n.]{0,40}?(" + SELF_DATE + ")"
SELF_RX_YEARLESS = r"(?:deadline|due|closing|closes)[^<\n.]{0,40}?([A-Z][a-z]+ \d{1,2})\b"  # no lookahead: the engine's safe_regex rejects it
JOB_W = re.compile(r"employ|career|\bjobs?\b|vacanc|recruit|hiring|news|newsroom|press|stories|blog", re.I)  # call words inside these are false hits
CHROME_CLS = re.compile(r"\b(nav|menu|header|footer|sidebar|breadcrumb)\b", re.I)


class _Tree(HTMLParser):
    """Stack-based mini DOM: every element records its tag, classes, id, parent and the text inside it."""
    VOID = {"br", "img", "hr", "input", "meta", "link", "source", "wbr", "area", "base", "col", "embed", "param", "track"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = [{"tag": "#root", "cls": [], "id": "", "text": [], "parent": None, "href": None}]
        self.anchors = []

    def handle_starttag(self, tag, attrs):
        if tag in self.VOID:
            return
        a = dict(attrs)
        node = {"tag": tag, "cls": (a.get("class") or "").split(), "id": a.get("id") or "", "text": [],
                "parent": self.stack[-1], "href": (a.get("href") or None) if tag == "a" else None}
        if node["href"]:
            self.anchors.append(node)
        self.stack.append(node)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i]["tag"] == tag:
                del self.stack[i:]
                return

    def handle_data(self, d):
        for n in self.stack:
            n["text"].append(d)


def _text(node):
    return re.sub(r"\s+", " ", "".join(node["text"])).strip()


def _container(n):
    p = n["parent"]
    while p and p["tag"] != "#root":
        if p["tag"] in ("li", "tr", "article") or (p["tag"] in ("div", "section") and p["cls"]):
            return p
        p = p["parent"]
    return None


def _chrome(n):
    p = n
    while p and p["tag"] != "#root":
        if p["tag"] in ("nav", "header", "footer", "aside", "menu") or CHROME_CLS.search(" ".join(p["cls"]) + " " + p["id"]):
            return True
        p = p["parent"]
    return False


def _sig(node):
    cls = [c for c in node["cls"] if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,40}", c)][:3]  # plain identifiers only
    return node["tag"] + "".join("." + c for c in cls)


def synth_lists(raw_html, page_url):
    """Stage a: group anchors by item container signature; keep groups of >=2 items with call words or dates."""
    t = _Tree()
    t.feed(raw_html)
    page_path = urllib.parse.urlsplit(page_url).path.rstrip("/")
    groups = {}
    for a in t.anchors:
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "javascript:", "tel:")) or _chrome(a):
            continue
        c = _container(a)
        if c is not None:  # bare li/div groups are allowed: gate() judges the engine's titles, not the selector
            groups.setdefault(_sig(c), {}).setdefault(id(c), (c, []))[1].append(a)
    out = []
    for sig, byc in groups.items():
        items = list(byc.values())
        texts = [_text(c)[:400] for c, _ in items]
        callish = sum(1 for x in texts if CALL_W.search(x) or DATE_W.search(x))
        if len(items) < 2 or callish < 2:
            continue
        cfg = {"item": sig}
        if callish < len(items):
            cfg["match"] = CALL_MATCH
        if any(urllib.parse.urlsplit(urllib.parse.urljoin(page_url, anchors[0]["href"])).path.rstrip("/") not in ("", page_path)
               for _, anchors in items):
            cfg["detail"] = {"max": 3}
        out.append({"score": callish, "n": len(items), "cfg": cfg, "sample": texts[:2]})
    return sorted(out, key=lambda x: (-x["score"], -x["n"]))


def listing_links(raw_html, page_url):
    """Stage a: same-site links whose text or path says funding/grants/calls/apply, up to 3."""
    t = _Tree()
    t.feed(raw_html)
    host = urllib.parse.urlsplit(page_url).netloc.lower().removeprefix("www.")
    out = []
    for a in t.anchors:
        u = urllib.parse.urljoin(page_url, a["href"].strip()).split("#")[0]
        p = urllib.parse.urlsplit(u)
        if p.netloc.lower().removeprefix("www.") != host or u == page_url.split("#")[0] or u in out:
            continue
        if LIST_LINK.search(_text(a) + " " + p.path):
            out.append(u)
    return out[:3]


def _match_from(pages):
    """Sitemap match regex: the directory segment shared by most call-word URLs (e.g. /funding-opportunity/)."""
    hits = [u for u in pages if CALL_W.search(urllib.parse.urlsplit(u).path) and not JOB_W.search(urllib.parse.urlsplit(u).path)]
    cnt = {}
    for u in hits:
        for seg in set(re.findall(r"/([a-z][a-z0-9-]{2,60})(?=/)", urllib.parse.urlsplit(u).path.lower())):
            cnt[seg] = cnt.get(seg, 0) + 1
    if len(hits) < 2 or not cnt:
        return None, hits
    seg, n = max(cnt.items(), key=lambda kv: (kv[1], -len(kv[0])))
    return ("/" + seg + "/" if n >= 2 and n >= 0.5 * len(hits) else None), hits


def sitemap_candidates(base, maps):
    """Stage b: robots Sitemap:, /sitemap.xml, /sitemap_index.xml, /wp-sitemap.xml; index children filtered by call words."""
    urls = list(dict.fromkeys(list(maps)[:2] + [f"{base}/sitemap.xml", f"{base}/sitemap_index.xml", f"{base}/wp-sitemap.xml"]))
    out = []
    for u in urls[:4]:
        st, _, raw = get(u)
        if st != 200 or not raw:
            continue
        xml = raw.decode("utf-8", "replace")
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)
        sm = {"url": u, "lastmod_days": 400}
        if "<sitemapindex" in xml[:2000].lower():
            kids = [k for k in locs if CALL_W.search(urllib.parse.urlsplit(k).path)][:2]
            if not kids:
                continue
            pages = []
            for k in kids:
                pages += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", get(k)[2].decode("utf-8", "replace"))
            sm["child"] = re.escape(re.sub(r"\.xml$", "", urllib.parse.urlsplit(kids[0]).path.rstrip("/").split("/")[-1]))
        else:
            pages = locs
        match, hits = _match_from(pages)
        if len(hits) < 2:
            continue
        sm["match"] = match or CALL_MATCH
        out.append({"adapter": "html", "adapter_config": {"sitemap": sm}})
    return out


def embedded_candidates(body, url):
    """Stage c: __NEXT_DATA__ and ld+json lists of opportunity-like objects -> json_api embedded."""
    found = []
    nd = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', body, re.S)
    if nd:
        found.append(("next_data", nd.group(1)))
    found += [("ld_json", b) for b in re.findall(r'<script type="application/ld\+json"[^>]*>(.*?)</script>', body, re.S)]
    out = []
    for emb, blob in found:
        s = score_json(blob.encode())
        if s and not s.get("rejected"):
            out.append({"adapter": "json_api", "adapter_config": {"url": url, "method": "GET", "embedded": emb,
                                                                  "items_path": s["items_path"] or "$", "map": s["map"]}})
            if emb == "ld_json":
                break
    return out


def portal_candidates(body, url):
    """Stage d: SurveyMonkey Apply, Submittable, Fluxx, SmartSimple, Good Grants, OpenWater links -> list on the portal."""
    out, hosts = [], []
    for m in PORTAL.finditer(body):
        link = html.unescape(m.group(0))
        host = urllib.parse.urlsplit(link).netloc.lower()
        if host in hosts or len(hosts) >= 2:
            continue
        hosts.append(host)
        st, _, raw = get(link, accept="text/html")
        if st != 200 or not raw:
            continue
        for L in synth_lists(raw.decode("utf-8", "replace"), link)[:1]:
            out.append({"adapter": "html", "adapter_config": {"list": {**L["cfg"], "url": link}}, "portal": host})
    return out, hosts


def self_candidates(body):
    """Stage e: one deadline-labelled date on the program page -> html self (assume_next_year when yearless)."""
    txt = text_of(body.encode())
    dates = {m.group(1) for m in re.finditer(SELF_RX, txt, re.I)}
    if len(dates) == 1:
        return [{"adapter": "html", "adapter_config": {"self": {"deadline_regex": SELF_RX}}}]
    yearless = {m.group(1) for m in re.finditer(SELF_RX_YEARLESS, txt, re.I)}
    if not dates and len(yearless) == 1:
        return [{"adapter": "html", "adapter_config": {"self": {"deadline_regex": SELF_RX_YEARLESS, "assume_next_year": True}}}]
    return []


def engine_check(cand, url):
    """Replay one candidate through the real engine (adapter_check.mjs, a node subprocess). Returns its JSON line."""
    spec = {"id": "recon", "name": "recon", "url": url, "adapter": cand["adapter"], "adapter_config": cand["adapter_config"],
            "feed_url": cand.get("feed_url")}
    fd, path = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(spec, f)
        p = subprocess.run(["node", "--experimental-strip-types", os.path.join(HERE, "adapter_check.mjs"), path, "--items"],
                           cwd=ENGINE_ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=150)
        lines = [ln for ln in p.stdout.splitlines() if ln.startswith("{")]
        return json.loads(lines[-1]) if lines else {"ok": False, "error": f"no output rc={p.returncode}: {p.stderr[-160:]}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "engine replay timed out (150 s)"}
    finally:
        os.unlink(path)


def gate(res, stage):
    """Ok alone is not enough: >=2 distinct URLs and titles, and >=30% of items with call words or a deadline."""
    if stage == "self":
        return (res.get("count") or 0) >= 1
    s = res.get("sample") or []
    if len({x.get("url") for x in s}) < 2 or len({x.get("title") for x in s}) < 2:
        return False
    hits = sum(1 for x in s if (OPP.search(x.get("title") or "") and not JOB_W.search(x.get("title") or "")) or x.get("deadline"))
    return hits / len(s) >= 0.3


def propose(A, url, body, tpls=None):
    """All stages for one funder page. Returns (proposals ranked: ok first, engine_gaps). tpls: stage T library, None = off."""
    base = f"{urllib.parse.urlsplit(url).scheme}://{urllib.parse.urlsplit(url).netloc}"
    cands = [(1, "embedded", c) for c in embedded_candidates(body, url)]
    cands += [(2, "sitemap", c) for c in sitemap_candidates(base, A.get("_maps") or [])]
    cands += [(3, "list", {"adapter": "html", "adapter_config": {"list": L["cfg"]}}) for L in synth_lists(body, url)[:2]]
    for lu in listing_links(body, url):
        st, _, raw = get(lu, accept="text/html")
        if st == 200 and raw:
            cands += [(3, "list", {"adapter": "html", "adapter_config": {"list": {**L["cfg"], "url": lu}}})
                      for L in synth_lists(raw.decode("utf-8", "replace"), lu)[:1]]
    pc, hosts = portal_candidates(body, url)
    cands += [(3, "portal", c) for c in pc]
    cands += [(4, "self", c) for c in self_candidates(body)]
    if tpls:  # stage T: calls-type templates replay before cycle-type ones
        cands += [(3 if c["kind"] == "calls" else 4, "template", c) for c in template_candidates(tpls, url, body)]
    gaps = [f"portal {h}: no public call listing readable over plain HTTP (login or JS)" for h in hosts
            if h not in {c.get("portal") for c in pc}]
    seen, props, fails, capped = set(), [], [], False
    for _, stage, c in sorted(cands, key=lambda t: t[0]):
        key = json.dumps({k: c.get(k) for k in ("adapter", "adapter_config", "feed_url")}, sort_keys=True)
        if key in seen:
            continue
        seen.add(key)
        if stage == "template":  # own budget, so templates neither starve stages a-e nor get starved by them
            if sum(1 for p in props if p["stage"] == "template") >= MAX_TEMPLATE_ENGINE or not template_path_alive(c):
                continue
        elif sum(1 for p in props if p["stage"] != "template") >= MAX_ENGINE:
            if not capped:
                gaps.append(f"replay cap {MAX_ENGINE} reached; {len(cands)} candidates synthesized")
            capped = True
            continue
        res = engine_check(c, url)
        kind = c.get("kind") or ("cycle" if stage == "self" else "calls")
        ok = bool(res.get("ok")) and gate(res, "self" if kind == "cycle" else ("list" if stage == "template" else stage))
        if not ok:
            fails.append(f"{stage} rejected: {res.get('error') or ('ok but gate failed' if res.get('ok') else 'count ' + str(res.get('count')))}")
        props.append({"stage": stage, "kind": kind, "template": c.get("template"), "ok": ok, "adapter": c["adapter"],
                      "adapter_config": c["adapter_config"], "feed_url": c.get("feed_url"),
                      "count": res.get("count"), "open": res.get("open"),
                      "check": {k: res.get(k) for k in ("ok", "mode", "kind", "http", "count", "open", "error")}
                      | {"sample": (res.get("sample") or [])[:3]}})
    gaps += fails[:4]
    props.sort(key=lambda p: (not p["ok"], KIND_RANK[p["kind"]], STAGE_RANK[p["stage"]], -(p["open"] or 0), -(p["count"] or 0)))
    return props, gaps


def decide(A, B, results, eu=None, props=None):
    """Verdict from stage A/B facts and replayed candidates. Returns (verdict, confidence, proposal, why)."""
    plain, rend = A["text_len"], B.get("rendered_text_len") or 0
    feeds = [r for r in results if r.get("feed_items", 0) >= 1]
    apis = [r for r in results if r.get("json_api")]
    if eu and eu.get("ok"):
        return "eu_ft", 0.9, {"adapter": "eu_ft", "adapter_config": {"query": eu["query"]}}, \
            f"EU F&T topic: plain HTML is a JS shell ({plain} chars); SEDIA search returns exactly this topic"
    tpl = max((p for p in (props or []) if p["ok"] and p["stage"] == "template" and p["kind"] == "calls"),
              key=lambda p: (p["open"] or 0, p["count"] or 0), default=None)
    if tpl and (not feeds or (tpl["open"] or 0) > max(r["feed_items"] for r in feeds)):  # a calls template ranks with a calls feed; feed item count stands in for open
        v = tpl["adapter"] if tpl["adapter"] in ("rss", "json_api") else "html_list"
        return v, {"rss": 0.9, "json_api": 0.75}.get(v, 0.7), {"adapter": tpl["adapter"], "feed_url": tpl.get("feed_url"), "adapter_config": tpl["adapter_config"]}, \
            f"{tpl['template']} calls template replayed through the engine: {tpl['count']} items, {tpl['open']} open"
    if feeds:
        f = max(feeds, key=lambda r: r["feed_items"])
        return "rss", 0.9, {"adapter": "rss", "feed_url": f["url"]}, f"feed with {f['feed_items']} items"
    if apis:
        j = max(apis, key=lambda r: r["json_api"]["n_items"])
        return "json_api", 0.75, {"adapter": "json_api", "feed_url": None, "adapter_config": {"url": j["url"], "method": "GET", **{k: j["json_api"][k] for k in ("items_path", "map")}}}, \
            f"opportunity-like JSON list ({j['json_api']['opp_ratio']:.0%} match, deadline field={j['json_api']['deadline_field']})"
    kept = [p for p in (props or []) if p["ok"]]  # already ranked: embedded > sitemap > list > portal > self
    if kept:
        p = kept[0]
        verdict = {"embedded": "json_api", "sitemap": "sitemap", "list": "html_list", "portal": "html_list", "self": "html_self"}.get(p["stage"]) \
            or {"rss": "rss", "json_api": "json_api"}.get(p["adapter"]) or ("html_self" if p.get("kind") == "cycle" else "html_list")
        return verdict, {"json_api": 0.75, "sitemap": 0.8}.get(verdict, 0.7), \
            {"adapter": p["adapter"], "feed_url": p.get("feed_url"), "adapter_config": p["adapter_config"]}, \
            f"{p['template'] or p['stage']} route replayed through the engine: {p['count']} items, {p['open']} open"
    xhr = [f"{c.get('method')} {c['url']}" for c in B.get("captured", []) if c.get("url") and c.get("status") == 200
           and re.search("json|xml", c.get("ctype", "")) and "svg" not in c.get("ctype", "") and not BAD_URL.search(c["url"])][:8]
    if A["status"] == 200 and plain >= 1500 and rend < 2 * plain:
        return "html_ok", 0.7, {"adapter": "html"}, f"plain page has {plain} chars; no opportunity endpoint found"
    if rend >= 1500 and (rend >= 2 * plain or A["status"] != 200):
        return "needs_render", 0.5, {"adapter": "html", "render_only": True, "xhr_endpoints_seen": xhr}, \
            f"plain HTTP gives {plain} chars (status {A['status']}), Chrome renders {rend}; no usable opportunity endpoint"
    if A["status"] in (401, 403, 429):
        return "blocked", 0.2, {"adapter": "html", "render_only": False}, f"HTTP {A['status']} and Chrome rendered {rend} chars"
    return "none", 0.0, {}, f"plain {plain} chars, rendered {rend}: no opportunity endpoint or readable page"


# ---- stage T: verified funder configs reduced to reusable templates (collect/templates.json) ----
TEMPLATES_PATH = os.path.join(os.path.dirname(HERE), "collect", "templates.json")
VERIFIED_PATH = os.path.join(os.path.dirname(HERE), "collect", "verified.json")  # {"offsetmap": {id: {...}}, "salsav": {...}}
CFG_SOURCES = [("C:/HELLOWORLD/offsetmap-growth/grant-finder/collect/cfg", "offsetmap"),  # identical in both mirrors
               ("C:/HELLOWORLD/salsav_codex/supabase/grants/collect/cfg", "salsav")]  # rebuild fails if a dir is missing
PLATFORMS = [  # (id, fingerprint test, scope): "url" tests the funder URL only, "any" tests URL + page text (or config JSON)
    ("us_federal", r"^https?://[^/]*\.gov(/|$)", "url"),
    ("eu_ft", r"europa\.eu|funding-tenders", "url"),
    ("wordpress", r"wp-content/|wp-includes/|wp-json|jet-listing|jet-engine|/feed/?(?=[\"'\s,]|$)", "any"),
    ("drupal", r"Drupal\.settings|drupal-settings-json|/sites/default/files/|views-row|views-field", "any"),
    ("submittable", r"submittable\.com", "any"),
    ("fluxx", r"fluxxlabs\.com", "any"),
    ("smartsimple", r"smartsimple\.com", "any"),
    ("smapply", r"smapply\.io", "any"),
    ("salesforce", r"force\.com|bonfirehub\.com", "any"),
    ("squarespace", r"squarespace", "any"),
    ("webflow", r"webflow", "any"),
    ("hubspot", r"hubspot|hs-scripts", "any"),
]
DEFAULT_FILTER = {"any": ["call for", "request for proposal", "request for applications", "rfp", "applications open",
                          "open call", "funding round", "grant", "fellowship", "prize"], "fields": "title"}
KIND_RANK = {"calls": 0, "cycle": 1, "page": 2}
DEFAULT_PATHS = {"feed": ["/feed/", "/news/feed/", "/rss/"],
                 "list": ["/grants/", "/funding/", "/grant-opportunities/", "/calls-for-proposals/", "/funding-opportunities/", "/apply/"]}
MAX_TEMPLATE_PATHS = 8
MAX_TEMPLATE_ENGINE = 4  # replays for stage T per funder
GENERIC_MIN = 3  # a platform-less template needs this many verified members before it is tried on an unknown site
MAX_GENERIC = 3
LIST_SLOTS = ("adapter_config.list.url", "adapter_config.listing_url")  # html list routes: list defaults apply
GENERIC_CLOSED = r"\b(closed|no longer accepting)\b"  # generic closed family (list.closed, detail.closed)


def is_verified(c, repos=(), verified=None):
    """Production-verified only: the funder id is in verified.json under one of the cfg's repos, or the cfg has a live collect_verified_at. Harness runs are not evidence."""
    if c.get("collect_verified_at"):
        return True
    return any(c["id"] in (verified or {}).get(r, {}) for r in repos)


def load_verified(path=None):
    p = path or VERIFIED_PATH
    if not os.path.isfile(p):
        return {}
    with open(p, encoding="utf-8") as f:
        return {k: v for k, v in json.load(f).items() if not k.startswith("_")}


def is_page_watch(c):
    """A page watch has no list, self or feed route: it is never a template."""
    ac = c.get("adapter_config") or {}
    return c.get("mode") == "page" or (c["adapter"] == "html" and not ({"list", "self"} & set(ac)) and not c.get("feed_url"))


def detect_platforms(url, text=""):
    return [pid for pid, rx, scope in PLATFORMS
            if re.search(rx, url if scope == "url" else url + "\n" + text, re.I)]


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")


def _origin(u):
    p = urllib.parse.urlsplit(u)
    return f"{p.scheme}://{p.netloc}"


ID_SEG = re.compile(r"[A-Za-z]+[-_]?\d+[-_]\d+|\d{6,}")  # opportunity numbers (PGA-GLOBAL-22-03) and long ids: never in a template


def _path(u):
    """Route path only: query and fragment dropped (keys, account ids, searches). None when a segment is id-like."""
    s = urllib.parse.urlsplit(u)
    if s.query and s.path in ("", "/"):  # search or filter on the homepage: the bare "/" would be scraped as a call list
        return None
    return None if any(ID_SEG.search(x) for x in s.path.split("/")) else s.path


MAX_ROUTE_SEGMENTS = 4


def _route_vocab(ver):
    """Path words seen under two or more funder hosts (the shared route vocabulary). A word seen under one funder is that funder's literal."""
    hosts = {}
    for c, _ in ver:
        for slot in ("feed_url", "adapter_config.url", "adapter_config.listing_url", "adapter_config.list.url"):
            u = _slot_url(c, slot)
            if u:
                s = urllib.parse.urlsplit(u)
                for w in s.path.lower().split("/"):
                    if w:
                        hosts.setdefault(w, set()).add(s.netloc)
    return {w for w, h in hosts.items() if len(h) >= 2}


def _generic_route(p, vocab):
    """Short route made only of shared words: the bare homepage, vendor trees and single-funder slugs are refused."""
    words = [w for w in p.lower().split("/") if w]
    return bool(words) and len(words) <= MAX_ROUTE_SEGMENTS and all(w in vocab for w in words)


def _slot_url(c, slot):
    ac = c.get("adapter_config") or {}
    return {"feed_url": c.get("feed_url"), "adapter_config.url": ac.get("url"), "adapter_config.listing_url": ac.get("listing_url"),
            "adapter_config.list.url": (ac.get("list") or {}).get("url")}.get(slot)


def _family(c, kind):
    """Shape key: adapter, WordPress REST, normalized list item selector, or the deadline phrase family."""
    ac, ad = c.get("adapter_config") or {}, c["adapter"]
    if ad == "json_api":
        return "wp-rest" if "/wp-json/" in (ac.get("url") or "") else "json-items"
    if ad in ("rss", "grants_gov", "eu_ft"):
        return {"rss": "feed", "grants_gov": "search", "eu_ft": "sedia-topic"}[ad]
    if kind == "cycle":
        rx = json.dumps(ac.get("self") or {})
        return ("applications-close" if "clos" in rx else "period-of-application" if "eriod" in rx
                else "deadline-label" if re.search(r"deadline|due|closing", rx) else "self-date")
    return "list-" + _slug((ac.get("list") or {}).get("item"))[:60]


GENERIC_WORDING = {"match": CALL_MATCH, "closed": GENERIC_CLOSED, "deadline_regex": SELF_RX}  # funder wording -> generic family


def _generalize(v, key=""):
    if isinstance(v, dict):
        return {k: _generalize(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [_generalize(x, key) for x in v]
    return GENERIC_WORDING[key] if isinstance(v, str) and key in GENERIC_WORDING else v


def _skeleton(c, kind):
    """Pattern-level config: {origin}/{path} for the route, {agency}/{keyword}/{query} slots, one call filter, and generic
    match/closed/deadline families. Funder titles, agency codes, opportunity numbers and non-call WordPress types are not kept.
    Returns (config, path_slot)."""
    ac, ad = json.loads(json.dumps(c.get("adapter_config") or {})), c["adapter"]
    ac["auto_vet"] = False  # trust flag never reaches a template: a Stage T proposal must not auto-list calls
    if ad == "rss":
        return {"adapter": ad, "feed_url": "{origin}{path}", "adapter_config": {"auto_vet": False, "filter": DEFAULT_FILTER}}, "feed_url"
    if ad == "eu_ft":
        return {"adapter": ad, "adapter_config": {"query": "{query}", "auto_vet": False}}, None
    if kind == "cycle":  # title is the funder's own wording: only the deadline pattern is kept
        return {"adapter": ad, "adapter_config": {"auto_vet": False, "self": _generalize({k: v for k, v in (ac.get("self") or {}).items()
                                                                       if k in ("deadline_regex", "assume_next_year")})}}, None
    if ad == "grants_gov":
        for k in ("oppNum", "dataSourceId"):
            ac.pop(k, None)
        for k, ph in (("agencies", "{agency}"), ("keyword", "{keyword}")):
            if k in ac:
                ac[k] = ph
    if "filter" in ac:
        ac["filter"] = DEFAULT_FILTER
    if isinstance(ac.get("list"), dict):
        ac["list"].pop("skip", None)  # funder title wording: never kept in a skeleton
    ac, slot = _generalize(ac), None
    if ad == "json_api" and ac.get("url"):
        ac["url"], slot = "{origin}{path}", "adapter_config.url"
    if ad == "html" and (ac.get("list") or {}).get("url"):
        ac["list"], slot = {**ac["list"], "url": "{origin}{path}"}, "adapter_config.list.url"
    if ad == "html" and ac.get("listing_url"):
        ac["listing_url"], slot = "{origin}{path}", slot or "adapter_config.listing_url"
    return {"adapter": ad, "adapter_config": ac}, slot


def _fill(v, origin, path):
    if isinstance(v, str):
        return v.replace("{origin}", origin).replace("{path}", path)
    if isinstance(v, dict):
        return {k: _fill(x, origin, path) for k, x in v.items()}
    if isinstance(v, list):
        return [_fill(x, origin, path) for x in v]
    return v


def build_templates(cfgs, verified=None):
    """Deterministic: cfgs are (cfg, repos) pairs; verified members only, sorted by id, no timestamps.
    A group is the platform, kind, adapter, family and the whole normalized skeleton, so verified_count counts only shared shapes."""
    ver = sorted(((c, rp) for c, rp in cfgs if not is_page_watch(c) and is_verified(c, rp, verified)), key=lambda t: t[0]["id"])
    vocab = _route_vocab(ver)
    groups = {}
    for c, _ in ver:
        ac = c.get("adapter_config") or {}
        kind = "cycle" if (c["adapter"] == "html" and "self" in ac) else "calls"
        pl = detect_platforms(c["url"], json.dumps({"feed_url": c.get("feed_url"), "ac": ac}, sort_keys=True))
        cfg, _ = _skeleton(c, kind)
        if kind == "cycle" and not cfg["adapter_config"]["self"]:  # no deadline pattern to reuse
            continue
        if kind == "calls" and c["adapter"] == "html" and not (ac.get("list") or {}).get("item"):  # anchor-level list: unscoped, false positives
            continue
        key = (pl[0] if pl else "generic", kind, c["adapter"], _family(c, kind), json.dumps(cfg, sort_keys=True))
        groups.setdefault(key, []).append(c)
    tpls, ids = [], set()
    for (platform, kind, adapter, family, _), mem in sorted(groups.items()):
        cfg, slot = _skeleton(mem[0], kind)
        pairs = [(m, _slot_url(m, slot)) for m in mem] if slot else []
        same_host = all(urllib.parse.urlsplit(u).netloc == urllib.parse.urlsplit(m["url"]).netloc for m, u in pairs if u)
        paths = sorted({_path(u) for _, u in pairs if u} - {None})
        if family == "wp-rest":  # only call-type post types: a press-release or portfolio type is funder-specific
            paths = [p for p in paths if WP_TYPE.search(p)]
        paths = [p for p in paths if _generic_route(p, vocab)]  # funder literals and the bare homepage never ship
        if slot and not paths:  # shared defaults never rescue a template whose own route is funder-specific
            continue
        defaults = DEFAULT_PATHS["feed"] if slot == "feed_url" else DEFAULT_PATHS["list"] if slot in LIST_SLOTS else []
        paths = list(dict.fromkeys(paths + defaults))
        tid = base = "-".join(_slug(x) for x in (platform, kind, adapter, family))[:80]
        for n in range(2, 99):  # same platform and family but another skeleton: numbered, in sorted order
            if tid not in ids:
                break
            tid = f"{base}-{n}"
        ids.add(tid)
        tpls.append({"id": tid, "kind": kind, "adapter": adapter,
                     "platform": platform, "fingerprint": {"platform": platform, "tests": [rx for pid, rx, _ in PLATFORMS if pid == platform]},
                     "family": family, "instantiable": adapter not in ("grants_gov", "eu_ft") and same_host,
                     "path_slot": slot, "paths": paths[:MAX_TEMPLATE_PATHS], "config": cfg, "verified_count": len(mem),
                     "examples": [{"id": m["id"]} for m in mem[:5]]})
    tpls.sort(key=lambda t: t["id"])
    return {"built_from": {"configs": len(cfgs), "verified": len(ver)}, "templates": tpls}


def rebuild_templates(out_path=None, sources=None, verified_path=None):
    """--rebuild-templates: reads every cfg in the (dir, repo) sources (missing dirs fail unless sources are passed explicitly), writes templates.json, returns a summary.
    A funder id present in two sources must have identical content (ValueError otherwise) and counts once."""
    seen, repos = {}, {}
    for d, repo in sources or CFG_SOURCES:
        if sources is None and not os.path.isdir(d):
            raise FileNotFoundError(f"cfg source dir missing: {d}")
        if os.path.isdir(d):
            for fn in sorted(os.listdir(d)):
                if fn.endswith(".json"):
                    with open(os.path.join(d, fn), encoding="utf-8") as f:
                        c = json.load(f)
                    cid = c.get("id") or fn
                    if cid in seen and json.dumps(seen[cid], sort_keys=True) != json.dumps(c, sort_keys=True):
                        raise ValueError(f"cfg id {cid} differs between sources")
                    seen.setdefault(cid, c)
                    repos.setdefault(cid, set()).add(repo)
    doc = build_templates([(seen[k], repos[k]) for k in sorted(seen)], load_verified(verified_path))
    with open(out_path or TEMPLATES_PATH, "w", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(doc, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    by, by_platform = {}, {}
    for t in doc["templates"]:
        k = f"{t['kind']}/{'instantiable' if t['instantiable'] else 'not-instantiable'}"
        by[k] = by.get(k, 0) + 1
        by_platform[t["platform"]] = by_platform.get(t["platform"], 0) + 1
    return {"built_from": doc["built_from"], "templates": len(doc["templates"]), "by_kind": by, "by_platform": by_platform,
            "path": out_path or TEMPLATES_PATH}


def load_templates(path=None):
    p = path or TEMPLATES_PATH
    if not os.path.isfile(p):
        return []
    with open(p, encoding="utf-8") as f:
        return json.load(f)["templates"]


def template_candidates(tpls, url, body):
    """Stage T: templates whose platform test matches the page, then the best platform-less ones. Candidate dicts, deduped."""
    det = set(detect_platforms(url, body))
    generic = sorted((t for t in tpls if t["platform"] == "generic" and t["verified_count"] >= GENERIC_MIN),
                     key=lambda t: (-t["verified_count"], t["id"]))[:MAX_GENERIC]
    picked = [t for t in tpls if t["platform"] in det] + generic
    import itertools
    origin, seen, per = _origin(url), set(), []
    for t in sorted(picked, key=lambda t: (KIND_RANK[t["kind"]], -t["verified_count"], t["id"])):
        if not t["instantiable"]:
            continue
        group = []
        for p in (t["paths"] if t["path_slot"] else [""]):
            c = {**_fill(t["config"], origin, p), "template": t["id"], "kind": t["kind"]}
            key = json.dumps({k: c.get(k) for k in ("adapter", "adapter_config", "feed_url")}, sort_keys=True)
            if key not in seen:
                seen.add(key)
                group.append(c)
        per.append(group)
    # round-robin over templates, so the first paths of every template get a turn before any second path
    return [c for grp in itertools.zip_longest(*per) for c in grp if c]


def template_path_alive(c):
    """One cheap GET of a templated path before any node replay: a dead path never reaches the engine."""
    ac = c["adapter_config"]
    u = c.get("feed_url") or ac.get("url") or (ac.get("list") or {}).get("url") or ac.get("listing_url")
    if not u:
        return True
    st, _, raw = get(u, accept="*/*")
    return st == 200 and bool(raw)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url", nargs="?")
    ap.add_argument("--name", default="")
    ap.add_argument("--no-chrome", action="store_true")
    ap.add_argument("--no-templates", action="store_true", help="skip stage T (template library)")
    ap.add_argument("--rebuild-templates", action="store_true", help="rebuild collect/templates.json from verified cfgs, then exit")
    ap.add_argument("--out")
    a = ap.parse_args()
    if a.rebuild_templates:
        print(json.dumps(rebuild_templates(), indent=1))
        return
    if not a.url:
        ap.error("url is required unless --rebuild-templates")
    A = stage_a(a.url)
    B = {} if a.no_chrome else stage_b(a.url)
    cands, rejected = list(A["candidates"]), []
    for c in B.get("captured", []):
        ct = c.get("ctype", "")
        if c.get("url") and c.get("method") == "GET" and c.get("status") == 200 and ("json" in ct or "xml" in ct):
            cands.append(("json" if "json" in ct else "feed", c["url"]))
    captured_ok = {c["url"] for c in B.get("captured", []) if c.get("status") == 200}
    results = []
    for c in list(dict.fromkeys(cands))[:40]:
        if BAD_URL.search(c[1]):
            rejected.append({"url": c[1], "reason": "session/CSRF token in URL"})
            continue
        r = replay(c)
        if r["status"] in (401, 403) and c[1] in captured_ok:
            rejected.append({"url": c[1], "reason": "works only with browser cookies/session"})
        if r.get("rejected"):
            rejected.append({"url": c[1], "reason": r["rejected"], "sample_titles": r.get("sample_titles")})
        results.append(r)
    m = EU_TOPIC.search(a.url)
    eu = eu_ft_probe(m.group(1)) if m and "europa.eu" in a.url else None
    posts = [c for c in B.get("captured", []) if c.get("method") == "POST" and c.get("status") == 200]
    ev = {"plain_text_len": A["text_len"], "rendered_text_len": B.get("rendered_text_len"), "wp_page_text_len": A.get("wp_page_text_len")}
    props, gaps = propose(A, a.url, A.get("_html") or "", None if a.no_templates else load_templates())
    verdict, conf, prop, why = decide(A, B, results, eu, props)
    if verdict == "needs_render":
        gaps.append("JS-rendered page, no structured route found: needs a Chrome ingest job (render_only)")
    rep = {"url": a.url, "name": a.name, "proposals": props, "engine_gaps": gaps, "verdict": verdict, "confidence": conf, "proposal": prop, "why": why, "evidence": ev,
           "page": {k: A.get(k) for k in ("status", "ctype", "text_len", "cms", "next_data", "ld_json_blocks", "robots_status")},
           "embedded_json": A.get("embedded_json"), "chrome": {k: B.get(k) for k in ("rendered_text_len", "n_links", "error")},
           "rejected_candidates": rejected, "eu_ft": eu, "post_endpoints_seen": posts[:5],
           "replayed": results, "chrome_xhr_seen": len(B.get("captured", []))}
    s = json.dumps(rep, indent=1, ensure_ascii=False)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(s)
    print(s[:6000])


if __name__ == "__main__":
    main()
