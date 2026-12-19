/**
 * DevShed Edge Companion Worker
 * Zero-dependency ES Module Cloudflare Worker for /devshed/api/*.
 */

const MAX_FETCH_BYTES = 512 * 1024; // 512 KB
const GH_CACHE_TTL_SECONDS = 300; // 5 minutes
const PROBE_TIMEOUT_MS = 8000;
const MAX_WORKFLOW_FILES = 20;
const MAX_WORKFLOW_TOTAL_BYTES = 1024 * 1024; // 1 MB across all workflow files

export const CORS_HEADERS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Accept",
  "Access-Control-Max-Age": "86400",
};

// Workers are only reachable over https, so HSTS is always valid here.
const SECURITY_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
};

// Same-origin only (doc2md, self-healing dashboard): an open proxy must not be readable cross-origin.
const NO_CORS_PATHS = new Set(["/devshed/api/fetch-url", "/devshed/api/health-probe"]);

const BADGE_COLORS = {
  brightgreen: "#4c1",
  green: "#97ca00",
  yellowgreen: "#a4a61d",
  yellow: "#dfb317",
  orange: "#fe7d37",
  red: "#e05d44",
  blue: "#007ec6",
  teal: "#0d9488",
  lightgrey: "#9f9f9f",
  gray: "#555",
};

function jsonResponse(data, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "Content-Type": "application/json; charset=utf-8",
      ...SECURITY_HEADERS,
      ...CORS_HEADERS,
      ...extraHeaders,
    },
  });
}

export function escapeXml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function sanitizeBadgeColor(rawColor) {
  const c = (rawColor || "blue").trim().toLowerCase();
  if (BADGE_COLORS[c]) return BADGE_COLORS[c];
  if (/^#?[0-9a-f]{3}([0-9a-f]{3})?$/i.test(c)) {
    return c.startsWith("#") ? c : `#${c}`;
  }
  return BADGE_COLORS.blue;
}

export function renderBadgeSvg(label, value, color) {
  const safeLabel = escapeXml(label || "devshed");
  const safeValue = escapeXml(value || "ok");
  const safeColor = sanitizeBadgeColor(color);

  const labelWidth = Math.max(40, String(label || "devshed").length * 7 + 16);
  const valueWidth = Math.max(40, String(value || "ok").length * 7 + 16);
  const totalWidth = labelWidth + valueWidth;
  const labelX = Math.round(labelWidth / 2);
  const valueX = Math.round(labelWidth + valueWidth / 2);

  return `<svg xmlns="http://www.w3.org/2000/svg" width="${totalWidth}" height="20" role="img" aria-label="${safeLabel}: ${safeValue}">
  <title>${safeLabel}: ${safeValue}</title>
  <linearGradient id="s" x2="0" y2="100%">
    <stop offset="0" stop-color="#bbb" stop-opacity=".1"/>
    <stop offset="1" stop-opacity=".1"/>
  </linearGradient>
  <clipPath id="r">
    <rect width="${totalWidth}" height="20" rx="3" fill="#fff"/>
  </clipPath>
  <g clip-path="url(#r)">
    <rect width="${labelWidth}" height="20" fill="#555"/>
    <rect x="${labelWidth}" width="${valueWidth}" height="20" fill="${safeColor}"/>
    <rect width="${totalWidth}" height="20" fill="url(#s)"/>
  </g>
  <g fill="#fff" text-anchor="middle" font-family="Verdana,Geneva,DejaVu Sans,sans-serif" text-rendering="geometricPrecision" font-size="11">
    <text x="${labelX}" y="14">${safeLabel}</text>
    <text x="${valueX}" y="14">${safeValue}</text>
  </g>
</svg>`;
}

function isBlockedIpv4(host) {
  const match = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(host);
  if (!match) return false;
  const octets = match.slice(1).map(Number);
  if (octets.some((n) => n < 0 || n > 255)) return true;
  const [a, b, c] = octets;
  if (a === 0 || a === 10 || a === 127 || a >= 224) return true;
  if (a === 169 && b === 254) return true;
  if (a === 172 && b >= 16 && b <= 31) return true;
  if (a === 192 && b === 168) return true;
  if (a === 192 && b === 0 && (c === 0 || c === 2)) return true;
  if (a === 198 && (b === 18 || b === 19)) return true;
  if (a === 100 && b >= 64 && b <= 127) return true;
  return false;
}

