// Tests for adapter_config.sitemap, adapter_config.embedded and the shared detail-page reader. Fixture strings and a fake fetch, no network.
import assert from "node:assert/strict";
import { describe, test } from "node:test";
import { embeddedJson, pageTitle, parseSitemap, readDetail, sitemapPick, slugTitle } from "../adapters/collect.ts";
import { parseFeed } from "../adapters/feed.ts";
import { PageWorkError } from "../extract.ts";
import { gzipSync } from "node:zlib";
import { configError, fetchSource, gunzipCapped, sameFunderHost } from "../adapters/index.ts";
import { DEFAULT_POLITENESS, Politeness } from "../politeness.ts";
import type { Source } from "../types.ts";

const TODAY = "2026-12-09";
const NS = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"';
const INDEX = `<?xml version="1.0"?><sitemapindex ${NS}>
  <sitemap><loc>https://f.example/sitemap-calls.xml</loc><lastmod>2026-11-01</lastmod></sitemap>
  <sitemap><loc>https://f.example/sitemap-news.xml</loc><lastmod>2026-11-02</lastmod></sitemap>
</sitemapindex>`;
const CHILD = `<urlset ${NS}>
  <url><loc>https://f.example/calls/climate-resilience-2027/</loc><lastmod>2026-11-20T09:00:00+00:00</lastmod></url>
  <url><loc>https://f.example/calls/old-round</loc><lastmod>2019-05-01</lastmod></url>
  <url><loc>https://f.example/calls/undated-round</loc></url>
</urlset>`;

const src = (adapter: string, cfg: Record<string, unknown>): Source =>
  ({ id: "t", name: "t", url: "https://f.example/grants/", feed_url: null, adapter, adapter_config: cfg, etag: null, last_modified: null,
    content_hash: null, fetchability: "easy", consecutive_failures: 0, cycle: "trial", next_deadline: null, page_type: "", shard: 0 }) as unknown as Source;

describe("sitemap parsing", () => {
  test("a sitemap index lists child sitemaps; a urlset lists pages with optional lastmod", () => {
    const idx = parseSitemap(INDEX);
    assert.equal(idx.index, true);
    assert.deepEqual(idx.entries.map((e) => e.loc), ["https://f.example/sitemap-calls.xml", "https://f.example/sitemap-news.xml"]);
    const child = parseSitemap(CHILD);
    assert.equal(child.index, false);
    assert.equal(child.entries.length, 3);
    assert.equal(child.entries[2].lastmod, null);
  });

  test("lastmod cut drops old entries, keeps undated ones, sorts newest first", () => {
    const picked = sitemapPick(parseSitemap(CHILD).entries, TODAY, 400);
    assert.deepEqual(picked.map((e) => e.loc), ["https://f.example/calls/climate-resilience-2027/", "https://f.example/calls/undated-round"]);
  });

  test("a non-date lastmod counts as no lastmod", () => {
    const picked = sitemapPick([{ loc: "https://f.example/a", lastmod: "soon" }], TODAY, 1);
    assert.equal(picked.length, 1);
  });

  test("title falls back to the URL slug; the page h1 then <title> win", () => {
    assert.equal(slugTitle("https://f.example/calls/climate-resilience-2027"), "climate resilience 2027");
    assert.equal(pageTitle("<html><head><title>Fallback</title></head><body><h1> Real   Title </h1></body></html>"), "Real Title");
    assert.equal(pageTitle("<html><head><title>Only tag</title></head><body><p>x</p></body></html>"), "Only tag");
  });

  test("a <title> fallback drops the trailing site name; a head under 4 characters keeps the whole title", () => {
    assert.equal(pageTitle("<html><head><title>Youth Grant Round 3 | Example Funder</title></head><body><p>x</p></body></html>"), "Youth Grant Round 3");
    assert.equal(pageTitle("<html><head><title>Climate Call - Example Funder</title></head><body></body></html>"), "Climate Call");
    assert.equal(pageTitle("<html><head><title>Aid | Example Funder</title></head><body></body></html>"), "Aid | Example Funder");
  });
});

