"""python -B supabase/grants/tools/test_endpoint_recon.py  (offline fixtures; no network, no node)"""
import json, os, re, sys
from contextlib import contextmanager
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import endpoint_recon as er


def body(items):
    return json.dumps(items).encode()


posts = [{"id": i, "link": f"https://x.org/{i}", "date": "2026-01-01", "title": {"rendered": t}, "excerpt": {"rendered": "<p>Joined the team last week.</p>"}}
         for i, t in enumerate(["Kelly Born Named Senior Advisor", "Our new office opens downtown", "Annual report is published", "Staff retreat photos"])]
r = er.score_json(body(posts), "https://x.org/wp-json/wp/v2/posts?per_page=20")
assert r and r["rejected"] == "news/blog", r
pages = [{"id": i, "link": f"https://x.org/{i}", "title": {"rendered": t}, "excerpt": {"rendered": ""}} for i, t in enumerate(["Terms & Conditions", "Privacy Policy", "Home page"])]
assert er.score_json(body(pages), "https://x.org/wp-json/wp/v2/pages")["rejected"] == "not opportunity-like"
countries = [{"id": i, "name": n, "title": n} for i, n in enumerate(["Afghanistan country", "Albania country", "Algeria country"])]
assert er.score_json(body(countries), "https://x.org/o/headless-delivery/v1.0/content-sets/1")["rejected"]

grants = [{"id": i, "link": f"https://x.org/g/{i}", "title": {"rendered": t}, "excerpt": {"rendered": d}}
          for i, (t, d) in enumerate([("Climate Resilience Fund 2027", "Apply by March"), ("Call for Proposals: Soil Health", "Open call"),
                                      ("Fellowship Programme", "Applications open"), ("About us", "history")])]
r = er.score_json(body(grants), "https://x.org/wp-json/wp/v2/grants")
assert r and "rejected" not in r and r["opp_ratio"] >= 0.3, r

# a deadline field alone rescues a list whose text does not match
dl = [{"id": i, "title": f"Thing number {i} here", "deadline": "2027-05-01"} for i in range(3)]
assert "rejected" not in er.score_json(body(dl), "https://x.org/api/list")
dl_empty = [{"id": i, "title": f"Thing number {i} here", "deadline": None} for i in range(3)]
assert er.score_json(body(dl_empty), "https://x.org/api/list")["rejected"]

# token / session URLs are rejected before replay
for u in ("https://www.ifad.org/o/x?p_auth=AbC123", "https://a.org/api?token=1", "https://a.org/x;jsessionid=9", "https://a.org/a?csrf=1"):
    assert er.BAD_URL.search(u), u
assert not er.BAD_URL.search("https://a.org/wp-json/wp/v2/grants?per_page=20")

# verdict semantics
A = lambda n, st=200: {"text_len": n, "status": st}
assert er.decide(A(27), {"rendered_text_len": 19000}, [])[0] == "needs_render"
assert er.decide(A(1600), {"rendered_text_len": 9000}, [])[0] == "needs_render"
assert er.decide(A(1600), {"rendered_text_len": 1700}, [])[0] == "html_ok"
assert er.decide(A(1499), {"rendered_text_len": 1500}, [])[0] == "none"  # thin everywhere: nothing to render
assert er.decide(A(0, 403), {"rendered_text_len": 3000}, [])[0] == "needs_render"
assert er.decide(A(300), {"rendered_text_len": 400}, [])[0] == "none"
v = er.decide(A(10), {}, [], {"ok": True, "query": {"terms": {"identifier": ["X"]}}})
assert v[0] == "eu_ft" and v[2]["adapter_config"]["query"]["terms"]["identifier"] == ["X"]
assert er.EU_TOPIC.search("https://ec.europa.eu/info/funding-tenders/opportunities/portal/screen/opportunities/topic-details/HORIZON-CL6-2027-02-FARM2FORK-02-two-stage;callCode=null").group(1) == "HORIZON-CL6-2027-02-FARM2FORK-02-two-stage"


@contextmanager
def patched(obj, name, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, old)


