// Read-only market data for docs/desk.html. The Upstox token stays here, in the secret UPSTOX_ACCESS_TOKEN.
const CORS = {
  "Access-Control-Allow-Origin": "https://ap3249.github.io",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const INDEX: Record<string, string> = { NIFTY: "NSE_INDEX|Nifty 50", SENSEX: "BSE_INDEX|SENSEX" };
const KEY = /^(NSE_FO|BSE_FO|NSE_INDEX|BSE_INDEX)\|[A-Za-z0-9 ]{1,40}$/;
const reply = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { ...CORS, "Content-Type": "application/json" } });

class Upstream extends Error {}
async function upstox(path: string) {
  const r = await fetch("https://api.upstox.com" + path, {
    headers: { Authorization: `Bearer ${Deno.env.get("UPSTOX_ACCESS_TOKEN")}`, Accept: "application/json" },
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Upstream(`Upstox answered ${r.status}: ${j?.errors?.[0]?.message ?? "no details"}`);
  return j.data;
}

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return reply(405, { error: "Use POST" });

  // The public key is also a valid JWT, so check for a real signed-in user.
  const user = await fetch(Deno.env.get("SUPABASE_URL") + "/auth/v1/user", {
    headers: { Authorization: req.headers.get("Authorization") ?? "", apikey: Deno.env.get("SUPABASE_ANON_KEY") ?? "" },
  });
  await user.body?.cancel();
  if (!user.ok) return reply(401, { error: "Please sign in" });
  if (!Deno.env.get("UPSTOX_ACCESS_TOKEN")) return reply(500, { error: "The UPSTOX_ACCESS_TOKEN secret is not set in Supabase" });

  const b = await req.json().catch(() => ({}));
  const today = new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  try {
    if (b.action === "chain") {
      const key = INDEX[b.symbol];
      if (!key) return reply(400, { error: "Bad symbol" });
      const all = (await upstox("/v2/option/contract?instrument_key=" + encodeURIComponent(key)))
        .filter((c: { expiry: string }) => c.expiry >= today);
      const expiry = all.map((c: { expiry: string }) => c.expiry).sort()[0];
      return reply(200, {
        expiry,
        contracts: all.filter((c: { expiry: string }) => c.expiry === expiry).map((c: Record<string, unknown>) =>
          ({ key: c.instrument_key, strike: c.strike_price, side: c.instrument_type, lot: c.lot_size })),
      });
    }
    if (b.action === "quotes") {
      const keys = b.keys;
      if (!Array.isArray(keys) || !keys.length || keys.length > 20 || !keys.every((k) => KEY.test(k))) return reply(400, { error: "Bad keys" });
      const data = await upstox("/v3/market-quote/quotes?instrument_key=" + encodeURIComponent(keys.join(",")));
      const out: Record<string, unknown> = {};
      // deno-lint-ignore no-explicit-any
      for (const v of Object.values(data ?? {}) as any[]) {
        out[v.instrument_token] = { ltp: v.last_price, bid: v.depth?.buy?.[0]?.price ?? 0, ask: v.depth?.sell?.[0]?.price ?? 0, volume: v.volume ?? 0 };
      }
      return reply(200, { quotes: out });
    }
    if (b.action === "candles") {
      if (!KEY.test(b.key ?? "") || !/^\d{4}-\d{2}-\d{2}$/.test(b.date ?? "")) return reply(400, { error: "Bad request" });
      const k = encodeURIComponent(b.key);
      const data = await upstox(b.date === today
        ? `/v3/historical-candle/intraday/${k}/minutes/1`
        : `/v3/historical-candle/${k}/minutes/1/${b.date}/${b.date}`);
      const bars = (data?.candles ?? []).filter((c: string[]) => c[0].slice(0, 10) === b.date)
        .map((c: [string, number, number, number, number]) => [Date.parse(c[0]) / 1000, c[1], c[2], c[3], c[4]])
        .sort((x: number[], y: number[]) => x[0] - y[0]);
      return reply(200, { bars });
    }
    if (b.action === "feed") {
      const d = await upstox("/v3/feed/market-data-feed/authorize");   // one-time address, no token inside
      return reply(200, { url: d.authorized_redirect_uri });
    }
    return reply(400, { error: "Unknown action" });
  } catch (e) {
    return reply(502, { error: e instanceof Upstream ? e.message : "Could not reach Upstox" });
  }
});
