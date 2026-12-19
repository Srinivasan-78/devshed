import test from "node:test";
import assert from "node:assert/strict";
import worker, { validateExternalUrl, renderBadgeSvg } from "./index.js";

test("GET /devshed/api/health returns ok, edge colo, and CORS headers", async () => {
  const req = new Request("https://srinidevops.com/devshed/api/health");
  const res = await worker.fetch(req);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("access-control-allow-origin"), "*");
  const body = await res.json();
  assert.deepEqual(body, { ok: true, edge: "local" });
});

test("OPTIONS preflight returns 204 with CORS headers", async () => {
  const req = new Request("https://srinidevops.com/devshed/api/health", { method: "OPTIONS" });
  const res = await worker.fetch(req);
  assert.equal(res.status, 204);
  assert.equal(res.headers.get("access-control-allow-origin"), "*");
  assert.match(res.headers.get("access-control-allow-methods") || "", /GET/);
});

test("SSRF policy blocks private, loopback, metadata, non-https, and local hosts", () => {
  const blocked = [
    "http://example.com/file.md",
    "https://localhost/admin",
    "https://127.0.0.1/health",
    "https://[::1]/health",
    "https://169.254.169.254/latest/meta-data/",
    "https://10.0.0.1/secret",
    "https://172.16.0.1/secret",
    "https://172.31.255.254/secret",
    "https://192.168.1.10/secret",
    "https://metadata.google.internal/computeMetadata/v1/",
    "https://printer.local/status",
    "https://user:pass@example.com/doc",
    "https://2130706433/",
    "https://[::ffff:127.0.0.1]/",
    "https://[::ffff:169.254.169.254]/latest/meta-data/",
    "https://[64:ff9b::127.0.0.1]/",
    "https://224.0.0.1/",
    "https://255.255.255.255/",
    "https://[fc00::1]/",
    "https://[fd12:3456:789a::1]/",
    "https://[::127.0.0.1]/",
    "https://[::169.254.169.254]/",
    "https://[fe81::1]/",
    "https://[febf::1]/",
    "https://[ff02::1]/",
    "https://[64:ff9b:1::127.0.0.1]/",
    "https://[::ffff:0:7f00:1]/",
    "https://[2002:7f00:1::]/",
    "https://[fec0::1]/",
    "https://[2001:10::1]/",
    "https://[2001::1]/",
    "https://[2001:db8::1]/",
    "https://[::]/",
    "https://127.0.0.1.nip.io/",
    "https://10-0-0-1.sslip.io/",
    "https://app.localtest.me/",
    "https://lvh.me/",
    "https://app.traefik.me/",
    "https://foo.localhost/",
    "https://example.com:8443/",
    "https://example.com:22/",
  ];

  for (const url of blocked) {
    const res = validateExternalUrl(url);
    assert.equal(res.ok, false, `Expected ${url} to be blocked`);
  }

  for (const url of [
    "https://example.com/docs/readme.md",
    "https://fdic.gov/resources/",
    "https://fc2.com/",
    "https://example.com:443/",
    "https://[2606:4700:4700::1111]/",
    "https://nip.io.example.com/",
  ]) {
    const allowed = validateExternalUrl(url);
    assert.equal(allowed.ok, true, `Expected ${url} to be allowed`);
  }
});

test("GET /devshed/api/fetch-url and /health-probe reject SSRF targets with 400", async () => {
  for (const endpoint of ["fetch-url", "health-probe"]) {
    const req = new Request(
      `https://srinidevops.com/devshed/api/${endpoint}?url=${encodeURIComponent("http://127.0.0.1:8080/health")}`
    );
    const res = await worker.fetch(req);
    assert.equal(res.status, 400);
    const body = await res.json();
    assert.equal(body.ok, false);
  }
});