LIST_PAGE = ('<html><body><nav><ul><li class="menu-item"><a href="/grants">Grants</a></li></ul></nav>'
             '<ul class="listing">'
             '<li class="card"><a href="/calls/climate-fund">Climate Resilience Fund call for proposals</a><span>Deadline: March 15, 2027</span></li>'
             '<li class="card"><a href="/calls/soil">Soil Health grant opportunity</a><span>Apply by June 1, 2027</span></li>'
             '<li class="card"><a href="/calls/fellow">Fellowship funding round</a><span>Applications open</span></li>'
             '</ul></body></html>')


def test_list_synthesis_skips_nav_and_keeps_detail():
    out = er.synth_lists(LIST_PAGE, "https://x.org/grants-hub")
    assert out and out[0]["cfg"] == {"item": "li.card", "detail": {"max": 3}}, out
    assert all(o["cfg"]["item"] != "li.menu-item" for o in out)


def test_listing_links_same_site_only():
    html_ = '<a href="/funding">Funding opportunities</a><a href="https://other.org/grants">Grants</a><a href="/about">About</a>'
    assert er.listing_links(html_, "https://x.org/") == ["https://x.org/funding"]


def test_sitemap_flat_and_index():
    flat = ('<urlset><url><loc>https://x.org/funding-opportunity/a/</loc></url><url><loc>https://x.org/funding-opportunity/b/</loc></url>'
            '<url><loc>https://x.org/funding-opportunity/c/</loc></url><url><loc>https://x.org/blog/post-1/</loc></url></urlset>')
    idx = '<sitemapindex><sitemap><loc>https://www.packard.org/funding-opportunity-sitemap.xml</loc></sitemap><sitemap><loc>https://www.packard.org/news-sitemap.xml</loc></sitemap></sitemapindex>'
    child = ('<urlset><url><loc>https://www.packard.org/funding-opportunity/x/</loc></url>'
             '<url><loc>https://www.packard.org/funding-opportunity/y/</loc></url></urlset>')

    def fake(u):
        if u == "https://x.org/sitemap.xml":
            return 200, "application/xml", flat.encode()
        if u == "https://www.packard.org/sitemap.xml":
            return 200, "application/xml", idx.encode()
        if u == "https://www.packard.org/funding-opportunity-sitemap.xml":
            return 200, "application/xml", child.encode()
        return 404, "", b""
    with patched(er, "get", fake):
        c = er.sitemap_candidates("https://x.org", [])
        assert c[0]["adapter_config"]["sitemap"] == {"url": "https://x.org/sitemap.xml", "lastmod_days": 400, "match": "/funding-opportunity/"}, c
        c2 = er.sitemap_candidates("https://www.packard.org", [])
        sm = c2[0]["adapter_config"]["sitemap"]
        assert re.fullmatch(sm["child"], "funding-opportunity-sitemap") and sm["match"] == "/funding-opportunity/", sm  # child is a regex now (re.escape)


def test_job_and_news_paths_are_not_routes():
    jobs = ["https://x.org/policies/employment/equal-employment-opportunity", "https://x.org/careers/job-opportunity-1/"]
    assert er._match_from(jobs) == (None, []), er._match_from(jobs)
    assert "(?!" not in er.SELF_RX_YEARLESS and "(?=" not in er.SELF_RX_YEARLESS  # the engine rejects lookaheads


def test_embedded_next_data_and_ld_json():
    items = [{"id": 1, "title": "Climate Resilience Fund call for proposals", "url": "/c/1", "closeDate": "2027-03-15"},
             {"id": 2, "title": "Soil health grant opportunity", "url": "/c/2", "closeDate": "2027-06-01"},
             {"id": 3, "title": "Fellowship funding round", "url": "/c/3", "closeDate": "2027-09-01"}]
    page = '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": {"calls": items}}}) + "</script>"
    c = er.embedded_candidates(page, "https://x.org/p")[0]["adapter_config"]
    assert c["embedded"] == "next_data" and c["items_path"] == "props.pageProps.calls" and c["map"]["deadline"] == "closeDate", c
    ld = ('<script type="application/ld+json">[{"@id":"g1","name":"Climate call for proposals","url":"https://x.org/g1"},'
          '{"@id":"g2","name":"Soil grant opportunity","url":"https://x.org/g2"}]</script>')
    c = er.embedded_candidates(ld, "https://x.org/p")[0]["adapter_config"]
    assert c["embedded"] == "ld_json" and c["items_path"] == "$" and c["map"]["external_id"] == "@id", c