// Expand a URL()-normalized IPv6 literal (always hex, no dotted tail) to 8 hextets.
function ipv6Hextets(host) {
  const [head, tail] = host.split("::");
  const h = head ? head.split(":") : [];
  const t = tail ? tail.split(":") : [];
  const fill = tail === undefined ? [] : Array(8 - h.length - t.length).fill("0");
  return [...h, ...fill, ...t].map((x) => parseInt(x, 16));
}

function isBlockedIpv6(host) {
  const [a, b] = ipv6Hextets(host);
  // Allow only global unicast 2000::/3; this drops loopback, mapped/translated/
  // compatible IPv4, NAT64, link/site/unique-local and multicast in one rule.
  if (a < 0x2000 || a > 0x3fff) return true;
  if (a === 0x2001 && b <= 0x01ff) return true; // 2001::/23: Teredo, ORCHID, benchmarking
  if (a === 0x2001 && b === 0x0db8) return true; // documentation
  if (a === 0x2002) return true; // 6to4 embeds an arbitrary IPv4
  if (a === 0x3fff && b <= 0x0fff) return true; // 3fff::/20 documentation
  return false;
}

// Wildcard DNS services that resolve any name to an embedded (often private) IP.
const REBINDING_SUFFIXES = ["nip.io", "sslip.io", "xip.io", "localtest.me", "lvh.me", "localh.st", "traefik.me"];

function isBlockedHostname(rawHost) {
  const host = rawHost.toLowerCase().replace(/\.+$/, "").replace(/^\[|\]$/g, "");
  if (!host) return true;
  // Text-only policy: DNS rebinding can't be fully stopped without resolution (Workers
  // can't resolve), but Cloudflare's edge can't reach private networks anyway.
  if (
    host === "localhost" ||
    host.endsWith(".localhost") ||
    host.endsWith(".local") ||
    host.endsWith(".internal") ||
    REBINDING_SUFFIXES.some((s) => host === s || host.endsWith(`.${s}`))
  ) {
    return true;
  }
  if (host.includes(":")) {
    return isBlockedIpv6(host);
  }
  // Block integer / hex IPv4 literals (e.g. 2130706433 or 0x7f000001)
  if (/^(0x[0-9a-f]+|\d+)$/i.test(host)) {
    return true;
  }
  if (isBlockedIpv4(host)) {
    return true;
  }
  return false;
}

export function validateExternalUrl(rawUrl) {
  if (!rawUrl || typeof rawUrl !== "string") {
    return { ok: false, error: "Missing url parameter" };
  }
  let parsed;
  try {
    parsed = new URL(rawUrl.trim());
  } catch {
    return { ok: false, error: "Invalid URL" };
  }
  if (parsed.protocol !== "https:") {
    return { ok: false, error: "Only https: URLs are allowed" };
  }
  if (parsed.username || parsed.password) {
    return { ok: false, error: "URLs with embedded credentials are blocked" };
  }
  if (parsed.port) { // URL() already strips the default :443
    return { ok: false, error: "Only the default https port is allowed" };
  }
  if (isBlockedHostname(parsed.hostname)) {
    return { ok: false, error: "Target host is blocked by SSRF policy" };
  }
  return { ok: true, url: parsed.toString() };
}

async function readBodyWithLimit(response, maxBytes) {
  try {
    return await readBody(response, maxBytes);
  } catch {
    // Timeout abort or upstream reset mid-body.
    return { ok: false, status: 502, error: "Upstream body read failed" };
  }
}

async function readBody(response, maxBytes) {
  const contentLength = Number(response.headers.get("content-length") || "0");
  if (contentLength > maxBytes) {
    return { ok: false, status: 413, error: `Response exceeds ${maxBytes} byte limit` };
  }
  if (!response.body) {
    const text = await response.text();
    const size = new TextEncoder().encode(text).byteLength;
    if (size > maxBytes) {
      return { ok: false, status: 413, error: `Response exceeds ${maxBytes} byte limit` };
    }
    return { ok: true, text };
  }
  const reader = response.body.getReader();
  const chunks = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel();
      return { ok: false, status: 413, error: `Response exceeds ${maxBytes} byte limit` };
    }
    chunks.push(value);
  }
  const merged = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return { ok: true, text: new TextDecoder().decode(merged) };
}

function fetchWithTimeout(url, init = {}, timeoutMs = PROBE_TIMEOUT_MS) {
  const opts = { ...init };
  if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
    opts.signal = AbortSignal.timeout(timeoutMs);
  }
  return fetch(url, opts);
}

const SAFE_PROXY_MEDIA_TYPES = new Set([
  "application/json",
  "text/plain",
  "text/markdown",
  "text/csv",
  "text/tab-separated-values",
]);

