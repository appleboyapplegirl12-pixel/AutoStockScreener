/**
 * Cloudflare Worker — HKJC Live Odds GraphQL Proxy (Football + Horse Racing)
 *
 * Free tier: 100,000 requests/day, zero credit card required.
 * Deploy via Cloudflare Dashboard -> Workers & Pages -> Create Worker -> Paste this file -> Deploy.
 */

const HKJC_GRAPHQL_ENDPOINT = "https://info.cld.hkjc.com/graphql/base/";

// Restrict CORS strictly to your GitHub Pages origin and local preview servers
const ALLOWED_ORIGINS = [
  "https://appleboyapplegirl12-pixel.github.io",
  "http://127.0.0.1:8765",
  "http://127.0.0.1:8766",
  "http://localhost:8765",
  "http://localhost:8766",
];

function isOriginAllowed(origin) {
  return Boolean(
    origin &&
      (ALLOWED_ORIGINS.includes(origin) ||
        /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(origin))
  );
}

function getCorsHeaders(origin) {
  const allowed = isOriginAllowed(origin);
  return {
    "Access-Control-Allow-Origin": allowed ? origin : ALLOWED_ORIGINS[0],
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type",
    "Access-Control-Max-Age": "86400",
    Vary: "Origin",
  };
}

export default {
  async fetch(request) {
    const origin = request.headers.get("Origin") || "";
    const cors = getCorsHeaders(origin);

    // 1. Handle browser CORS preflight
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: cors });
    }

    // 2. Simple health-check endpoint (open Worker URL in browser to verify it's live)
    if (request.method === "GET") {
      return new Response(
        JSON.stringify({
          ok: true,
          service: "HKJC Quant Live Odds Proxy (Football + Racing)",
          endpoint: HKJC_GRAPHQL_ENDPOINT,
        }),
        {
          status: 200,
          headers: { ...cors, "Content-Type": "application/json; charset=utf-8" },
        }
      );
    }

    if (request.method !== "POST") {
      return new Response(JSON.stringify({ error: "Method Not Allowed" }), {
        status: 405,
        headers: { ...cors, "Content-Type": "application/json; charset=utf-8" },
      });
    }

    // Block cross-origin POST requests from untrusted web origins (no-Origin server calls still allowed)
    if (origin && !isOriginAllowed(origin)) {
      return new Response(JSON.stringify({ error: "Origin Not Allowed" }), {
        status: 403,
        headers: { ...cors, "Content-Type": "application/json; charset=utf-8" },
      });
    }

    try {
      const bodyText = await request.text();
      let parsed;
      try {
        parsed = JSON.parse(bodyText);
      } catch {
        return new Response(JSON.stringify({ error: "Invalid JSON body" }), {
          status: 400,
          headers: { ...cors, "Content-Type": "application/json; charset=utf-8" },
        });
      }

      // 3. Guardrail: only forward HKJC football `matches` or racing `raceMeetings` queries
      const q = String(parsed?.query || "");
      if (!q.includes("matches(") && !q.includes("raceMeetings(")) {
        return new Response(JSON.stringify({ error: "Unsupported GraphQL query" }), {
          status: 403,
          headers: { ...cors, "Content-Type": "application/json; charset=utf-8" },
        });
      }

      // 4. Forward to HKJC GraphQL with required HKJC frontend headers
      const upstream = await fetch(HKJC_GRAPHQL_ENDPOINT, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
          Origin: "https://bet.hkjc.com",
          Referer: "https://bet.hkjc.com/",
          "User-Agent":
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        },
        body: bodyText,
      });

      const respBody = await upstream.text();
      return new Response(respBody, {
        status: upstream.status,
        headers: {
          ...cors,
          "Content-Type": "application/json; charset=utf-8",
          "Cache-Control": "no-store",
        },
      });
    } catch (err) {
      return new Response(
        JSON.stringify({ error: `Proxy upstream error: ${String(err?.message || err)}` }),
        {
          status: 502,
          headers: { ...cors, "Content-Type": "application/json; charset=utf-8" },
        }
      );
    }
  },
};