def test_portal_detection_builds_list_on_portal():
    page = '<a href="https://acme.smapply.io/prog/">Apply now</a>'
    portal_html = '<ul><li class="row"><a href="/prog/a">Open call for proposals</a></li><li class="row"><a href="/prog/b">Grant round 2027</a></li></ul>'
    with patched(er, "get", lambda u, **k: (200, "text/html", portal_html.encode())):
        out, hosts = er.portal_candidates(page, "https://acme.org/")
    assert hosts == ["acme.smapply.io"] and out[0]["adapter_config"]["list"]["url"] == "https://acme.smapply.io/prog/", out


def test_self_dated_and_yearless():
    rx = er.self_candidates("<p>Application deadline: March 15, 2027.</p>")[0]["adapter_config"]["self"]["deadline_regex"]
    assert re.search(rx, "Application deadline: March 15, 2027.", re.I).group(1) == "March 15, 2027"
    y = er.self_candidates("<p>Applications due May 1 to June 15.</p>")[0]["adapter_config"]["self"]
    assert y["assume_next_year"] is True and re.search(y["deadline_regex"], "Applications due May 1 to June 15.", re.I).group(1) == "May 1"


def test_propose_gate_and_rank():
    items = [{"id": 1, "title": "Climate Resilience Fund call for proposals", "url": "/c/1", "closeDate": "2027-03-15"},
             {"id": 2, "title": "Soil health grant opportunity", "url": "/c/2", "closeDate": "2027-06-01"}]
    page = ('<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"pageProps": {"calls": items}}}) + "</script>"
            + '<ul><li class="row"><a href="/x/a">Open call for proposals</a></li><li class="row"><a href="/x/b">Grant round 2027</a></li></ul>'
            + "<p>Application deadline: March 15, 2027.</p>")

    def fake_engine(cand, url):
        if cand["adapter_config"].get("embedded"):
            s = [{"title": "Climate Resilience Fund call", "url": "/c/1", "deadline": "2027-03-15"},
                 {"title": "Soil health grant", "url": "/c/2", "deadline": "2027-06-01"}]
            return {"ok": True, "count": 2, "open": 2, "sample": s}
        return {"ok": True, "count": 2, "open": 0, "sample": [{"title": "About us", "url": "/a"}, {"title": "Our team", "url": "/b"}]}
    with patched(er, "engine_check", fake_engine), patched(er, "get", lambda u, **k: (404, "", b"")):
        props, gaps = er.propose({"_maps": []}, "https://x.org/p", page)
    assert props[0]["stage"] == "embedded" and props[0]["ok"], props
    assert any(p["stage"] == "list" and not p["ok"] for p in props), props
    assert any("gate failed" in g for g in gaps), gaps
    v = er.decide({"text_len": 2000, "status": 200}, {}, [], None, props)
    assert v[0] == "json_api" and v[2]["adapter_config"]["embedded"] == "next_data", v


def test_decide_ignores_rejected_proposals():
    p = [{"stage": "list", "ok": False, "adapter": "html", "adapter_config": {}, "count": 0, "open": 0}]
    assert er.decide({"text_len": 1600, "status": 200}, {"rendered_text_len": 1700}, [], None, p)[0] == "html_ok"


def test_get_retries_429_then_succeeds():
    seq = [(429, "text/html", b""), (200, "text/html", b"ok")]
    with patched(er, "_get1", lambda *a, **k: seq.pop(0)), patched(er.time, "sleep", lambda s: None):
        assert er.get("https://x.org/")[0] == 200


