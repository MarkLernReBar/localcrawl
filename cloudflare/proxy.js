/**
 * LocalCrawl Cloudflare Worker Proxy
 *
 * Deploys an SSRF-hardened reverse proxy on Cloudflare's edge network so
 * self-hosted LocalCrawl instances can retry IP-blocked requests through
 * Cloudflare egress.
 *
 * Usage:
 *   https://your-worker.workers.dev/?url=https://example.com
 *
 * Deploy:
 *   npx wrangler deploy proxy.js --name localcrawl-proxy
 */

// Optional: restrict access with a shared secret
// Set via wrangler: wrangler secret put PROXY_KEY
const PROXY_KEY = null; // null = no auth required

// Headers to strip from the proxy response (hop-by-hop headers)
const STRIP_HEADERS = [
  'content-encoding',
  'content-length',
  'transfer-encoding',
  'connection',
  'keep-alive',
  'cf-ray',
  'cf-cache-status',
  'cf-request-id',
];

const BLOCKED_HOSTS = new Set([
  'localhost',
  'localhost.localdomain',
  'ip6-localhost',
  'ip6-loopback',
  'metadata.google.internal',
  'metadata.goog',
  'metadata',
  'instance-data',
  'instance-data.ec2.internal',
]);

const BLOCKED_SUFFIXES = ['.localhost', '.internal', '.local', '.localdomain', '.home.arpa'];

function isBlockedTarget(target) {
  const host = target.hostname.toLowerCase().replace(/\.$/, '').replace(/^\[|\]$/g, '');
  if (!host || BLOCKED_HOSTS.has(host)) return true;
  if (BLOCKED_SUFFIXES.some((suffix) => host.endsWith(suffix))) return true;
  // Block loopback, RFC1918, link-local/metadata, CGNAT, and IPv6 private literals
  if (
    host === '::1' ||
    host === '::' ||
    host.startsWith('fc') ||
    host.startsWith('fd') ||
    host.startsWith('fe80:') ||
    host.startsWith('::ffff:')
  ) {
    return true;
  }
  const ipv4 = host.match(/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/);
  if (ipv4) {
    const [a, b] = [Number(ipv4[1]), Number(ipv4[2])];
    if (
      a === 0 ||
      a === 10 ||
      a === 127 ||
      (a === 100 && b >= 64 && b <= 127) ||
      (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) ||
      (a === 192 && b === 168) ||
      a >= 224
    ) {
      return true;
    }
  }
  return false;
}

export default {
  async fetch(request, env) {
    if (request.method === 'OPTIONS') {
      return new Response(null, {
        headers: {
          'Access-Control-Allow-Origin': '*',
          'Access-Control-Allow-Methods': 'GET, POST, HEAD, OPTIONS',
          'Access-Control-Allow-Headers': '*',
          'Access-Control-Max-Age': '86400',
        },
      });
    }

    const url = new URL(request.url);

    if (url.pathname === '/' && !url.searchParams.has('url')) {
      return new Response(
        JSON.stringify({
          service: 'localcrawl-proxy',
          status: 'ok',
          usage: 'GET /?url=https://target-site.com',
        }),
        {
          headers: { 'Content-Type': 'application/json' },
        },
      );
    }

    if (PROXY_KEY || env?.PROXY_KEY) {
      const key = env?.PROXY_KEY || PROXY_KEY;
      const provided = url.searchParams.get('key') || request.headers.get('X-Proxy-Key');
      if (provided !== key) {
        return new Response('Unauthorized', { status: 401 });
      }
    }

    const targetUrl = url.searchParams.get('url');
    if (!targetUrl) {
      return new Response('Missing url parameter', { status: 400 });
    }

    let target;
    try {
      target = new URL(targetUrl);
    } catch {
      return new Response('Invalid url parameter', { status: 400 });
    }

    if (!['http:', 'https:'].includes(target.protocol)) {
      return new Response('Only http/https URLs are supported', { status: 400 });
    }

    if (isBlockedTarget(target)) {
      return new Response('Blocked private or internal target URL', { status: 403 });
    }

    try {
      const headers = new Headers();
      const forwardHeaders = [
        'accept',
        'accept-language',
        'content-type',
        'user-agent',
        'referer',
        'cookie',
      ];
      for (const h of forwardHeaders) {
        const val = request.headers.get(h);
        if (val) headers.set(h, val);
      }

      if (!headers.has('user-agent')) {
        headers.set(
          'user-agent',
          'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) ' +
            'AppleWebKit/537.36 (KHTML, like Gecko) ' +
            'Chrome/125.0.0.0 Safari/537.36',
        );
      }

      const fetchOpts = {
        method: request.method,
        headers,
        redirect: 'manual',
      };

      if (['POST', 'PUT', 'PATCH'].includes(request.method)) {
        fetchOpts.body = await request.text();
      }

      let currentUrl = target;
      let response = await fetch(currentUrl.toString(), fetchOpts);
      for (let hop = 0; hop < 5 && response.status >= 300 && response.status < 400; hop += 1) {
        const loc = response.headers.get('location');
        if (!loc) break;
        const nextUrl = new URL(loc, currentUrl);
        if (!['http:', 'https:'].includes(nextUrl.protocol) || isBlockedTarget(nextUrl)) {
          return new Response('Blocked redirect to private or internal target URL', { status: 403 });
        }
        currentUrl = nextUrl;
        response = await fetch(currentUrl.toString(), { ...fetchOpts, method: 'GET', body: undefined });
      }

      const respHeaders = new Headers();
      for (const [key, value] of response.headers.entries()) {
        if (!STRIP_HEADERS.includes(key.toLowerCase())) {
          respHeaders.set(key, value);
        }
      }
      respHeaders.set('Access-Control-Allow-Origin', '*');
      respHeaders.set('X-Proxied-By', 'localcrawl-proxy');

      return new Response(response.body, {
        status: response.status,
        statusText: response.statusText,
        headers: respHeaders,
      });
    } catch (err) {
      return new Response(
        JSON.stringify({
          error: 'Proxy fetch failed',
          message: err.message,
          target: targetUrl,
        }),
        {
          status: 502,
          headers: {
            'Content-Type': 'application/json',
            'Access-Control-Allow-Origin': '*',
          },
        },
      );
    }
  },
};