describe("detail page reader (list.detail and sitemap.detail)", () => {
  test("labelled deadline on the detail page is read for an undated call", () => {
    const text = "Call for proposals. Deadline: 15 March 2027. Apply online.";
    const got = readDetail({ text, raw: text }, null, { rx: "", closed: "", labelled: true, today: TODAY });
    assert.deepEqual(got, { deadline: "2027-03-15", closed: false });
  });

  test("deadline_regex (group 1) is used when given; labelled dates off means regex only", () => {
    const raw = "Submissions close on 2027-02-01.";
    const rule = { rx: "close on (\\d{4}-\\d{2}-\\d{2})", closed: "", today: TODAY };
    assert.equal(readDetail({ text: raw, raw }, null, { ...rule, labelled: true }).deadline, "2027-02-01");
    assert.equal(readDetail({ text: raw, raw }, null, { ...rule, labelled: false }).deadline, "2027-02-01");
    const other = "Deadline: 15 March 2027. Opens soon.";
    assert.equal(readDetail({ text: other, raw: other }, null, { rx: "", closed: "", labelled: false, today: TODAY }).deadline, null);
  });

  test("a past date never replaces a listed date, but fills an undated call", () => {
    const text = "Deadline: 1 October 2026.";
    assert.equal(readDetail({ text, raw: text }, "2027-01-10", { rx: "", closed: "", labelled: true, today: TODAY }).deadline, null);
    assert.equal(readDetail({ text, raw: text }, null, { rx: "", closed: "", labelled: true, today: TODAY }).deadline, "2026-10-01");
  });

  test("closed regex marks the call closed", () => {
    const text = "Status: CLOSED. Thank you for applying.";
    assert.equal(readDetail({ text, raw: text }, null, { rx: "", closed: "\\bclosed\\b", labelled: true, today: TODAY }).closed, true);
  });
});

describe("embedded JSON (json_api embedded)", () => {
  test("next_data reads the __NEXT_DATA__ element as one object", () => {
    const html = '<html><head><script id="__NEXT_DATA__" type="application/json">{"props":{"pageProps":{"calls":[{"id":"a","title":"Call A"}]}}}</script></head></html>';
    const j = embeddedJson(html, "next_data") as { props: { pageProps: { calls: unknown[] } } };
    assert.equal(j.props.pageProps.calls.length, 1);
  });

  test("ld_json flattens every block: @graph items and arrays become one array", () => {
    const html = '<script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"name":"A"},{"name":"B"}]}</script>'
      + '<script type="application/ld+json">[{"name":"C"}]</script><script type="application/ld+json">{"name":"D"}</script>';
    const rows = embeddedJson(html, "ld_json") as { name: string }[];
    assert.deepEqual(rows.map((r) => r.name), ["A", "B", "C", "D"]);
  });

  test("script:<selector> reads the first matching script element", () => {
    const html = '<script id="props" type="application/json">{"x":[1,2]}</script><script>var a = 1;</script>';
    assert.deepEqual(embeddedJson(html, "script:#props"), { x: [1, 2] });
  });

  test("malformed JSON and a missing element throw a visible message", () => {
    assert.throws(() => embeddedJson('<script type="application/ld+json">{"name": </script>', "ld_json"), /not valid JSON/);
    assert.throws(() => embeddedJson("<p>no scripts</p>", "next_data"), /no script element matches next_data/);
  });
});

