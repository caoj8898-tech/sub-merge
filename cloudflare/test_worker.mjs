// Tests for sub-merge v2.0 Cloudflare Worker. Run: node --test test_worker.mjs
// Node 24 provides fetch Request/Response globals. Source subscriptions
// are mocked by overriding global fetch; caches.default is mocked too.
import test from "node:test";
import assert from "node:assert/strict";
import worker from "./worker.js";

const VMESS = "vmess://" + Buffer.from(JSON.stringify({
  v: "2", ps: "<J> VMess-WS-TLS", add: "cf.example.com", port: "443",
  id: "11111111-2222-3333-4444-555555555555", aid: "0", scy: "auto",
  net: "ws", type: "none", host: "tunnel.example.com",
  path: "/vmess-ws-tls", tls: "tls",
})).toString("base64");

const MOCK = {
  "https://cc.example.com/uuid-cc/sub": [
    "vless://aaaaaaaa-1111-2222-3333-444444444444@cf.example.com:443?encryption=none&security=tls&sni=tunnel.example.com&type=ws&host=tunnel.example.com&path=/vless-ws-tls#%3CJ%3E%20VLESS-WS-TLS",
    VMESS,
    "hysteria2://secret@1.2.3.4:8884?insecure=1&sni=example.com#%3CJ%3E%20Hysteria2",
  ],
  "https://dd.corg.cc.cd/uuid-dd/sub": [
    // exact duplicate of the CC vless link - must be deduped
    "vless://aaaaaaaa-1111-2222-3333-444444444444@cf.example.com:443?encryption=none&security=tls&sni=tunnel.example.com&type=ws&host=tunnel.example.com&path=/vless-ws-tls#%3CJ%3E%20VLESS-WS-TLS",
    "trojan://trojanpw@5.6.7.8:8890?security=tls&sni=example.com&allowInsecure=1#%3CJ%3E%20Trojan-TLS",
  ],
  // unnamed server: prefix must be auto-derived from the URL (123.59)
  "http://107.174.123.59:8080/uuid-x/sub": [
    "vless://bbbbbbbb-1111-2222-3333-444444444444@9.9.9.9:8881?encryption=none&security=reality&sni=example.com&fp=chrome&pbk=pubkey&sid=&type=tcp#%3CJ%3E%20VLESS-Reality-Vision",
  ],
  // unnamed try-tunnel server: prefix from subdomain
  "https://age-unsigned-sail-tract.trycloudflare.com/uuid-y/sub": [
    "ss://c2hhZG93c29ja3M6cGFzcw@5.6.7.8:9001#%3CJ%3E%20Shadowsocks",
  ],
};

const realFetch = globalThis.fetch;
function installMockFetch() {
  globalThis.fetch = async (url) => {
    const links = MOCK[String(url)];
    if (!links) return new Response("not found", { status: 404 });
    const b64 = Buffer.from(links.join("\n") + "\n").toString("base64");
    return new Response(b64, { status: 200 });
  };
  globalThis.caches = { default: { async match() { return null; }, async put() {} } };
}
function restoreFetch() { globalThis.fetch = realFetch; delete globalThis.caches; }

const ENV = {
  TOKEN: "test-token-12345678",
  SOURCES: JSON.stringify([
    { name: "CC", url: "https://cc.example.com/uuid-cc/sub" },
    { name: "DD", url: "https://dd.corg.cc.cd/uuid-dd/sub" },
    { url: "http://107.174.123.59:8080/uuid-x/sub" },
    { url: "https://age-unsigned-sail-tract.trycloudflare.com/uuid-y/sub" },
    { name: "Dead", url: "https://dead.example.com/uuid/sub" },
  ]),
};
const CTX = { waitUntil() {} };

test("merged /sub: 6 nodes, deduped, all prefixed incl. auto-derived", async () => {
  installMockFetch();
  try {
    const r = await worker.fetch(
      new Request("https://sub.example.com/test-token-12345678/sub"), ENV, CTX);
    assert.equal(r.status, 200);
    const lines = Buffer.from(await r.text(), "base64").toString().split("\n").filter(Boolean);
    assert.equal(lines.length, 6, lines.join("\n"));
    const names = lines.map((l) => decodeURIComponent(l.split("#")[1] || ""));
    assert.ok(names.some((n) => n.startsWith("[CC] ")), names.join(" | "));
    assert.ok(names.some((n) => n.startsWith("[DD] ")));
    assert.ok(names.some((n) => n.startsWith("[123.59] ")), "IP-derived prefix: " + names.join(" | "));
    assert.ok(names.some((n) => n.startsWith("[age-unsigned] ")), "tunnel-derived prefix: " + names.join(" | "));
    const vmess = lines.find((l) => l.startsWith("vmess://"));
    const ps = JSON.parse(Buffer.from(vmess.slice(8).split("#")[0], "base64").toString()).ps;
    assert.equal(ps, "[CC] <J> VMess-WS-TLS");
  } finally { restoreFetch(); }
});

test("/status reports auto prefixes + dead source, merge still 200", async () => {
  installMockFetch();
  try {
    const r = await worker.fetch(
      new Request("https://sub.example.com/test-token-12345678/status"), ENV, CTX);
    assert.equal(r.status, 200);
    const j = await r.json();
    assert.equal(j.total, 6);
    assert.equal(j.version, "2.0");
    const byName = Object.fromEntries(j.sources.map((s) => [s.name, s]));
    assert.equal(byName["123.59"].derived_from, "url-ip");
    assert.equal(byName["age-unsigned"].derived_from, "url-tunnel");
    assert.equal(byName.Dead.ok, false);
    assert.ok(byName.CC.ok && byName.DD.ok);
  } finally { restoreFetch(); }
});

test("wrong token is 404, missing TOKEN is 500", async () => {
  installMockFetch();
  try {
    const r = await worker.fetch(
      new Request("https://sub.example.com/wrong-token/sub"), ENV, CTX);
    assert.equal(r.status, 404);
    const r2 = await worker.fetch(
      new Request("https://sub.example.com/anything/sub"), {}, CTX);
    assert.equal(r2.status, 500);
    assert.match(await r2.text(), /TOKEN/);
  } finally { restoreFetch(); }
});

test("home page shows totals without leaking source URLs", async () => {
  installMockFetch();
  try {
    const r = await worker.fetch(new Request("https://sub.example.com/"), ENV, CTX);
    assert.equal(r.status, 200);
    const html = await r.text();
    assert.match(html, /Total merged nodes: <b>6<\/b>/);
    assert.doesNotMatch(html, /uuid-cc|uuid-dd|uuid-x/);
  } finally { restoreFetch(); }
});

test("duplicate auto prefixes get -2", async () => {
  installMockFetch();
  try {
    const env2 = { TOKEN: "t", SOURCES: JSON.stringify([
      { url: "https://dd.corg.cc.cd/u1/sub" },
      { url: "https://dd.example.com/u2/sub" },
    ]) };
    // both URLs are unmocked -> both fail, but /status still shows prefixes
    globalThis.fetch = async () => new Response("x", { status: 404 });
    const r = await worker.fetch(new Request("https://sub.example.com/t/status"), env2, CTX);
    const j = await r.json();
    assert.deepEqual(j.sources.map((s) => s.prefix), ["dd", "dd-2"]);
  } finally { restoreFetch(); }
});