function sanitizeProxyContentType(rawContentType) {
  const mediaType = String(rawContentType || "")
    .split(";")[0]
    .trim()
    .toLowerCase();
  if (SAFE_PROXY_MEDIA_TYPES.has(mediaType)) {
    return `${mediaType}; charset=utf-8`;
  }
  return "text/plain; charset=utf-8";
}

async function handleFetchUrl(urlParam) {
  const check = validateExternalUrl(urlParam);
  if (!check.ok) {
    return jsonResponse({ ok: false, error: check.error }, 400);
  }

  let upstream;
  try {
    upstream = await fetchWithTimeout(check.url, {
      method: "GET",
      redirect: "manual",
      headers: {
        "User-Agent": "devshed-edge-api/1.0",
        Accept: "text/html,text/markdown,text/plain,application/json;q=0.9,*/*;q=0.8",
      },
    });
  } catch (err) {
    return jsonResponse({ ok: false, error: `Upstream fetch failed: ${err.message}` }, 502);
  }

  if (upstream.status >= 300 && upstream.status < 400) {
    return jsonResponse({ ok: false, error: "Redirects are not followed by edge proxy" }, 400);
  }

  const bodyResult = await readBodyWithLimit(upstream, MAX_FETCH_BYTES);
  if (!bodyResult.ok) {
    return jsonResponse({ ok: false, error: bodyResult.error }, bodyResult.status);
  }

  const contentType = sanitizeProxyContentType(upstream.headers.get("content-type"));
  // Response() throws if a null-body status is given a body.
  const nullBody = [204, 205].includes(upstream.status);
  return new Response(nullBody ? null : bodyResult.text, {
    status: upstream.status,
    headers: {
      "Content-Type": contentType,
      ...SECURITY_HEADERS,
      "Content-Security-Policy": "default-src 'none'; sandbox",
      "X-Edge-Proxy": "devshed-edge-api",
    },
  });
}

async function handleGhWorkflows(request, repoParam, env, ctx) {
  const repo = (repoParam || "").trim();
  if (!/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo)) {
    return jsonResponse({ ok: false, error: "Invalid repo parameter; expected owner/repo" }, 400);
  }

  const reqUrl = new URL(request.url);
  const cache = typeof caches !== "undefined" ? caches.default : null;
  const cacheKey = new Request(
    `${reqUrl.origin}/devshed/api/gh-workflows?repo=${encodeURIComponent(repo)}`,
    { method: "GET" }
  );
  if (cache) {
    const cached = await cache.match(cacheKey);
    if (cached) {
      return cached;
    }
  }

  const headers = {
    "User-Agent": "devshed-edge-api/1.0",
    Accept: "application/vnd.github+json",
  };
  if (env?.GITHUB_TOKEN) {
    headers.Authorization = `Bearer ${env.GITHUB_TOKEN}`;
  }

  const listUrl = `https://api.github.com/repos/${repo}/contents/.github/workflows`;
  let listRes;
  try {
    listRes = await fetchWithTimeout(listUrl, { headers });
  } catch (err) {
    return jsonResponse({ ok: false, error: `GitHub API error: ${err.message}` }, 502);
  }

  if (!listRes.ok) {
    return jsonResponse(
      { ok: false, error: `GitHub API returned ${listRes.status}`, repo },
      listRes.status === 404 ? 404 : 502
    );
  }

  let entries;
  try {
    entries = await listRes.json();
  } catch {
    return jsonResponse({ ok: false, error: "GitHub API returned invalid JSON", repo }, 502);
  }
  const yamlEntries = Array.isArray(entries)
    ? entries
        .filter((e) => e.type === "file" && /\.(ya?ml)$/i.test(e.name))
        .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
    : [];

  let totalBytes = 0;
  const workflows = await Promise.all(
    yamlEntries.slice(0, MAX_WORKFLOW_FILES).map(async (entry) => {
      let content = "";
      let error;
      if (entry.download_url) {
        try {
          const rawRes = await fetchWithTimeout(entry.download_url, {
            headers: { "User-Agent": "devshed-edge-api/1.0" },
          });
          if (rawRes.ok) {
            const bodyResult = await readBodyWithLimit(rawRes, MAX_FETCH_BYTES);
            if (bodyResult.ok) {
              totalBytes += new TextEncoder().encode(bodyResult.text).byteLength;
              if (totalBytes > MAX_WORKFLOW_TOTAL_BYTES) {
                error = `Workflows exceed ${MAX_WORKFLOW_TOTAL_BYTES} byte total limit`;
              } else {
                content = bodyResult.text;
              }
            } else {
              error = bodyResult.error;
            }
          } else {
            error = `HTTP ${rawRes.status}`;
          }
        } catch (err) {
          error = err.message;
        }
      }
      return error
        ? { name: entry.name, path: entry.path, sha: entry.sha, content, error }
        : { name: entry.name, path: entry.path, sha: entry.sha, content };
    })
  );

  const response = jsonResponse(
    {
      ok: true,
      repo,
      count: workflows.length,
      truncated: yamlEntries.length > MAX_WORKFLOW_FILES,
      workflows,
      cached_at: new Date().toISOString(),
    },
    200,
    { "Cache-Control": `public, max-age=${GH_CACHE_TTL_SECONDS}` }
  );

  if (cache) {
    const putPromise = cache.put(cacheKey, response.clone());
    if (ctx && typeof ctx.waitUntil === "function") {
      ctx.waitUntil(putPromise);
    } else {
      await putPromise;
    }
  }

  return response;
}

