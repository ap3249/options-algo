// Pure rules of the paper desk: fills, charges, feed decoding. No page code here, so it can be tested alone.
(function (root) {
  var EOD = 15 * 60 + 20;                                   // open trades are closed at 15:20 IST

  function tick(p) { return Math.round(Math.round(p / 0.05) * 5) / 100; }
  function istMin(sec) { return Math.floor(((sec + 19800) % 86400) / 60); }

  // Same formula and rates as charges() in bot/options_live.py
  function charges(buy, sell) {
    var brokerage = 40, txn = 0.0003503 * (buy + sell), sebi = 0.000001 * (buy + sell);
    return brokerage + 0.0015 * sell + txn + sebi + 0.00003 * buy + 0.18 * (brokerage + txn + sebi);
  }
  function result(t, entry, exit) {
    var gross = (exit - entry) * t.qty, ch = charges(entry * t.qty, exit * t.qty);
    return { gross: +gross.toFixed(2), charges: +ch.toFixed(2), net: +(gross - ch).toFixed(2) };
  }
  function iso(sec) { return new Date(sec * 1000).toISOString(); }
  function opened(price, sec) { return { status: "open", entry_price: tick(price), entry_ts: iso(sec) }; }
  function closed(t, price, kind, sec) {
    var p = tick(price);
    return Object.assign({ status: "closed", exit_price: p, exit_kind: kind, exit_ts: iso(sec) }, result(t, +t.entry_price, p));
  }

  // One live price. Returns the fields that change, or null. Buy at the ask, sell at the bid.
  function step(t, q, sec) {
    var late = istMin(sec) >= EOD;
    if (t.status === "pending") {
      if (late) return { status: "cancelled" };
      return q.ask > 0 && q.ask <= +t.limit_price ? opened(q.ask, sec) : null;
    }
    if (t.status !== "open" || !(q.bid > 0)) return null;
    if (q.bid <= +t.sl) return closed(t, q.bid, "SL", sec);
    if (q.bid >= +t.tp) return closed(t, +t.tp, "TP", sec);
    return late ? closed(t, q.bid, "EOD", sec) : null;
  }

  // Works out what happened while nobody was watching, from 1-minute candles [sec, o, h, l, c].
  // Careful side: a limit fills only when price goes below it, and the stop counts first when both are touched.
  function replay(t, bars, fromSec) {
    var cur = Object.assign({}, t), out = {};
    function put(p) { Object.assign(cur, p); Object.assign(out, p); }
    for (var i = 0; i < bars.length; i++) {
      var b = bars[i], fresh = false;
      if (b[0] < fromSec) continue;
      if (istMin(b[0]) >= EOD) { put(cur.status === "pending" ? { status: "cancelled" } : closed(cur, b[1], "EOD", b[0])); break; }
      if (cur.status === "pending") {
        if (b[3] >= +cur.limit_price) continue;
        put(opened(Math.min(b[1], +cur.limit_price), b[0])); fresh = true;
      }
      if (!fresh && b[1] <= +cur.sl) { put(closed(cur, b[1], "SL", b[0])); break; }
      if (b[3] <= +cur.sl) { put(closed(cur, +cur.sl, "SL", b[0])); break; }
      if (!fresh && b[2] >= +cur.tp) { put(closed(cur, +cur.tp, "TP", b[0])); break; }
    }
    return out.status ? out : null;
  }

  // Problem with an order as text, or "".
  function check(o) {
    if (!(o.price > 0)) return "Enter a price.";
    if (!(o.sl > 0) || !(o.tp > 0)) return "Enter a stop loss and a target.";
    if (o.sl >= o.price) return "The stop loss must be below the buy price.";
    if (o.tp <= o.price) return "The target must be above the buy price.";
    if (!(o.lots >= 1) || o.lots % 1) return "Lots must be a whole number.";
    if (!o.reason) return "Write your reason first.";
    return "";
  }

  // Strike rules. NIFTY: premium 10 to 25, the strike nearest to the index. SENSEX: premium 50 or more, at most
  // 2 strikes out of the money, the farthest one that passes. Both need a tight spread and real volume.
  var RULES = { NIFTY: { min: 10, max: 25, steps: 19, near: true, text: "premium 10 to 25, nearest to the index" }, SENSEX: { min: 50, max: Infinity, steps: 2, near: false, text: "premium 50 or more, at most 2 strikes out of the money" } };
  // Strikes from ATM outwards, in the order to look at them
  function candidates(symbol, contracts, side, spot) {
    var l = contracts.filter(function (c) { return c.side === side; }).sort(function (a, b) { return a.strike - b.strike; }), atm = 0, out = [];
    l.forEach(function (c, i) { if (Math.abs(c.strike - spot) < Math.abs(l[atm].strike - spot)) atm = i; });
    for (var i = 0; i <= RULES[symbol].steps; i++) { var c = l[atm + (side === "CE" ? i : -i)]; if (c) out.push(c); }
    return RULES[symbol].near ? out : out.reverse();
  }
  // Why a strike does not pass, or ""
  function strikeProblem(symbol, q) {
    var r = RULES[symbol];
    if (!q || !(q.ask > 0) || !(q.bid > 0)) return "no buyer or seller";
    if (q.ask < r.min || q.ask > r.max) return "premium " + q.ask.toFixed(2) + " is outside the rule";
    if ((q.ask - q.bid) / q.ask > 0.01 && q.ask - q.bid > 0.101) return "the gap between bid and ask is too wide";
    return q.volume != null && q.volume < 1000 ? "too little volume" : "";
  }
  // Stop loss and target from the entry price, in percent
  function levels(price, slPct, tpPct) {
    if (!(price > 0)) return { sl: 0, tp: 0 };
    return { sl: Math.min(tick(price * (1 - slPct / 100)), tick(price - 0.05)), tp: Math.max(tick(price * (1 + tpPct / 100)), tick(price + 0.05)) };
  }

  // Minimal reader for Upstox's MarketDataFeedV3 protobuf: { key: {ltp, bid, ask} }
  function decode(buf) {
    var v = new DataView(buf), u = new Uint8Array(buf), out = {};
    function fields(pos, end, fn) {
      function varint() { var r = 0, m = 1, x; do { x = u[pos++]; r += (x & 127) * m; m *= 128; } while (x & 128 && pos < end); return r; }
      while (pos < end) {
        var tag = varint(), no = Math.floor(tag / 8), type = tag & 7;
        if (type === 0) varint();
        else if (type === 1) { fn(no, v.getFloat64(pos, true)); pos += 8; }
        else if (type === 2) { var n = varint(); fn(no, pos, pos + n); pos += n; }
        else if (type === 5) pos += 4;
        else throw new Error("Unknown feed data");
      }
    }
    fields(0, u.length, function (no, a, z) {
      if (no !== 2) return;                                 // feeds: map<key, Feed>
      var key = "", q = { ltp: 0, bid: 0, ask: 0 };
      fields(a, z, function (n1, a1, z1) {
        if (n1 === 1) key = new TextDecoder().decode(u.subarray(a1, z1));
        if (n1 !== 2) return;
        fields(a1, z1, function (n2, a2, z2) {
          if (n2 !== 2) return;                             // Feed.fullFeed
          fields(a2, z2, function (n3, a3, z3) {            // 1 = market, 2 = index
            fields(a3, z3, function (n4, a4, z4) {
              if (n4 === 1) fields(a4, z4, function (n5, x) { if (n5 === 1) q.ltp = x; });
              if (n4 === 2 && n3 === 1) {
                var first = true;
                fields(a4, z4, function (n5, a5, z5) {
                  if (n5 !== 1 || !first) return;
                  first = false;
                  fields(a5, z5, function (n6, x) { if (n6 === 2) q.bid = x; if (n6 === 4) q.ask = x; });
                });
              }
            });
          });
        });
      });
      if (key && q.ltp > 0) out[key] = q;
    });
    return out;
  }

  var api = { EOD: EOD, tick: tick, istMin: istMin, charges: charges, result: result, closed: closed, opened: opened, step: step, replay: replay, check: check, RULES: RULES, candidates: candidates, strikeProblem: strikeProblem, levels: levels, decode: decode };
  if (typeof module !== "undefined") module.exports = api; else root.Desk = api;
})(this);
