/* sub-merge v2.0 - Cloudflare Worker version. No VPS, no port, no install.
 *
 * Same merge logic as sub_merge.py (keep the two in sync):
 * fetch every source subscription live, rename nodes with a server
 * prefix, dedupe identical links, serve ONE merged subscription.
 *
 * Deploy (dashboard only, no wrangler needed):
 *   1. Cloudflare dashboard -> Workers and Pages -> Create -> Worker
 *      -> name it e.g. sub-merge -> Deploy -> Edit code -> paste this file
 *      -> Deploy.
 *   2. Settings -> Variables and Secrets -> Add secret (v3.8: Secrets,
 *      NOT plain Variables — TOKEN is the merged link's password and
 *      SOURCES holds every server's subscription URL with UUIDs, so
 *      both are credentials and must be encrypted at rest, not shown
 *      in plain text to anyone with dashboard access):
 *        TOKEN   = a long random string (the merged link's password)
 *        SOURCES = JSON array, one entry per server, e.g.
 *      [{"name":"CC","url":"https://<try-domain>.trycloudflare.com/<UUID>/sub"},
 *       {"name":"DD","url":"https://sub.example.com/<UUID>/sub"},
 *       {"name":"Oracle","url":"https://<oracle-tunnel>/<UUID>/sub"}]
 *      A source needs NO name at all - see derivePrefix(): without one
 *      the prefix is auto-derived from the subscription URL (domain
 *      first label, try-tunnel subdomain, or IP last two octets), and
 *      duplicates get -2, -3. Check /<TOKEN>/status to see what was used.
 *      Changing SOURCES / TOKEN needs no code redeploy - save the
 *      variable and the Worker picks it up.
 *   3. Optional, recommended: Settings -> Domains -> Custom domain,
 *      e.g. sub.yourdomain.com. *.workers.dev is blocked in mainland
 *      China, so a client in China cannot sync from workers.dev;
 *      a custom domain on Cloudflare is reachable. The merged link is
 *      then https://sub.yourdomain.com/<TOKEN>/sub
 *
 * Endpoints (TOKEN is the variable above):
 *   GET /<TOKEN>/sub      merged base64 subscription (what clients use)
 *   GET /<TOKEN>/sub.txt  merged plain text, one link per line
 *   GET /<TOKEN>/status   JSON: per-source counts, prefix used, errors
 *   GET /                status page (no token needed, shows no URLs)
 *
 * Limits to know:
 *   - Free tier 100k requests/day. Each merged request fetches every
 *     source once (cached 60s via the Cache API), so 3 sources =
 *     1 client request + up to 3 subrequests, worst case ~25k syncs/day.
 *   - A source that is plain http://<IP>:8080 works, but prefer the
 *     https tunnel URL: http sources are fetched by Cloudflare, not
 *     by the client, so it still works - just less private.
 *   - The Worker sees your source URLs (incl. UUIDs) in its variables.
 *     That is the same trust as the VPS version seeing config.json.
 *     Do not share the Worker editor / variables with anyone else.
 *   - If a source is down, the merge still returns the other servers'
 *     nodes; /status names the failed one.
 */

const VERSION = "2.0";
const CACHE_TTL = 60; // seconds

function sanitizePrefix(raw) {
  let s = String(raw || "").trim().replace(/[\[\]]/g, "");
  s = s.replace(/[^0-9A-Za-z\u4e00-\u9fff._-]+/g, "-").replace(/-+/g, "-").replace(/^[-._]+|[-._]+$/g, "");
  return s.slice(0, 12);
}

// Same rules as sub_merge.py derive_prefix() - keep in sync.
// Returns [prefix, derivedFrom].
function derivePrefix(src, index) {
  for (const [key, kind] of [["prefix", "prefix"], ["name", "name"]]) {
    const p = sanitizePrefix(src[key] || "");
    if (p) return [p, kind];
  }
  let host = "";
  try { host = new URL(src.url || "").hostname.trim().toLowerCase(); } catch { host = ""; }
  if (!host) return [`server-${index + 1}`, "fallback"];
  if (/^\d+\.\d+\.\d+\.\d+$/.test(host)) {
    const parts = host.split(".");
    return [`${parts[2]}.${parts[3]}`, "url-ip"];
  }
  if (host.includes(":")) {
    const last = host.split(":").pop().slice(-12);
    return [last || `server-${index + 1}`, "url-ip"];
  }
  if (host.endsWith(".trycloudflare.com")) {
    const p = sanitizePrefix(host.split(".")[0]);
    return [p || `server-${index + 1}`, "url-tunnel"];
  }
  const p = sanitizePrefix(host.split(".")[0]);
  if (p) return [p, "url-host"];
  return [`server-${index + 1}`, "fallback"];
}

function resolvePrefixes(sources) {
  const used = new Set();
  return sources.map((src, i) => {
    let [prefix, kind] = derivePrefix(src, i);
    const base = prefix;
    let n = 2;
    while (used.has(prefix.toLowerCase())) { prefix = `${base}-${n}`; n++; }
    used.add(prefix.toLowerCase());
    return { src, prefix, derivedFrom: kind, name: src.name || prefix };
  });
}

function b64DecodeLoose(text) {
  let s = String(text).replace(/\s+/g, "");
  while (s.length % 4) s += "=";
  s = s.replace(/-/g, "+").replace(/_/g, "/");
  try {
    const bin = atob(s);
    return new TextDecoder().decode(
      Uint8Array.from(bin, (c) => c.charCodeAt(0)));
  } catch { return ""; }
}

