// Independent evidence collector. Never grant purchases or forward request bodies.
import { createHmac, timingSafeEqual } from 'node:crypto';

const apps = new Map([['APP_STORE', 'appbb327193cd'], ['PLAY_STORE', 'appdf50e5b4d8']]);
const packs = new Map([['flueai_plantao_20', 20], ['flueai_plantao_60', 60]]);
const types = new Set(['NON_RENEWING_PURCHASE', 'CANCELLATION', 'REFUND_REVERSED']);
const validId = value => typeof value === 'string' && value.length > 0 &&
  value.length <= 512 && value.trim() === value;
const result = status => new Response(null, { status, headers: { 'Cache-Control': 'no-store' } });

function authenticated(request, expected) {
  if (!expected || expected.length < 40) return false;
  const encode = new TextEncoder();
  const actual = encode.encode(request.headers.get('Authorization') ?? '');
  const required = encode.encode(expected);
  return actual.length === required.length && timingSafeEqual(actual, required);
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.protocol !== 'https:' || url.pathname !== '/revenuecat' || url.search) return result(404);
    if (request.method !== 'POST') return result(405);
    if (!authenticated(request, env.RC_AUTH)) return result(401);
    if (!request.headers.get('Content-Type')?.match(/^application\/json(?:;|$)/i)) return result(415);
    if (Number(request.headers.get('Content-Length')) > 131072) return result(413);
    const body = await request.json().catch(() => null);
    const e = body?.event;
    if (!e || typeof e.type !== 'string') return result(400);
    // A dashboard ping carries no receipt. Discard unrelated events without triggering retries.
    if (e.type === 'TEST') return result(200);
    if (e.environment !== 'SANDBOX' || !apps.has(e.store) || apps.get(e.store) !== e.app_id ||
        !packs.has(e.product_id) || !types.has(e.type) || e.is_family_share ||
        (e.type === 'REFUND_REVERSED' && e.store !== 'APP_STORE')) return result(204);
    if (!validId(e.id) || !validId(e.transaction_id) ||
        !Number.isSafeInteger(e.event_timestamp_ms) || e.event_timestamp_ms <= 0 ||
        (e.quantity !== undefined && e.quantity !== 1)) return result(400);
    if (!env.TX_KEY || env.TX_KEY.length < 32) return result(503);
    const hash = (kind, value) => createHmac('sha256', env.TX_KEY)
      .update(JSON.stringify([kind, e.store, value])).digest('hex');
    try {
      await env.DB.prepare(`INSERT INTO deliveries
        (event_hash,order_hash,store,minutes,kind,event_ms) VALUES (?,?,?,?,?,?)
        ON CONFLICT(event_hash) DO NOTHING`)
        .bind(hash('event', e.id), hash('order', e.transaction_id), e.store,
          packs.get(e.product_id), e.type, e.event_timestamp_ms).run();
      return result(200);
    } catch {
      return result(503);
    }
  },

  async scheduled(_event, env) {
    await env.DB.prepare("DELETE FROM deliveries WHERE received < unixepoch('now','-14 days')").run();
  },
};