# ---- stage T: templates (offline fixtures; engine_check and get are patched) ----
TPL_CFGS = [
    {"id": "a1", "name": "Alpha Fund", "url": "https://alpha.org/grants", "adapter": "rss", "feed_url": "https://alpha.org/feed/",
     "adapter_config": {"auto_vet": False, "filter": {"any": ["call for"], "fields": "title"}}, "mode": "calls", "collect_verified_at": "2026-12-09T00:00:00Z", "harness": {"ok": True, "count": 2}},
    {"id": "a2", "name": "Beta Fund", "url": "https://beta.org/news", "adapter": "rss", "feed_url": "https://beta.org/feed/",
     "adapter_config": {"auto_vet": False, "filter": {"any": ["rfp"], "fields": "title"}}, "mode": "calls", "collect_verified_at": "2026-12-09T00:00:00Z", "harness": {"ok": True, "count": 1}},
    {"id": "a3", "name": "Gamma", "url": "https://gamma.org/", "adapter": "html", "mode": "calls",
     "adapter_config": {"list": {"url": "https://gamma.org/calls", "item": "div.views-row", "title": "a"}}, "harness": {"ok": True, "count": 0}},
    {"id": "a4", "name": "Delta", "url": "https://delta.org/", "adapter": "html", "mode": "calls",
     "adapter_config": {"list": {"item": "div.views-row", "title": "a"}}, "harness": {"ok": False, "count": 3}},
]


def test_fingerprint_hits_and_misses():
    assert er.detect_platforms("https://x.org/", '<link href="/wp-content/themes/a.css">') == ["wordpress"]
    assert er.detect_platforms("https://x.org/", '<div class="views-row">') == ["drupal"]
    assert er.detect_platforms("https://www.usbr.gov/grants", "") == ["us_federal"]
    assert er.detect_platforms("https://minciencias.gov.co/x", "") == []
    assert er.detect_platforms("https://x.org/", "plain text") == []


def test_verified_only_and_rebuild_is_deterministic():
    doc = er.build_templates(PAIRS)
    assert json.dumps(doc, sort_keys=True) == json.dumps(er.build_templates(list(reversed(PAIRS))), sort_keys=True)
    assert doc["built_from"] == {"configs": 4, "verified": 2}  # a3 verified an empty list, a4 failed harness: both out
    assert len(doc["templates"]) == 1
    t = doc["templates"][0]
    assert t["id"] == "wordpress-calls-rss-feed" and t["verified_count"] == 2 and t["path_slot"] == "feed_url"
    assert t["paths"] == ["/feed/", "/news/feed/", "/rss/"]
    assert t["config"]["adapter_config"]["filter"] == er.DEFAULT_FILTER and [e["id"] for e in t["examples"]] == ["a1", "a2"]


def test_rebuild_file_bytes_identical():
    import tempfile
    d = tempfile.mkdtemp()
    for c in TPL_CFGS:
        with open(os.path.join(d, c["id"] + ".json"), "w", encoding="utf-8") as f:
            json.dump(c, f)
    out1, out2 = os.path.join(tempfile.mkdtemp(), "t1.json"), os.path.join(tempfile.mkdtemp(), "t2.json")  # outputs stay out of the cfg dir
    er.rebuild_templates(out1, [(d, "offsetmap")])
    er.rebuild_templates(out2, [(d, "offsetmap"), (os.path.join(d, "missing"), "salsav")])  # explicit sources: missing dirs are skipped
    assert open(out1, "rb").read() == open(out2, "rb").read()


def test_template_fill_and_rss_candidates_not_collapsed():
    tpls = er.build_templates(PAIRS)["templates"]
    cands = er.template_candidates(tpls, "https://newfund.org/", '<a href="/wp-content/x">x</a>')
    assert [c["feed_url"] for c in cands] == ["https://newfund.org/feed/", "https://newfund.org/news/feed/", "https://newfund.org/rss/"]
    assert all(c["template"] == "wordpress-calls-rss-feed" and c["kind"] == "calls" for c in cands)
    assert er.template_candidates(tpls, "https://newfund.org/", "plain page") == []  # no fingerprint, and no generic template qualifies


