// Starts the trade-review workflow for a signed-in dashboard user.
// The GitHub token stays on the server, in the Edge Function secret GH_REVIEW_TOKEN.
const REPO = "ap3249/options-algo";
const CORS = {
  "Access-Control-Allow-Origin": "https://ap3249.github.io",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const reply = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), { status, headers: { ...CORS, "Content-Type": "application/json" } });

Deno.serve(async (req: Request) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: CORS });
  if (req.method !== "POST") return reply(405, { error: "Use POST" });

  // The public key is also a valid JWT, so check for a real signed-in user.
  const user = await fetch(Deno.env.get("SUPABASE_URL") + "/auth/v1/user", {
    headers: { Authorization: req.headers.get("Authorization") ?? "", apikey: Deno.env.get("SUPABASE_ANON_KEY") ?? "" },
  });
  await user.body?.cancel();
  if (!user.ok) return reply(401, { error: "Please sign in" });

  const { date } = await req.json().catch(() => ({ date: "" }));
  if (typeof date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(date)) return reply(400, { error: "Bad date" });

  const token = Deno.env.get("GH_REVIEW_TOKEN");
  if (!token) return reply(500, { error: "The GH_REVIEW_TOKEN secret is not set in Supabase" });

  const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/trade-review.yml/dispatches`, {
    method: "POST",
    headers: { Authorization: `Bearer ${token}`, Accept: "application/vnd.github+json", "User-Agent": "options-algo" },
    body: JSON.stringify({ ref: "main", inputs: { date } }),
  });
  await r.body?.cancel();
  if (!r.ok) return reply(502, { error: `GitHub answered ${r.status}: check the token` });
  return reply(200, { ok: true });
});