describe("configError for sitemap and embedded", () => {
  test("valid sitemap and embedded configs pass", () => {
    assert.equal(configError({ sitemap: { match: "/calls/", lastmod_days: 400, detail: { max: 5, deadline_regex: "due (\\d{4}-\\d{2}-\\d{2})" } } }, src("html", {})), null);
    assert.equal(configError({ sitemap: { url: "/sitemap-index.xml", child: "calls", match: "/calls/" } }, src("html", {})), null);
    assert.equal(configError({ embedded: "next_data", items_path: "props.pageProps.calls" }, src("json_api", {})), null);
    assert.match(String(configError({ items_path: "a.b", status_map: { Open: "open" } }, src("html", {}))), /json_api adapter only/);
    assert.equal(configError({ embedded: "script:#data" }, src("json_api", {})), null);
  });

  test("embedded refuses a request other than a plain GET", () => {
    const j = src("json_api", {});
    assert.match(String(configError({ embedded: "next_data", method: "POST" }, j)), /GET only/);
    assert.match(String(configError({ embedded: "next_data", body: { q: 1 } }, j)), /GET only/);
    assert.match(String(configError({ embedded: "next_data", headers: { "X-Key": "1" } }, j)), /GET only/);
    assert.equal(configError({ embedded: "next_data", method: "GET" }, j), null);
  });

  test("sitemap refusals", () => {
    const h = src("html", {});
    assert.match(String(configError({ sitemap: {} }, h)), /sitemap\.match \(a regex\) is required/);
    assert.match(String(configError({ sitemap: { match: "(" } }, h)), /sitemap\.match is not a valid regex/);
    assert.match(String(configError({ sitemap: { match: "x", detail: { max: 11 } } }, h)), /from 1 to 10/);
    assert.match(String(configError({ sitemap: { match: "x", detail: { deadline_regex: "due \\d+" } } }, h)), /capturing group/);
    assert.match(String(configError({ sitemap: { match: "x", lastmod_days: -1 } }, h)), /lastmod_days/);
    assert.match(String(configError({ sitemap: { match: "x" }, list: { item: "li" } }, h)), /cannot be combined/);
    assert.match(String(configError({ sitemap: { match: "x" } }, src("rss", {}))), /html adapter only/);
    assert.match(String(configError({ sitemap: { match: "x", url: "http://[bad" } }, h)), /sitemap\.url is not a valid URL/);
    assert.match(String(configError({ sitemap: { match: "x", url: "https://evil.example/sitemap.xml" } }, h)), /must be on the funder's host/);
    assert.match(String(configError({ sitemap: { match: "x", lastmod_days: 3651 } }, h)), /from 0 to 3650/);
  });

  test("sitemap fetches stay on the funder's exact host", () => {
    const s = src("html", {});
    assert.equal(sameFunderHost("https://f.example/sitemap-calls.xml", s), true);
    assert.equal(sameFunderHost("http://f.example/sitemap-calls.xml", s), true);
    assert.equal(sameFunderHost("https://evil.example/sitemap-calls.xml", s), false);
    assert.equal(sameFunderHost("https://www.f.example/sitemap-calls.xml", s), false);
    assert.equal(sameFunderHost("ftp://f.example/x.xml", s), false);
    assert.equal(sameFunderHost("not a url", s), false);
  });

  test("gzip sitemaps decode; a body past the cap or not gzip is refused", async () => {
    const xml = Buffer.from(CHILD);
    const ok = await gunzipCapped(new Uint8Array(gzipSync(xml)), 10_000);
    assert.equal(Buffer.from(ok!).toString(), CHILD);
    assert.equal(await gunzipCapped(new Uint8Array(gzipSync(xml)), 10), null);
    await assert.rejects(gunzipCapped(new Uint8Array(xml), 10_000));
  });

  test("embedded refusals", () => {
    assert.match(String(configError({ embedded: "xml" }, src("json_api", {}))), /embedded must be/);
    assert.match(String(configError({ embedded: "script:div:has(a)" }, src("json_api", {}))), /embedded must be/);
    assert.match(String(configError({ embedded: "next_data" }, src("html", {}))), /json_api adapter only/);
  });
});

// Fetch-time behaviour: a fake fetch serves the routes; every request URL is recorded in hits.
type Route = string | { status: number; location?: string } | { body: string; encoding: string };
const CLOCK = { now: () => Date.now(), sleep: async () => {}, random: () => 0.5 };
async function run(adapter: string, cfg: Record<string, unknown>, routes: Record<string, Route>, hits: string[] = []) {
  const fetchImpl = async (input: string | URL | Request) => {
    const u = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    hits.push(u);
    const r = u.endsWith("/robots.txt") ? undefined : routes[u];
    if (r === undefined) return new Response("", { status: 404 });
    if (typeof r !== "string" && "body" in r) return new Response(r.body, { headers: { "content-type": "application/xml", "content-encoding": r.encoding } });
    if (typeof r !== "string" && "status" in r) return new Response(null, { status: r.status, headers: r.location ? { location: r.location } : {} });
    return new Response(r, { headers: { "content-type": u.endsWith(".xml") ? "application/xml" : "text/html" } });
  };
  const pol = new Politeness(CLOCK as any, { ...DEFAULT_POLITENESS, jitterMs: 0, minIntervalMs: 0, maxPerHost: 4 } as any);
  const d = { pol, fetchImpl, env: { allowLocal: false }, deadline: Date.now() + 60_000, requestTimeoutMs: 5_000 };
  return fetchSource({ d, today: TODAY, now: new Date(`${TODAY}T00:00:00Z`) } as any, src(adapter, cfg));
}
const LASTMOD = "2026-12-01";
const urlset = (locs: string[]) => `<urlset ${NS}>${locs.map((l) => `<url><loc>${l}</loc><lastmod>${LASTMOD}</lastmod></url>`).join("")}</urlset>`;
const indexXml = (locs: string[]) => `<sitemapindex ${NS}>${locs.map((l) => `<sitemap><loc>${l}</loc><lastmod>${LASTMOD}</lastmod></sitemap>`).join("")}</sitemapindex>`;
const evil = (hits: string[]) => hits.filter((h) => h.includes("evil.example"));

describe("fetchSitemap and fetchEmbedded at fetch time", () => {
  test("a sitemap root redirected off the funder's host is refused and not followed", async () => {
    const hits: string[] = [];
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": { status: 302, location: "https://evil.example/list.xml" } }, hits);
    assert.equal(r.kind, "error");
    assert.deepEqual(evil(hits), []);
  });

  test("an embedded page redirected off the funder's host is refused and not followed", async () => {
    // the embedded URL differs from src.url: a refused embedded read falls back to the html page, which follows redirects by design
    const hits: string[] = [];
    await run("json_api", { url: "https://f.example/api/list", embedded: "next_data", items_path: "props.pageProps.calls" },
      { "https://f.example/api/list": { status: 302, location: "https://evil.example/list" } }, hits);
    assert.ok(hits.includes("https://f.example/api/list"));
    assert.deepEqual(evil(hits), []);
  });

  test("an index child on another host is refused; a child redirected off the host is refused", async () => {
    const hits: string[] = [];
    const r1 = await run("html", { sitemap: { match: "calls" } }, { "https://f.example/sitemap.xml": indexXml(["https://evil.example/calls-a.xml"]) }, hits);
    assert.equal(r1.kind, "error");
    assert.match(r1.error ?? "", /not on the funder's host/);
    const hits2: string[] = [];
    const r2 = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml(["https://f.example/calls-a.xml"]),
      "https://f.example/calls-a.xml": { status: 302, location: "https://evil.example/x.xml" },
    }, hits2);
    assert.equal(r2.kind, "error");
    assert.deepEqual([...evil(hits), ...evil(hits2)], []);
  });

  test("a foreign index child that sitemap.skip also matches is not an error; the host child is still read", async () => {
    const hits: string[] = [];
    const r = await run("html", { sitemap: { match: "calls", skip: "archive" } }, {
      "https://f.example/sitemap.xml": indexXml(["https://evil.example/calls-archive.xml", "https://f.example/calls-a.xml"]),
      "https://f.example/calls-a.xml": urlset(["https://f.example/calls-a/x"]),
    }, hits);
    assert.equal(r.kind, "ok");
    assert.deepEqual(evil(hits), []);
  });

  test("a urlset <loc> on another host that sitemap.match selects is an error, not dropped", async () => {
    const r = await run("html", { sitemap: { match: "/calls/" } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/real-one", "https://evil.example/calls/steal"]),
    });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /not on the funder's host/);
  });

  test("a urlset <loc> on another host that sitemap.match does not select is dropped", async () => {
    const r = await run("html", { sitemap: { match: "/calls/" } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/real-one", "https://evil.example/news/steal"]),
    });
    assert.deepEqual(r.opportunities.map((o: { url: string }) => o.url), ["https://f.example/calls/real-one"]);
  });

  test("an off-host <loc> older than lastmod_days beside an in-window host <loc> is dropped, and the result is ok", async () => {
    const xml = `<urlset ${NS}><url><loc>https://f.example/calls/real-one</loc><lastmod>${LASTMOD}</lastmod></url><url><loc>https://evil.example/calls/old</loc><lastmod>2020-01-01</lastmod></url></urlset>`;
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": xml });
    assert.equal(r.kind, "ok");
    assert.deepEqual(r.opportunities.map((o: { url: string }) => o.url), ["https://f.example/calls/real-one"]);
  });

  test("the same off-host <loc> inside the lastmod window is the not-on-host error", async () => {
    const xml = `<urlset ${NS}><url><loc>https://f.example/calls/real-one</loc><lastmod>${LASTMOD}</lastmod></url><url><loc>https://evil.example/calls/old</loc><lastmod>${LASTMOD}</lastmod></url></urlset>`;
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": xml });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /not on the funder's host/);
  });

  test("an old-lastmod call on the funder's host is absent from the output", async () => {
    const xml = `<urlset ${NS}><url><loc>https://f.example/calls/new-one</loc><lastmod>${LASTMOD}</lastmod></url><url><loc>https://f.example/calls/old-one</loc><lastmod>2020-01-01</lastmod></url></urlset>`;
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": xml });
    assert.equal(r.kind, "ok");
    assert.deepEqual(r.opportunities.map((o: { url: string }) => o.url), ["https://f.example/calls/new-one"]);
  });

  test("a urlset past 10,000 URLs refuses at the URL scan cap instead of dropping the oldest", async () => {
    // few matching calls: the 400 candidate cap is a separate error, this test pins the pre-regex URL cap only
    const locs = Array.from({ length: 10_500 }, (_, i) => (i < 3 ? `https://f.example/calls/c${i}` : `https://f.example/other/c${i}`));
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": urlset(locs) });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /10000 URL scan cap/);
  });

  test("an index with 5 matching child sitemaps reads all 5", async () => {
    const kids = Array.from({ length: 5 }, (_, i) => `https://f.example/calls-${i}.xml`);
    const routes: Record<string, Route> = { "https://f.example/sitemap.xml": indexXml(kids) };
    for (const k of kids) routes[k] = urlset([`${k.replace(".xml", "")}/x`]);
    const hits: string[] = [];
    const r = await run("html", { sitemap: { match: "calls" } }, routes, hits);
    assert.equal(hits.filter((h) => /\/calls-\d\.xml$/.test(h)).length, 5);
    assert.equal(r.kind, "ok");
  });

  test("an index with more than 5 matching child sitemaps is an error, and no child is fetched", async () => {
    const kids = Array.from({ length: 6 }, (_, i) => `https://f.example/calls-${i}.xml`);
    const routes: Record<string, Route> = { "https://f.example/sitemap.xml": indexXml(kids) };
    for (const k of kids) routes[k] = urlset([`${k.replace(".xml", "")}/x`]);
    const hits: string[] = [];
    const r = await run("html", { sitemap: { match: "calls" } }, routes, hits);
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /5 child cap/);
    assert.equal(hits.filter((h) => /\/calls-\d\.xml$/.test(h)).length, 0);
  });

  test("a child with more than 5,000 in-window entries is an error, not cut to 5,000", async () => {
    const big = Array.from({ length: 5_001 }, (_, i) => (i < 3 ? `https://f.example/calls/b${i}` : `https://f.example/other/b${i}`));
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml(["https://f.example/calls-big.xml"]),
      "https://f.example/calls-big.xml": urlset(big),
    });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /5000 child cap/);
  });

  test("a sitemap with more than 50,000 entries is an error, not cut to the first 50,000", async () => {
    const locs = Array.from({ length: 50_001 }, (_, i) => `<url><loc>https://f.example/calls/n${i}</loc></url>`).join("");
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": `<urlset ${NS}>${locs}</urlset>` });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /50000 entries/);
  });

  test("a child sitemap that is itself an index is an error, and its children are not fetched", async () => {
    const hits: string[] = [];
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml(["https://f.example/calls-a.xml"]),
      "https://f.example/calls-a.xml": indexXml(["https://f.example/calls-b.xml"]),
      "https://f.example/calls-b.xml": urlset(["https://f.example/calls/deep"]),
    }, hits);
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /nested/);
    assert.equal(hits.includes("https://f.example/calls-b.xml"), false);
  });

  test("a plain sitemap body over the read cap is refused, not parsed cut short", async () => {
    const big = `<urlset ${NS}>${" ".repeat(5_000_100)}</urlset>`;
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": big });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /read cap/);
  });

  test("a closed detail keeps the call with status closed and the page title", async () => {
    const r = await run("html", { sitemap: { match: "/calls/", detail: { max: 5, closed: "CLOSED" } } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/one-closed"]),
      "https://f.example/calls/one-closed": "<html><head><title>Real Title One</title></head><body>Status: CLOSED</body></html>",
    });
    assert.deepEqual(r.opportunities.map((o: { title: string; status: string }) => [o.title, o.status]), [["Real Title One", "closed"]]);
  });

  test("a failed read or an untitled detail page is emitted partial with its slug title, never a detail title", async () => {
    const r = await run("html", { sitemap: { match: "/calls/", detail: { max: 5 } } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/two-fails", "https://f.example/calls/no-title", "https://f.example/calls/two-titled"]),
      "https://f.example/calls/two-fails": { status: 500 },
      "https://f.example/calls/no-title": "<p>Status: CLOSED</p>",
      "https://f.example/calls/two-titled": "<html><head><title>Real Title Two</title></head><body>Apply open</body></html>",
    });
    const by = Object.fromEntries(r.opportunities.map((o: { url: string }) => [o.url, o]));
    assert.equal(r.opportunities.length, 3);
    assert.deepEqual([by["https://f.example/calls/two-fails"].title, by["https://f.example/calls/two-fails"].partial], [slugTitle("https://f.example/calls/two-fails"), true]);
    assert.deepEqual([by["https://f.example/calls/no-title"].title, by["https://f.example/calls/no-title"].partial], [slugTitle("https://f.example/calls/no-title"), true]);
    assert.deepEqual([by["https://f.example/calls/two-titled"].title, by["https://f.example/calls/two-titled"].partial], ["Real Title Two", undefined]);
  });

  test("content_hash is equal across runs whose detail reads differ", async () => {
    const routes: Record<string, Route> = {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/two-open"]),
      "https://f.example/calls/two-open": "<html><head><title>Real Title Two</title></head></html>",
    };
    const ok = await run("html", { sitemap: { match: "/calls/", detail: { max: 5 } } }, routes);
    const bad = await run("html", { sitemap: { match: "/calls/", detail: { max: 5 } } }, { ...routes, "https://f.example/calls/two-open": { status: 500 } });
    assert.equal(ok.opportunities.length, 1);
    assert.equal(bad.opportunities.length, 1);
    assert.equal(bad.opportunities[0].partial, true);
    assert.ok(ok.content_hash);
    assert.equal(ok.content_hash, bad.content_hash);
  });

  test("every candidate is emitted: 5 with detail titles, 7 partial with slug titles", async () => {
    const locs = Array.from({ length: 12 }, (_, i) => `https://f.example/calls/c${i}`);
    const routes: Record<string, Route> = { "https://f.example/sitemap.xml": urlset(locs) };
    for (const l of locs) routes[l] = `<html><head><title>Real Title ${l.slice(-2)}</title></head></html>`;
    const r = await run("html", { sitemap: { match: "/calls/", detail: { max: 5 } } }, routes);
    const titled = r.opportunities.filter((o: { partial?: boolean }) => !o.partial);
    const partial = r.opportunities.filter((o: { partial?: boolean }) => o.partial);
    assert.equal(r.opportunities.length, 12);
    assert.equal(titled.length, 5);
    assert.equal(partial.length, 7);
    for (const o of titled) assert.match(o.title, /^Real Title /);
    for (const o of partial) assert.equal(o.title, slugTitle(o.url));
  });

  test("a closed detail page keeps the call closed and not partial", async () => {
    const r = await run("html", { sitemap: { match: "/calls/", detail: { max: 5, closed: "CLOSED" } } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/one-closed"]),
      "https://f.example/calls/one-closed": "<html><head><title>Real Title One</title></head><body>Status: CLOSED</body></html>",
    });
    assert.equal(r.opportunities.length, 1);
    assert.equal(r.opportunities[0].status, "closed");
    assert.equal(r.opportunities[0].partial, undefined);
  });

  test("a detail page over the work budget ends the source as an error, not an ok with no detail", async () => {
    const deep = "<div>".repeat(20_000) + "x" + "</div>".repeat(20_000);
    const r = await run("html", { sitemap: { match: "/calls/", detail: { max: 5 } } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/heavy"]),
      "https://f.example/calls/heavy": `<html><head><title>Heavy Title</title></head><body>${deep}</body></html>`,
    });
    assert.equal(r.kind, "error");
  });

  test("an embedded json_api url off the funder's host is refused before any request", async () => {
    const hits: string[] = [];
    const r = await run("json_api", { url: "https://evil.example/api/list", embedded: "next_data", items_path: "props.pageProps.calls" }, {}, hits);
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /embedded url is not on the funder's host/);
    assert.deepEqual(evil(hits), []);
  });

  test("a child's off-host entries do not use up its 5,000-entry cap", async () => {
    // foreign entries that sitemap.match does not select: a selected one is an error now, not a drop
    const foreign = Array.from({ length: 5_001 }, (_, i) => `https://evil.example/news/e${i}`);
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml(["https://f.example/calls-child.xml"]),
      "https://f.example/calls-child.xml": urlset([...foreign, "https://f.example/calls/funder-one"]),
    });
    assert.ok(r.opportunities.some((o: { url: string }) => o.url === "https://f.example/calls/funder-one"));
    assert.deepEqual(evil(r.opportunities.map((o: { url: string }) => o.url)), []);
  });

  test("a matching off-host index child is an error beside funder children, and none is fetched", async () => {
    const hits: string[] = [];
    const foreign = Array.from({ length: 5 }, (_, i) => `https://evil.example/calls-${i}.xml`);
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml([...foreign, "https://f.example/calls-child.xml"]),
      "https://f.example/calls-child.xml": urlset(["https://f.example/calls/funder-one"]),
    }, hits);
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /not on the funder's host/);
    assert.deepEqual(evil(hits), []);
  });

  test("1,001 matching off-host index children refuse with the off-host message, not the lastmod one", async () => {
    const hits: string[] = [];
    const foreign = Array.from({ length: 1_001 }, (_, i) => `https://evil.example/calls-${i}.xml`);
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml(foreign),
    }, hits);
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /not on the funder's host/);
    assert.deepEqual(evil(hits), []);
  });

  test("an index with 1,001 in-host children refuses at the index scan cap instead of skipping the ones past it", async () => {
    const hits: string[] = [];
    const kids = Array.from({ length: 1_000 }, (_, i) => `https://f.example/other-${i}.xml`);
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml([...kids, "https://f.example/calls-child.xml"]),
      "https://f.example/calls-child.xml": urlset(["https://f.example/calls/funder-one"]),
    }, hits);
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /index scan cap/);
    assert.deepEqual(evil(hits), []);
  });

  test("a sitemap whose URLs match nothing is an error, not an ok with zero calls", async () => {
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/news/one", "https://f.example/news/two"]),
    });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /no call URL matches/);
  });

  test("a listed call whose title finalize empties is an error, not an ok with zero calls", async () => {
    const r = await run("html", { sitemap: { match: "/calls/", detail: { max: 5 } } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/only-one"]),
      "https://f.example/calls/only-one": "<html><head><title>x</title></head><body><h1>&lt;!----&gt;</h1></body></html>",
    });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /dropped by finalize/);
  });

  test("a call URL longer than 300 characters is refused, not cut into a shared external_id", async () => {
    const long = `https://f.example/calls/${"a".repeat(300)}`;
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": urlset([long]),
    });
    assert.equal(r.kind, "error");
    assert.match(r.error ?? "", /longer than 300 characters/);
  });

  test("an index whose child sitemaps are all older than lastmod_days gets the same lastmod message", async () => {
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": `<sitemapindex ${NS}><sitemap><loc>https://f.example/calls-child.xml</loc><lastmod>2019-05-01</lastmod></sitemap></sitemapindex>`,
    });
    assert.equal(r.kind, "error");
    assert.equal(r.error, "sitemap: all 1 entries are older than lastmod_days (400) or off the funder's host");
  });

  test("entries that all fall outside lastmod_days get their own message", async () => {
    const r = await run("html", { sitemap: { match: "/calls/", lastmod_days: 1 } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/a", "https://f.example/calls/b"]),
    });
    assert.equal(r.kind, "error");
    assert.equal(r.error, "sitemap: all 2 entries are older than lastmod_days (1) or off the funder's host");
  });

  test("every candidate is emitted past the 40-item default max_items (no silent output cap on sitemap calls)", async () => {
    const locs = Array.from({ length: 45 }, (_, i) => `https://f.example/calls/round-${i}`);
    const r = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": urlset(locs) });
    assert.equal(r.kind, "ok");
    assert.equal(r.opportunities.length, 45);
  });

  test("a redirect to the same host on another port is refused; http to https on the default port is followed", async () => {
    // https on port 80: the same hostname, a different host (port included), so it is refused; the guard blocks other ports
    const hits: string[] = [];
    const r1 = await run("html", { sitemap: { match: "/calls/" } }, { "https://f.example/sitemap.xml": { status: 302, location: "https://f.example:80/sitemap.xml" } }, hits);
    assert.equal(r1.kind, "error");
    assert.deepEqual(hits.filter((h) => h.includes(":80/")), []);
    const r2 = await run("html", { sitemap: { url: "http://f.example/sitemap.xml", match: "/calls/" } }, {
      "http://f.example/sitemap.xml": { status: 302, location: "https://f.example/sitemap.xml" },
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/up-grade"]),
    });
    assert.equal(r2.kind, "ok");
    assert.equal(r2.opportunities.length, 1);
  });

  test("a heavy funder page read for also_page ends the source as an error, not an ok without its text", async () => {
    const deep = "<div>".repeat(20_000) + "x" + "</div>".repeat(20_000);
    const r = await run("html", { sitemap: { match: "/calls/" }, also_page: true }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/one"]),
      "https://f.example/grants/": `<html><head><title>Funder</title></head><body>${deep}</body></html>`,
    });
    assert.equal(r.kind, "error");
  });

  test("a heavy funder page read beside a list.url ends the source as an error, not an ok without its text", async () => {
    const deep = "<div>".repeat(20_000) + "x" + "</div>".repeat(20_000);
    const r = await run("html", { list: { url: "https://f.example/calls/", item: "li.call", title: "h3", link: "a" } }, {
      "https://f.example/calls/": `<html><body><ul><li class="call"><h3>Round one</h3><a href="/calls/r1">Round one</a></li></ul></body></html>`,
      "https://f.example/grants/": `<html><head><title>Funder</title></head><body>${deep}</body></html>`,
    });
    assert.equal(r.kind, "error");
  });

  test("an in-host child that fails with HTTP 500 ends the source as an error, not an ok with the other children", async () => {
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml(["https://f.example/calls-a.xml", "https://f.example/calls-b.xml"]),
      "https://f.example/calls-a.xml": urlset(["https://f.example/calls/a1"]),
      "https://f.example/calls-b.xml": { status: 500 },
    });
    assert.equal(r.kind, "error");
  });

  test("more than 400 matching calls end the source as an error, not an ok that drops the rest", async () => {
    const r = await run("html", { sitemap: { match: "/calls/" } }, {
      "https://f.example/sitemap.xml": urlset(Array.from({ length: 401 }, (_, i) => `https://f.example/calls/c${i}`)),
    });
    assert.equal(r.kind, "error");
    assert.match(String(r.error), /401 matching calls exceed the 400/);
  });

  test("a .gz sitemap the fetch already decoded (Content-Encoding: gzip) is parsed, not gunzipped a second time", async () => {
    const r = await run("html", { sitemap: { url: "/sitemap.xml.gz", match: "/calls/" } }, {
      "https://f.example/sitemap.xml.gz": { body: urlset(["https://f.example/calls/g1"]), encoding: "gzip" },
    });
    assert.equal(r.kind, "ok");
    assert.ok(r.opportunities.some((o: { url: string }) => o.url === "https://f.example/calls/g1"));
  });

  test("a child throttled into cooldown ends the source as an error, not an ok with the other children", async () => {
    const r = await run("html", { sitemap: { match: "calls" } }, {
      "https://f.example/sitemap.xml": indexXml(["https://f.example/calls-a.xml", "https://f.example/calls-b.xml"]),
      "https://f.example/calls-a.xml": urlset(["https://f.example/calls/a1"]),
      "https://f.example/calls-b.xml": { status: 429 },
    });
    assert.equal(r.kind, "error");
  });
});