def test_propose_stage_t_ranks_and_flag_off():
    tpls = er.build_templates(PAIRS)["templates"]
    body = '<html><body><p>Our grants</p><a href="/wp-content/x">x</a></body></html>'
    calls = []

    def fake_check(cand, url):
        calls.append(cand.get("feed_url") or cand["adapter_config"].get("url"))
        if cand.get("feed_url") == "https://newfund.org/news/feed/":
            return {"ok": True, "count": 2, "open": 1, "sample": [{"title": "Call for proposals: Soil", "url": "https://newfund.org/a", "deadline": None},
                                                                  {"title": "Open call: Water grant", "url": "https://newfund.org/b", "deadline": None}]}
        return {"ok": False, "error": "no feed"}

    alive = lambda u, *a, **k: (200, {}, b"<rss/>") if u.endswith(("/feed/", "/news/feed/")) else (404, {}, b"")
    with patched(er, "engine_check", fake_check), patched(er, "get", alive):
        props, _ = er.propose({"_maps": []}, "https://newfund.org/", body, tpls)
        assert props[0]["ok"] and props[0]["template"] == "wordpress-calls-rss-feed" and props[0]["feed_url"] == "https://newfund.org/news/feed/"
        assert "https://newfund.org/feed/" in calls and "https://newfund.org/news/feed/" in calls  # distinct feed_urls are both replayed
        assert "https://newfund.org/rss/" not in calls  # a 404 path is probed once and never replayed
        assert len(set(calls)) == len(calls)
        calls.clear()
        props_off, _ = er.propose({"_maps": []}, "https://newfund.org/", body, None)  # --no-templates
        assert calls == [] and all(p["template"] is None for p in props_off)


def test_decide_template_rss_keeps_feed():
    p = {"stage": "template", "kind": "calls", "template": "wordpress-calls-rss-feed", "ok": True, "adapter": "rss",
         "feed_url": "https://newfund.org/news/feed/", "adapter_config": {"auto_vet": False, "filter": {}}, "count": 2, "open": 1}
    v = er.decide({"text_len": 1600, "status": 200}, {"rendered_text_len": 0}, [], None, [p])
    assert v[0] == "rss" and v[2]["feed_url"] == "https://newfund.org/news/feed/"

PAIRS = [(c, {"offsetmap"}) for c in TPL_CFGS]


def generic_fixture(n):
    return [{"id": f"g{i}", "url": f"https://g{i}.org/", "name": f"G{i}", "adapter": "rss", "feed_url": f"https://g{i}.org/rss.xml", "mode": "calls",
             "adapter_config": {"auto_vet": False, "filter": {"any": ["grant"]}}, "collect_verified_at": "2026-12-09T00:00:00Z", "harness": {"ok": True, "count": 1}} for i in range(n)]


def test_is_verified_reads_verified_json():
    c = {"id": "v1", "adapter": "rss", "harness": None}
    assert not er.is_verified(c, {"offsetmap"}, {})
    assert er.is_verified(c, {"offsetmap"}, {"offsetmap": {"v1": {"verified_at": "2026-12-09T00:00:00Z"}}})
    assert not er.is_verified(c, {"salsav"}, {"offsetmap": {"v1": {}}})  # the id must be verified under one of the cfg's own repos
    assert er.is_verified({"id": "v2", "adapter": "rss", "collect_verified_at": "2026-12-09T00:00:00Z"})  # live timestamp branch


def test_harness_only_cfg_is_not_verified():  # harness runs are not production evidence
    c = {"id": "h1", "adapter": "rss", "harness": {"ok": True, "count": 3}}
    assert not er.is_verified(c, {"offsetmap"}, {})
    assert er.build_templates([(c, {"offsetmap"})])["built_from"]["verified"] == 0


def test_html_list_without_item_and_skip_wording_never_templated():
    anchor = {"id": "n1", "name": "N", "url": "https://n.org/", "adapter": "html", "mode": "calls", "collect_verified_at": "2026-12-09T00:00:00Z",
              "adapter_config": {"list": {"url": "https://n.org/calls", "match": "grant", "link": "a", "title": "a"}}}
    assert er.build_templates([(anchor, {"offsetmap"})])["templates"] == []  # an anchor-level list has no item selector: no template
    k = {**anchor, "id": "k1", "adapter_config": {"list": {"url": "https://k.org/calls", "item": "div.card", "title": "a", "skip": "Winner|Feature Story"}}}
    k2 = {**k, "id": "k2", "url": "https://j.org/", "adapter_config": {**k["adapter_config"], "list": {**k["adapter_config"]["list"], "url": "https://j.org/calls"}}}
    txt = json.dumps(er.build_templates([(k, {"offsetmap"}), (k2, {"offsetmap"})]))  # two hosts share the route word "calls"
    assert '"Winner' not in txt and "Feature Story" not in txt and '"skip"' not in txt  # funder skip wording is dropped from the skeleton
    assert len(json.loads(txt)["templates"]) == 1