test("GET /devshed/api/fetch-url enforces 512KB limit", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response("a".repeat(513 * 1024), {
      status: 200,
      headers: { "content-type": "text/plain" },
    });

  try {
    const req = new Request(
      `https://srinidevops.com/devshed/api/fetch-url?url=${encodeURIComponent("https://example.com/large.txt")}`
    );
    const res = await worker.fetch(req);
    assert.equal(res.status, 413);
    const body = await res.json();
    assert.equal(body.ok, false);

    const probeReq = new Request(
      `https://srinidevops.com/devshed/api/health-probe?url=${encodeURIComponent("https://example.com/large.json")}`
    );
    const probeRes = await worker.fetch(probeReq);
    assert.equal(probeRes.status, 413);
    const probeBody = await probeRes.json();
    assert.equal(probeBody.ok, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("GET /devshed/api/badge escapes XSS payloads and sanitizes colors", async () => {
  const svg = renderBadgeSvg('<script>alert(1)</script>', '"xss"&<>', 'red" onclick="alert(1)');
  assert.equal(svg.toLowerCase().includes("<script"), false);
  assert.equal(svg.toLowerCase().includes("onclick="), false);
  assert.match(svg, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  assert.match(svg, /&quot;xss&quot;&amp;&lt;&gt;/);

  const req = new Request(
    "https://srinidevops.com/devshed/api/badge?label=CI%20Cost&value=%241%2C200%2Fyr&color=brightgreen"
  );
  const res = await worker.fetch(req);
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("content-type"), "image/svg+xml; charset=utf-8");
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
  assert.equal(res.headers.get("content-security-policy"), "default-src 'none'");
  const text = await res.text();
  assert.match(text, /^<svg /);
  assert.match(text, /CI Cost/);
});

test("GET /devshed/api/gh-workflows validates repo format and fetches YAML", async () => {
  const badReq = new Request("https://srinidevops.com/devshed/api/gh-workflows?repo=invalid");
  const badRes = await worker.fetch(badReq);
  assert.equal(badRes.status, 400);

  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/contents/.github/workflows")) {
      return new Response(
        JSON.stringify([
          {
            name: "ci.yml",
            path: ".github/workflows/ci.yml",
            sha: "abc123",
            type: "file",
            download_url: "https://raw.githubusercontent.com/owner/repo/main/.github/workflows/ci.yml",
          },
        ]),
        { status: 200, headers: { "content-type": "application/json" } }
      );
    }
    return new Response("name: CI\non: [push]\n", { status: 200 });
  };

  try {
    const req = new Request("https://srinidevops.com/devshed/api/gh-workflows?repo=owner/repo");
    const res = await worker.fetch(req);
    assert.equal(res.status, 200);
    const body = await res.json();
    assert.equal(body.ok, true);
    assert.equal(body.count, 1);
    assert.equal(body.workflows[0].name, "ci.yml");
    assert.match(body.workflows[0].content, /name: CI/);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("GET /devshed/api/fetch-url neutralizes active Content-Types and sets sandbox CSP", async () => {
  const originalFetch = globalThis.fetch;
  try {
    for (const activeType of ["text/html; charset=utf-8", "image/svg+xml", "application/xhtml+xml"]) {
      globalThis.fetch = async () =>
        new Response("<svg onload=alert(1)>", {
          status: 200,
          headers: { "content-type": activeType },
        });
      const req = new Request(
        `https://srinidevops.com/devshed/api/fetch-url?url=${encodeURIComponent("https://example.com/page")}`
      );
      const res = await worker.fetch(req);
      assert.equal(res.status, 200);
      assert.equal(res.headers.get("content-type"), "text/plain; charset=utf-8");
      assert.equal(res.headers.get("x-content-type-options"), "nosniff");
      assert.equal(res.headers.get("content-security-policy"), "default-src 'none'; sandbox");
    }

    globalThis.fetch = async () =>
      new Response('{"ok":true}', {
        status: 200,
        headers: { "content-type": "application/json; charset=utf-8" },
      });
    const jsonReq = new Request(
      `https://srinidevops.com/devshed/api/fetch-url?url=${encodeURIComponent("https://example.com/data.json")}`
    );
    const jsonRes = await worker.fetch(jsonReq);
    assert.equal(jsonRes.status, 200);
    assert.equal(jsonRes.headers.get("content-type"), "application/json; charset=utf-8");
    assert.equal(jsonRes.headers.get("x-content-type-options"), "nosniff");
    assert.equal(jsonRes.headers.get("content-security-policy"), "default-src 'none'; sandbox");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("GET /devshed/api/fetch-url passes through null-body statuses without throwing", async () => {
  const originalFetch = globalThis.fetch;
  try {
    for (const status of [204, 205]) {
      globalThis.fetch = async () => new Response(null, { status });
      const req = new Request(
        `https://srinidevops.com/devshed/api/fetch-url?url=${encodeURIComponent("https://example.com/empty")}`
      );
      const res = await worker.fetch(req);
      assert.equal(res.status, status);
      assert.equal(res.headers.get("content-security-policy"), "default-src 'none'; sandbox");
      assert.equal(await res.text(), "");
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("stalled upstream body returns a clean 502 instead of throwing", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () =>
    new Response(
      new ReadableStream({
        pull() {
          throw new DOMException("The operation timed out.", "TimeoutError");
        },
      }),
      { status: 200, headers: { "content-type": "text/plain" } }
    );
  try {
    for (const endpoint of ["fetch-url", "health-probe"]) {
      const req = new Request(
        `https://srinidevops.com/devshed/api/${endpoint}?url=${encodeURIComponent("https://example.com/slow")}`
      );
      const res = await worker.fetch(req);
      assert.equal(res.status, 502);
      const body = await res.json();
      assert.equal(body.ok, false);
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("gh-workflows returns 502 when GitHub sends a non-JSON 200", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("<html>rate limited</html>", { status: 200 });
  try {
    const res = await worker.fetch(new Request("https://srinidevops.com/devshed/api/gh-workflows?repo=owner/repo"));
    assert.equal(res.status, 502);
    assert.equal((await res.json()).ok, false);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("unexpected exceptions become a generic JSON 502 with CORS, not a 1101", async () => {
  const originalCaches = globalThis.caches;
  globalThis.caches = { default: { match: async () => { throw new Error("secret internals"); } } };
  try {
    const res = await worker.fetch(new Request("https://srinidevops.com/devshed/api/gh-workflows?repo=owner/repo"));
    assert.equal(res.status, 502);
    assert.equal(res.headers.get("access-control-allow-origin"), "*");
    assert.deepEqual(await res.json(), { ok: false, error: "Upstream error" });
  } finally {
    globalThis.caches = originalCaches;
  }
});

test("fetch-url and health-probe are same-origin only; health and badge stay public", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response('{"ok":true}', { status: 200 });
  try {
    for (const endpoint of ["fetch-url", "health-probe"]) {
      const target = `https://srinidevops.com/devshed/api/${endpoint}?url=${encodeURIComponent("https://example.com/")}`;
      const res = await worker.fetch(new Request(target));
      assert.equal(res.status, 200);
      assert.equal(res.headers.get("access-control-allow-origin"), null);
      const pre = await worker.fetch(new Request(target, { method: "OPTIONS" }));
      assert.equal(pre.headers.get("access-control-allow-origin"), null);
      assert.equal(pre.headers.get("access-control-allow-methods"), null);
    }
    for (const endpoint of ["health", "badge"]) {
      const res = await worker.fetch(new Request(`https://srinidevops.com/devshed/api/${endpoint}`));
      assert.equal(res.headers.get("access-control-allow-origin"), "*");
    }
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("JSON responses carry nosniff and HSTS", async () => {
  const res = await worker.fetch(new Request("https://srinidevops.com/devshed/api/nope"));
  assert.equal(res.status, 404);
  assert.equal(res.headers.get("x-content-type-options"), "nosniff");
  assert.match(res.headers.get("strict-transport-security") || "", /max-age=\d+/);
});

test("gh-workflows fetches at most 20 YAML files, sorted by name", async () => {
  const originalFetch = globalThis.fetch;
  const rawFetched = [];
  globalThis.fetch = async (url) => {
    if (String(url).includes("/contents/.github/workflows")) {
      const entries = Array.from({ length: 30 }, (_, i) => {
        const name = `wf${String(29 - i).padStart(2, "0")}.yml`;
        return { name, path: `.github/workflows/${name}`, sha: "x", type: "file", download_url: `https://raw.example/${name}` };
      });
      return new Response(JSON.stringify(entries), { status: 200 });
    }
    rawFetched.push(String(url));
    return new Response("on: push\n", { status: 200 });
  };
  try {
    const res = await worker.fetch(new Request("https://srinidevops.com/devshed/api/gh-workflows?repo=owner/many"));
    const body = await res.json();
    assert.equal(rawFetched.length, 20);
    assert.equal(body.count, 20);
    assert.equal(body.truncated, true);
    assert.equal(body.workflows[0].name, "wf00.yml");
    assert.equal(body.workflows[19].name, "wf19.yml");
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("gh-workflows enforces a total byte budget across files", async () => {
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url) => {
    if (String(url).includes("/contents/.github/workflows")) {
      const entries = ["a.yml", "b.yml", "c.yml"].map((name) => ({
        name, path: name, sha: "x", type: "file", download_url: `https://raw.example/${name}`,
      }));
      return new Response(JSON.stringify(entries), { status: 200 });
    }
    return new Response("a".repeat(500 * 1024), { status: 200 });
  };
  try {
    const res = await worker.fetch(new Request("https://srinidevops.com/devshed/api/gh-workflows?repo=owner/big"));
    const body = await res.json();
    const kept = body.workflows.filter((w) => w.content).length;
    assert.equal(kept, 2);
    assert.equal(body.workflows.filter((w) => /total limit/.test(w.error || "")).length, 1);
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("badge renders the CI-cost ROI value param escaped", async () => {
  const value = "$120/yr · 0.42 kg CO2";
  const res = await worker.fetch(
    new Request(`https://srinidevops.com/devshed/api/badge?${new URLSearchParams({ label: "CI ROI", value, color: "green" })}`)
  );
  const svg = await res.text();
  assert.match(svg, /\$120\/yr · 0\.42 kg CO2/);
  assert.equal(renderBadgeSvg("x", "<a>", "green").includes("<a>"), false);
});