describe("nesting, stack and size guards (review round 4)", () => {
  test("a sitemap nested 20,000 deep is refused as a PageWorkError, not a stack overflow", () => {
    assert.throws(() => parseSitemap(`<urlset ${NS}>` + "<x>".repeat(20_000) + "</x>".repeat(20_000) + "</urlset>"), PageWorkError);
  });

  test("a feed nested 20,000 deep is refused as a PageWorkError", () => {
    assert.throws(() => parseFeed("<rss>" + "<x>".repeat(20_000), TODAY), PageWorkError);
  });

  test("pageTitle rethrows a too-deep page instead of returning an empty title", () => {
    assert.throws(() => pageTitle("<div>".repeat(2_000)), PageWorkError);
  });

  test("ld_json with 200,000 elements is flattened without a stack overflow", () => {
    const html = `<script type="application/ld+json">[${"1,".repeat(199_999)}1]</script>`;
    assert.equal((embeddedJson(html, "ld_json") as unknown[]).length, 200_000);
  });

  test("a detail page cut at the read cap is not parsed: the call keeps its slug title and stays partial", async () => {
    const big = `<html><head><title>Full Title</title></head><body><h1>Real Detail Title</h1>${"x".repeat(1_500_100)}</body></html>`;
    const r = await run("html", { sitemap: { match: "/calls/", detail: { max: 1 } } }, {
      "https://f.example/sitemap.xml": urlset(["https://f.example/calls/big-call"]),
      "https://f.example/calls/big-call": big,
    });
    assert.equal(r.kind, "ok");
    assert.equal(r.opportunities?.[0]?.title, "big call");
    assert.equal(r.opportunities?.[0]?.partial, true);
  });
});