def test_real_cfg_skip_values_never_reach_committed_templates():  # every funder skip string from the real cfg dirs is absent from templates.json
    txt = open(er.TEMPLATES_PATH, encoding="utf-8").read()
    skips = set()
    for d, _ in er.CFG_SOURCES:
        for fn in os.listdir(d):
            if fn.endswith(".json"):
                c = json.load(open(os.path.join(d, fn), encoding="utf-8"))
                sk = ((c.get("adapter_config") or {}).get("list") or {}).get("skip")
                if sk:
                    skips.add(sk)
    assert skips and not [s for s in skips if s in txt]


def test_default_rebuild_fails_when_a_source_dir_is_missing():
    import tempfile
    saved = er.CFG_SOURCES
    er.CFG_SOURCES = [(os.path.join(tempfile.mkdtemp(), "no-cfg-dir"), "offsetmap")]
    try:
        er.rebuild_templates(os.path.join(tempfile.mkdtemp(), "t.json"))
    except FileNotFoundError:
        return
    finally:
        er.CFG_SOURCES = saved
    raise AssertionError("missing default source dir was skipped")


def test_page_watch_excluded_and_differing_selectors_split():
    page = {"id": "pw", "url": "https://p.org/", "adapter": "html", "mode": "page", "adapter_config": {}, "collect_verified_at": "2026-12-09T00:00:00Z", "harness": {"ok": True, "count": 3}}
    t1 = {"id": "s1", "url": "https://s1.org/", "adapter": "html", "mode": "calls",
          "adapter_config": {"list": {"url": "https://s1.org/calls", "item": "div.card", "title": "a"}}, "collect_verified_at": "2026-12-09T00:00:00Z", "harness": {"ok": True, "count": 2}}
    t2 = {**t1, "id": "s2", "url": "https://s2.org/", "adapter_config": {"list": {"url": "https://s2.org/calls", "item": "div.card", "title": "h2,h3,h4", "link": "a[href]"}}}
    doc = er.build_templates([(page, {"offsetmap"}), (t1, {"offsetmap"}), (t2, {"offsetmap"})])
    assert doc["built_from"]["verified"] == 2 and len(doc["templates"]) == 2  # the page watch is no template; a different title selector is another shape
    assert all(t["verified_count"] == 1 for t in doc["templates"])


def test_generic_tier_fires_at_three_members_only():
    two = er.build_templates([(c, {"offsetmap"}) for c in generic_fixture(2)])["templates"]
    assert er.template_candidates(two, "https://newsite.org/", "plain page") == []
    three = er.build_templates([(c, {"offsetmap"}) for c in generic_fixture(3)])["templates"]
    assert three[0]["platform"] == "generic" and three[0]["verified_count"] == 3
    assert "https://newsite.org/rss.xml" in [c["feed_url"] for c in er.template_candidates(three, "https://newsite.org/", "plain page")]


def test_gate_failing_template_is_not_kept_or_decided():
    tpls = er.build_templates(PAIRS)["templates"]
    off_topic = {"ok": True, "count": 2, "open": 0, "sample": [{"title": "About us", "url": "https://newfund.org/a", "deadline": None},
                                                               {"title": "History", "url": "https://newfund.org/b", "deadline": None}]}
    alive = lambda u, *a, **k: (200, {}, b"<rss/>")
    with patched(er, "engine_check", lambda cand, url: off_topic), patched(er, "get", alive):
        props, _ = er.propose({"_maps": []}, "https://newfund.org/", '<a href="/wp-content/x">x</a>', tpls)
    assert props and not any(p["ok"] for p in props)
    assert er.decide({"text_len": 1600, "status": 200}, {"rendered_text_len": 0}, [], None, props)[0] != "rss"


def test_decide_calls_template_ties_with_feed_on_open_items():
    feed = {"kind": "feed", "url": "https://f.org/feed/", "status": 200, "feed_items": 2}
    tp = {"stage": "template", "kind": "calls", "template": "t-html", "ok": True, "adapter": "html", "adapter_config": {"list": {"url": "https://f.org/c", "item": "li"}},
          "feed_url": None, "count": 5, "open": 2}
    A, B = {"text_len": 1600, "status": 200}, {"rendered_text_len": 0}
    assert er.decide(A, B, [feed], None, [tp])[0] == "rss"  # open 2 ties the feed's 2 items: the feed wins
    tp["open"] = 3
    assert er.decide(A, B, [feed], None, [tp])[0] == "html_list"