async function handleHealthProbe(request, urlParam) {
  const check = validateExternalUrl(urlParam);
  if (!check.ok) {
    return jsonResponse({ ok: false, error: check.error }, 400);
  }

  const start = Date.now();
  let upstream;
  try {
    upstream = await fetchWithTimeout(check.url, {
      method: "GET",
      redirect: "manual",
      headers: {
        "User-Agent": "devshed-edge-api/1.0",
        Accept: "application/json",
      },
    });
  } catch (err) {
    return jsonResponse(
      {
        ok: false,
        url: check.url,
        elapsed_ms: Date.now() - start,
        edge: request.cf?.colo || "local",
        error: err.message,
      },
      502
    );
  }

  const elapsedMs = Date.now() - start;
  const bodyResult = await readBodyWithLimit(upstream, MAX_FETCH_BYTES);
  if (!bodyResult.ok) {
    return jsonResponse(
      {
        ok: false,
        url: check.url,
        status: upstream.status,
        elapsed_ms: elapsedMs,
        edge: request.cf?.colo || "local",
        error: bodyResult.error,
      },
      bodyResult.status
    );
  }
  const rawText = bodyResult.text;
  let payload;
  try {
    payload = JSON.parse(rawText);
  } catch {
    payload = { raw: rawText.slice(0, 2048) };
  }

  return jsonResponse({
    ok: upstream.ok,
    url: check.url,
    status: upstream.status,
    elapsed_ms: elapsedMs,
    edge: request.cf?.colo || "local",
    payload,
  });
}

export async function handleRequest(request, env = {}, ctx = {}) {
  const url = new URL(request.url);
  const path = url.pathname.replace(/\/+$/, "");
  let res;
  try {
    res = await route(request, env, ctx, url, path);
  } catch {
    // Never surface a 1101 (no CORS, no JSON) or leak exception text.
    res = jsonResponse({ ok: false, error: "Upstream error" }, 502);
  }
  if (NO_CORS_PATHS.has(path)) {
    for (const name of Object.keys(CORS_HEADERS)) res.headers.delete(name);
  }
  return res;
}

async function route(request, env, ctx, url, path) {
  if (request.method === "OPTIONS") {
    return new Response(null, { status: 204, headers: CORS_HEADERS });
  }
  if (request.method !== "GET") {
    return jsonResponse({ ok: false, error: "Method not allowed" }, 405);
  }

  if (path === "/devshed/api/health") {
    return jsonResponse({
      ok: true,
      edge: request.cf?.colo || "local",
    });
  }

  if (path === "/devshed/api/fetch-url") {
    return handleFetchUrl(url.searchParams.get("url"));
  }

  if (path === "/devshed/api/gh-workflows") {
    return handleGhWorkflows(request, url.searchParams.get("repo"), env, ctx);
  }

  if (path === "/devshed/api/health-probe") {
    return handleHealthProbe(request, url.searchParams.get("url"));
  }

  if (path === "/devshed/api/badge") {
    const label = url.searchParams.get("label") || "devshed";
    const value = url.searchParams.get("value") || "ok";
    const color = url.searchParams.get("color") || "blue";
    const svg = renderBadgeSvg(label, value, color);
    return new Response(svg, {
      status: 200,
      headers: {
        "Content-Type": "image/svg+xml; charset=utf-8",
        ...SECURITY_HEADERS,
        "Content-Security-Policy": "default-src 'none'",
        "Cache-Control": "public, max-age=300",
        ...CORS_HEADERS,
      },
    });
  }

  return jsonResponse({ ok: false, error: "Not found" }, 404);
}

export default {
  fetch: handleRequest,
};