function decodeSubBody(text) {
  text = String(text || "").trim();
  if (!text) return [];
  if (text.includes("://")) return text.split("\n").map((l) => l.trim()).filter(Boolean);
  const raw = b64DecodeLoose(text);
  if (!raw.includes("://")) return [];
  return raw.split("\n").map((l) => l.trim()).filter(Boolean);
}

function renameLink(link, prefix) {
  if (link.startsWith("vmess://")) {
    let rest = link.slice("vmess://".length);
    let frag = "";
    const hash = rest.indexOf("#");
    if (hash >= 0) { frag = rest.slice(hash + 1); rest = rest.slice(0, hash); }
    try {
      const obj = JSON.parse(b64DecodeLoose(rest));
      const ps = obj.ps || "";
      obj.ps = ps ? `[${prefix}] ${ps}` : `[${prefix}]`;
      let out = "vmess://" + btoa(unescape(encodeURIComponent(JSON.stringify(obj))));
      if (frag) out += "#" + encodeURIComponent(`[${prefix}] ${decodeURIComponent(frag)}`);
      return out;
    } catch { /* fall through to fragment rename */ }
  }
  const hash = link.indexOf("#");
  if (hash >= 0) {
    const name = decodeURIComponent(link.slice(hash + 1));
    const newName = name ? `[${prefix}] ${name}` : `[${prefix}]`;
    return link.slice(0, hash) + "#" + encodeURIComponent(newName);
  }
  return link + "#" + encodeURIComponent(`[${prefix}]`);
}

function parseSources(env) {
  let sources = [];
  try { sources = JSON.parse(env.SOURCES || "[]"); } catch { sources = []; }
  if (!Array.isArray(sources)) sources = [];
  return sources.filter((s) => s && typeof s.url === "string" && s.url.trim()
    && !s.url.includes("CHANGE-ME"));
}

async function fetchSource(entry, env) {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 8000);
  try {
    const r = await fetch(entry.src.url, {
      signal: ctrl.signal,
      headers: { "User-Agent": "sub-merge/2.0" },
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const links = decodeSubBody(await r.text());
    if (!links.length) throw new Error("empty subscription (no node links decoded)");
    return links;
  } finally { clearTimeout(timer); }
}

async function merged(env) {
  const sources = parseSources(env);
  const resolved = resolvePrefixes(sources);
  const stats = [];
  const all = [];
  const seen = new Set();
  const results = await Promise.allSettled(
    resolved.map((e) => fetchSource(e, env)));
  results.forEach((res, i) => {
    const e = resolved[i];
    if (res.status === "fulfilled") {
      let kept = 0;
      for (const ln of res.value) {
        if (seen.has(ln)) continue;
        seen.add(ln);
        all.push(renameLink(ln, e.prefix));
        kept++;
      }
      stats.push({ name: e.name, prefix: e.prefix, derived_from: e.derivedFrom,
        ok: true, count: res.value.length, kept, error: "" });
    } else {
      stats.push({ name: e.name, prefix: e.prefix, derived_from: e.derivedFrom,
        ok: false, count: 0, kept: 0,
        error: String(res.reason && res.reason.message || res.reason).slice(0, 200) });
    }
  });
  const plain = all.length ? all.join("\n") + "\n" : "";
  const b64 = btoa(unescape(encodeURIComponent(plain)));
  return { b64, plain, stats, total: all.length };
}

function esc(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const parts = url.pathname.split("/").filter(Boolean);
    const token = (env.TOKEN || "").trim();

    if (!token) {
      return new Response("sub-merge not configured: set the TOKEN secret in Worker Settings -> Variables and Secrets -> Secrets.\n",
        { status: 500, headers: { "Content-Type": "text/plain; charset=utf-8" } });
    }

    // Home page: status, no token needed, shows no source URLs.
    if (url.pathname === "/") {
      const { stats, total } = await merged(env);
      const rows = stats.map((s) =>
        `<li>[${esc(s.prefix)}] ${esc(s.name)}: ${s.ok ? `${s.count} nodes` : `FAILED: ${esc(s.error)}`}</li>`).join("");
      return new Response(
        `<!DOCTYPE html><html><head><meta charset="utf-8"><title>sub-merge v${VERSION}</title></head>` +
        `<body><h1>sub-merge v${VERSION}</h1><p>Total merged nodes: <b>${total}</b></p><ul>${rows}</ul>` +
        `<p>Merged subscription: <code>/&lt;token&gt;/sub</code> (base64) or <code>/&lt;token&gt;/sub.txt</code> (plain text).</p></body></html>`,
        { headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
    }

    if (parts.length !== 2 || parts[0] !== token
        || !["sub", "sub.txt", "status"].includes(parts[1])) {
      return new Response("not found\n", { status: 404 });
    }

    // Cache the merged result 60s so one client sync does not re-fetch
    // every source on every request.
    const cache = caches.default;
    const cacheKey = new Request(url.origin + "/" + token + "/__merged__");
    let data = null;
    try {
      const hit = await cache.match(cacheKey);
      if (hit) data = await hit.json();
    } catch { /* cache unavailable in tests - just re-merge */ }
    if (!data) {
      data = await merged(env);
      try {
        ctx.waitUntil(cache.put(cacheKey, new Response(JSON.stringify(data), {
          headers: { "Cache-Control": `max-age=${CACHE_TTL}` },
        })));
      } catch { /* ignore */ }
    }

    if (parts[1] === "status") {
      return new Response(JSON.stringify(
        { version: VERSION, total: data.total, sources: data.stats }, null, 2),
        { headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" } });
    }
    if (parts[1] === "sub.txt") {
      return new Response(data.plain,
        { headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" } });
    }
    return new Response(data.b64,
      { headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store" } });
  },
};