def test_committed_templates_equal_rebuild():
    import tempfile
    out = os.path.join(tempfile.mkdtemp(), "t.json")
    er.rebuild_templates(out)
    assert open(out, "rb").read() == open(er.TEMPLATES_PATH, "rb").read()


def test_templates_never_carry_auto_vet():  # a Stage T proposal must not auto-list calls into a live config
    def walk(v):
        if isinstance(v, dict):
            assert v.get("auto_vet") is not True
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    with open(er.TEMPLATES_PATH, encoding="utf-8") as f:
        tpls = json.load(f)["templates"]
    walk(tpls)
    assert tpls and all(t["config"]["adapter_config"].get("auto_vet") is False for t in tpls)  # the key is required on every template
    ac = er._skeleton({"adapter": "html", "adapter_config": {"auto_vet": True, "listing_url": "https://x.example/a"}}, "list")[0]["adapter_config"]
    assert ac["auto_vet"] is False
    assert er._skeleton({"adapter": "html", "adapter_config": {"self": {"deadline_regex": "x"}}}, "cycle")[0]["adapter_config"]["auto_vet"] is False
    assert er._skeleton({"adapter": "eu_ft", "adapter_config": {"query": "x"}}, "calls")[0]["adapter_config"]["auto_vet"] is False


def test_template_paths_are_routes_only():  # no query, fragment, key/account parameter or id-like segment in any template path
    id_like = re.compile(r"[A-Za-z]+[-_]?\d+[-_]\d+|\d{6,}")
    with open(er.TEMPLATES_PATH, encoding="utf-8") as f:
        tpls = json.load(f)["templates"]
    for t in tpls:
        for p in t["paths"]:
            assert not re.search(r"[?#=&]", p) and not re.search(r"key|token|subscription|account|secret", p, re.I), p
            assert not any(id_like.search(s) for s in p.split("/")), p
            assert p != "/" and len([w for w in p.split("/") if w]) <= er.MAX_ROUTE_SEGMENTS, p  # no bare homepage, no deep vendor tree
            assert not re.search(r"saralux|m360|macfound|innovate-uk|eere|methane-removal|extensions|suitescript|\d+\.\d+\.\d+", p, re.I), p  # known funder and vendor literals
    assert er._path("https://x.org/competitions?status=Active#top") == "/competitions"
    assert er._path("https://x.org/programs/PGA-GLOBAL-22-03/updates") is None
    assert er._path("https://x.org/scs/Saralux?c=9336228&n=2") == "/scs/Saralux"
    assert er._path("https://x.org/?s=grant") is None  # search on the homepage: no bare "/" route
    assert all(set(e) == {"id"} for t in tpls for e in t["examples"])  # funder names are not kept


def test_route_vocab_keeps_shared_words_only():  # a word under one funder host is that funder's literal, not a route
    cfgs = [({"adapter": "json_api", "adapter_config": {"url": "https://a.org/scs/Saralux/x/y"}}, "r"),
            ({"adapter": "json_api", "adapter_config": {"url": "https://b.org/grants/feed"}}, "r"),
            ({"adapter": "html", "adapter_config": {"list": {"url": "https://c.org/grants"}}}, "r")]
    vocab = er._route_vocab(cfgs)
    assert "grants" in vocab and "saralux" not in vocab and "scs" not in vocab
    assert er._generic_route("/grants/", vocab) and not er._generic_route("/scs/Saralux", vocab) and not er._generic_route("/", vocab)


def test_rebuild_rejects_differing_duplicate_ids():
    import tempfile
    d1, d2 = tempfile.mkdtemp(), tempfile.mkdtemp()
    for d, cfg in ((d1, TPL_CFGS[0]), (d2, {**TPL_CFGS[0], "name": "Other"})):
        with open(os.path.join(d, "a1.json"), "w", encoding="utf-8") as f:
            json.dump(cfg, f)
    try:
        er.rebuild_templates(os.path.join(tempfile.mkdtemp(), "t.json"), [(d1, "offsetmap"), (d2, "salsav")], os.path.join(d1, "none.json"))
    except ValueError:
        return
    raise AssertionError("differing duplicate ids must raise")



if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("pass", name)
    print("ok")
