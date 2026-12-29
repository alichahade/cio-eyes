"""day-1.1 (29 Dec 2026): eyes for the daily trade. Paper research only: no orders, no phone rings, no holdings, no key is ever printed.
  pre     before the open: how often each candidate reached a target before a stop in its own last 60 sessions (real) and in 10,000
          neutral replays (no opinion on direction), after cost; plus pooled tests of two day-trade ideas.
  quotes  stamped prices of the candidates (Tiingo IEX, checked against Finnhub).
  first   first hour: the stocks rising against the market, grouped by who really moves together (60-day residual correlation).
  close   prices at the close, and the score of the first-hour picks (day/out/first_log.csv).
Candidates: the night scan (scan/out/latest.json) + day/names.txt. Standard library + numpy."""
import csv, datetime as D, glob, json, os, sys, time, urllib.error, urllib.request as U
from zoneinfo import ZoneInfo
import numpy as np
VERSION = "day-1.1"
NY, AMS = ZoneInfo("America/New_York"), ZoneInfo("Europe/Amsterdam")
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "out"); DATA = os.path.join(ROOT, "data")
E = os.environ.get; F, M, T = E("F", ""), E("M", ""), E("T", "")
COST = 0.2                                   # % of the position, both ways together (the minute lab's figure)
TPS, SLS = (1, 1.5, 2, 3, 4, 5, 7), (1, 1.5, 2, 3, 4, 5)
REPLAYS, SEED, BARS = 10000, 19, 78
LAST = {}

def now(): return D.datetime.now(NY)
def stamp(d=None): return (d or now()).astimezone(AMS).strftime("%Y-%m-%d %H:%M Amsterdam")
def clean(s):
    for k in (F, M, T):
        if k: s = s.replace(k, "***")
    return s

def get(url, host, gap, tries=4):
    why = ""
    for a in range(tries):
        w = gap - (time.time() - LAST.get(host, 0))
        if w > 0: time.sleep(w)
        LAST[host] = time.time()
        try:
            with U.urlopen(U.Request(url, headers={"User-Agent": "cio-research/1.0", "Accept": "application/json"}), timeout=60) as r:
                return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            why = "HTTP %d" % e.code
            if e.code == 429: time.sleep(20); continue
            break
        except Exception as e:
            why = type(e).__name__; time.sleep(3)
    print("source failed:", host, why); return None

def save(name, obj):
    os.makedirs(OUT, exist_ok=True)
    json.dump(obj, open(os.path.join(OUT, name), "w"), ensure_ascii=False, separators=(",", ":"))

def names(limit=45):
    out = []
    try:
        for ln in open(os.path.join(HERE, "names.txt"), encoding="utf-8"):
            out += [x.strip().upper() for x in ln.split("#")[0].replace(",", " ").split()]
    except OSError: pass
    try:
        d = json.load(open(os.path.join(ROOT, "scan/out/latest.json")))
        for k in ("new", "top", "open", "pending"): out += [x["t"] for x in d.get(k, [])]
    except Exception as e: print("night scan not read:", type(e).__name__)
    return list(dict.fromkeys(x for x in out if x.replace(".", "").replace("-", "").isalnum()))[:limit]

def tiingo(tickers=None):
    if not T: return {}
    j = get("https://api.tiingo.com/iex/?" + ("tickers=%s&" % ",".join(tickers) if tickers else "") + "token=" + T, "tiingo", 1)
    out = {}
    for x in j if isinstance(j, list) else []:
        px, pc = x.get("tngoLast") or x.get("last"), x.get("prevClose")
        if not px or not pc: continue
        try: at = D.datetime.fromisoformat(str(x.get("lastSaleTimestamp") or x.get("timestamp")).replace("Z", "+00:00")[:32])
        except ValueError: continue
        if at.tzinfo is None: at = at.replace(tzinfo=D.timezone.utc)
        out[str(x["ticker"]).upper()] = {"px": round(px, 3), "pc": pc, "o": x.get("open"), "h": x.get("high"), "l": x.get("low"),
                                         "pct": round((px / pc - 1) * 100, 2), "at": at}
    return out

def finnhub(t):
    if not F: return None
    j = get("https://finnhub.io/api/v1/quote?symbol=%s&token=%s" % (t, F), "finnhub", 2.2, 2)
    if not j or not j.get("c") or not j.get("pc"): return None
    return {"px": j["c"], "pc": j["pc"], "o": j.get("o"), "h": j.get("h"), "l": j.get("l"), "pct": round((j["c"] / j["pc"] - 1) * 100, 2),
            "at": D.datetime.fromtimestamp(j.get("t") or 0, D.timezone.utc)}

def quotes(ts):
    a, out, off = tiingo(ts), {}, []
    for t in ts:
        x, y = a.get(t), finnhub(t)
        q = max([z for z in (x, y) if z], key=lambda z: z["at"], default=None)
        if not q: off.append(t); continue
        r = {k: v for k, v in q.items() if k != "at"}
        r["at"] = stamp(q["at"]); r["age_min"] = int((now() - q["at"]).total_seconds() / 60); r["src"] = "tiingo" if q is x else "finnhub"
        if x and y and abs(x["px"] / y["px"] - 1) > 0.01 and abs((x["at"] - y["at"]).total_seconds()) < 900: r["differ"] = y["px"] if q is x else x["px"]
        out[t] = r
    return out, off

# ---------------------------------------------------------------- the odds
def bars5(t, days=100):
    """full regular sessions of 5-minute bars: array sessions x 78 x (open, high, low, close); split-adjusted"""
    n = now().date()
    j = get("https://api.massive.com/v2/aggs/ticker/%s/range/5/minute/%s/%s?adjusted=true&sort=asc&limit=50000&apiKey=%s" % (
        t, n - D.timedelta(days=days), n - D.timedelta(days=1), M), "massive", 12.8, 6)
    return sessions((j or {}).get("results") or [])

def sessions(rows):
    by = {}
    for x in rows:
        d = D.datetime.fromtimestamp(x["t"] / 1000, NY); k = (d.hour * 60 + d.minute - 570) // 5
        if 0 <= k < BARS: by.setdefault(d.date(), {})[k] = (x["o"], x["h"], x["l"], x["c"])
    out = []
    for d in sorted(by):
        s = by[d]
        if len(s) < 70 or 0 not in s: continue          # half days and thin names are left out
        rowsd, c = [], s[0][0]
        for k in range(BARS):
            rowsd.append(s.get(k, (c,) * 4)); c = rowsd[-1][3]
        out.append(rowsd)
    return np.array(out[-60:], dtype=float) if out else np.zeros((0, BARS, 4))

def touch(entry, o, h, l, c, tp, sl):
    """win share, loss share, neither share, average net %. A bar that touches both counts as the stop; a gap through the stop or the target fills at that open."""
    e = entry[:, None]; up, dn = h >= e * (1 + tp / 100), l <= e * (1 - sl / 100); big = o.shape[1]
    iu = np.where(up.any(1), up.argmax(1), big); idn = np.where(dn.any(1), dn.argmax(1), big)
    r = np.arange(len(entry)); win, loss = iu < idn, (idn <= iu) & (idn < big)
    fill = np.minimum(o[r, np.minimum(idn, big - 1)] / entry - 1, -sl / 100) * 100
    good = np.maximum(o[r, np.minimum(iu, big - 1)] / entry - 1, tp / 100) * 100
    ret = np.where(win, good, np.where(loss, fill, (c[:, -1] / entry - 1) * 100)) - COST
    return [round(100 * win.mean()), round(100 * loss.mean()), round(100 * (1 - win.mean() - loss.mean())), round(float(ret.mean()), 2)]

def chain(b, i, days): return b[i:i + days].reshape(-1, 4)

def replay(b, days, rng):
    """neutral replays: hour-long pieces of the stock's own bars at the same time of day, its own night gaps, the average drift of every hour and night taken out"""
    n = len(b); prev = np.concatenate([b[:1, 0, 0], b[:-1, -1, 3]]); pc = np.concatenate([prev[:, None], b[:, :-1, 3]], 1)
    x = np.log(b / pc[:, :, None]); x -= x[:, :, 3].mean(0)[None, :, None]; blocks = [(k, min(k + 12, BARS)) for k in range(0, BARS, 12)]
    parts = []
    for d in range(days):
        for a, z in blocks: parts.append(x[rng.integers(0, n, REPLAYS), a:z])
    p = np.concatenate(parts, 1); base = np.concatenate([np.zeros((REPLAYS, 1)), np.cumsum(p[:, :, 3], 1)[:, :-1]], 1)
    lv = np.exp(p + base[:, :, None]); return lv[:, 0, 0], lv

def odds(b, seed=SEED):
    out = {"sessions": len(b)}; rng = np.random.default_rng(seed)
    for days in (1, 5):
        idx = range(len(b) - days + 1); h = np.stack([chain(b, i, days) for i in idx]); e, sim = replay(b, days, rng)
        out["d%d" % days] = [[tp, sl] + touch(h[:, 0, 0], h[:, :, 0], h[:, :, 1], h[:, :, 2], h[:, :, 3], tp, sl)
                             + touch(e, sim[:, :, 0], sim[:, :, 1], sim[:, :, 2], sim[:, :, 3], tp, sl)[:4] for tp in TPS for sl in SLS]
    rng_day = (b[:, :, 1].max(1) / b[:, :, 2].min(1) - 1) * 100; out["day_range_pct"] = round(float(np.median(rng_day)), 2)
    return out

def ideas(all_b):
    """pooled over all candidates, last 60 sessions, after cost: does buying strength inside the day pay?"""
    acc = {"orb30": [], "strong_1030": []}
    for b in all_b.values():
        for i in range(1, len(b)):
            d = b[i]; hi, lo, pc = d[:6, 1].max(), d[:6, 2].min(), b[i - 1][-1, 3]
            k = next((k for k in range(6, 24) if d[k, 3] > hi), None)
            if k is not None and k + 1 < BARS:
                e, st = d[k + 1, 0], (hi + lo) / 2; ri = (e / st - 1) * 100 if st > 0 else 0
                if ri > 0.15:
                    z = d[k + 1:]; acc["orb30"].append(touch(np.array([e]), z[None, :, 0], z[None, :, 1], z[None, :, 2], z[None, :, 3], ri, ri)[3])
            if d[11, 3] >= pc * 1.02 and d[11, 3] > d[0, 0]: acc["strong_1030"].append((d[-1, 3] / d[12, 0] - 1) * 100 - COST)
    return {k: {"n": len(v), "win_pct": round(100 * float(np.mean(np.array(v) > 0))), "avg_net_pct": round(float(np.mean(v)), 3),
                "median_net_pct": round(float(np.median(v)), 3)} if v else {"n": 0} for k, v in acc.items()}

def pre():
    res, keep, skip = {}, {}, []
    for t in names():
        b = bars5(t)
        if len(b) < 20: skip.append(t); continue
        res[t] = odds(b); keep[t] = b
    save("odds.json", {"v": VERSION, "at": stamp(), "seed": SEED, "cost_pct": COST, "entry": "the open",
                       "cols": ["target_pct", "stop_pct", "hist_target_first", "hist_stop_first", "hist_neither", "hist_avg_net", "neutral_target_first",
                                "neutral_stop_first", "neutral_neither", "neutral_avg_net"],
                       "note": "d1 = out by the close, d5 = out by the fifth close. hist: the stock's last sessions (5-day windows overlap, so few are independent). neutral: 10,000 replays with no drift, a yardstick, not a forecast.",
                       "ideas_pooled": ideas(keep), "skipped": skip, "t": res})
    print("odds:", len(res), "names, skipped", len(skip))

# ---------------------------------------------------------------- the first hour
def daily():
    fs = sorted(glob.glob(DATA + "/daily/*.csv"))[-64:]; tab = []
    for f in fs:
        d = {}
        for ln in open(f):
            p = ln.strip().split(",")
            if len(p) == 6: d[p[0]] = (float(p[4]), float(p[4]) * float(p[5]))
        if len(d) > 500: tab.append(d)
    if len(tab) < 40: return [], None, None
    last = os.path.basename(fs[-1])[:-4]
    u = [t for t, (c, dv) in tab[-1].items() if c >= 8 and all(t in d for d in tab) and np.mean([d[t][1] for d in tab[-20:]]) >= 60e6]
    r = np.diff(np.log(np.array([[d[t][0] for t in u] for d in tab])), axis=0); r = np.clip(r, -.25, .25)
    m = r.mean(1); mc = m - m.mean(); beta = (r * mc[:, None]).mean(0) / (mc ** 2).mean()
    z = r - r.mean(0) - mc[:, None] * beta; z /= z.std(0) + 1e-9
    return u, z, last

def groups(lead, u, z, cut=0.45, least=3):
    ix = [u.index(t) for t in lead]; c = z[:, ix].T @ z[:, ix] / len(z); left, out = set(range(len(ix))), []
    while left:
        s = max(left, key=lambda i: (sum(c[i, j] >= cut for j in left), lead_score[lead[i]])); g = [j for j in left if c[s, j] >= cut]
        if len(g) < least: break
        out.append([lead[j] for j in sorted(g, key=lambda j: -lead_score[lead[j]])]); left -= set(g)
    return out
lead_score = {}

def first():
    u, z, last = daily(); q = tiingo() if u else {}
    fresh = {t: q[t] for t in u if t in q and q[t]["o"] and q[t]["at"].astimezone(NY).date() == now().date()}
    print("whole-market list:", len(q), "names; liquid universe:", len(u), "; fresh today:", len(fresh), "; daily bars until", last)
    src = "tiingo, whole market"; spy = (tiingo(["SPY"]) or {}).get("SPY") or finnhub("SPY")
    if len(fresh) < 300:
        src = "candidates only (whole-market list not available: %d fresh of %d)" % (len(fresh), len(u)); fresh = {}
        for t in names(60):
            x = finnhub(t)
            if x and x["o"] and x["at"].astimezone(NY).date() == now().date(): fresh[t] = x
    base = spy["pct"] if spy else float(np.median([x["pct"] for x in fresh.values()])) if fresh else 0.0
    lead_score.clear(); lead_score.update({t: x["pct"] - base for t, x in fresh.items() if x["pct"] - base >= 1.5 and x["px"] > x["o"]})
    lead = sorted(lead_score, key=lead_score.get, reverse=True)[:80]; known = [t for t in lead if t in u]
    gs = groups(known, u, z) if len(known) >= 3 else []
    row = lambda t: {"t": t, "pct": fresh[t]["pct"], "from_open": round((fresh[t]["px"] / fresh[t]["o"] - 1) * 100, 2), "px": fresh[t]["px"], "at": stamp(fresh[t]["at"])}
    size = {i: sum(z[:, u.index(g[0])] @ z / len(z) >= .45) for i, g in enumerate(gs)}
    o = {"v": VERSION, "at": stamp(), "day": str(now().date()), "source": src, "looked_at": len(fresh), "daily_until": last, "spy_pct": base,
         "groups": [{"rising": len(g), "known_peers": int(size[i]), "names": [row(t) for t in g[:8]]} for i, g in enumerate(gs[:6])],
         "leaders": [row(t) for t in lead[:20]], "note": "not measured yet: every day's picks are scored at the close in first_log.csv"}
    save("first.json", o); print("first hour:", len(fresh), "stocks,", len(lead), "leaders,", len(gs), "groups;", src)

def close():
    qs()
    try: f = json.load(open(os.path.join(OUT, "first.json")))
    except Exception: return
    if f["day"] != str(now().date()): return
    pick = [(("group%d" % (i + 1)), x) for i, g in enumerate(f["groups"][:3]) for x in g["names"][:3]] + [("leader", x) for x in f["leaders"][:5]]
    ts = list(dict.fromkeys(x["t"] for _, x in pick)) + ["SPY"]; q = tiingo(ts); p = os.path.join(OUT, "first_log.csv"); new = not os.path.exists(p)
    with open(p, "a", newline="") as h:
        w = csv.writer(h)
        if new: w.writerow(["day", "kind", "t", "px_first", "px_close", "net_pct", "spy_day_pct"])
        for k, x in pick:
            c = q.get(x["t"]) or finnhub(x["t"])
            if c: w.writerow([f["day"], k, x["t"], x["px"], c["px"], round((c["px"] / x["px"] - 1) * 100 - COST, 2), (q.get("SPY") or {}).get("pct")])

def qs():
    a, off = quotes(["SPY", "QQQ", "SMH"] + names()); save("quotes.json", {"v": VERSION, "at": stamp(), "missing": off, "q": a}); print("quotes:", len(a), "missing", len(off))

def selftest():
    ok = True
    def check(n, c):
        nonlocal ok; ok &= bool(c); print("ok  " if c else "FAIL", n)
    f = lambda rows: np.array([rows], dtype=float)
    def one(rows, tp, sl): a = f(rows); return touch(np.array([100.]), a[:, :, 0], a[:, :, 1], a[:, :, 2], a[:, :, 3], tp, sl)
    check("target first", one([(100, 101, 99.5, 100.5), (100.5, 102.1, 100, 102)], 2, 1) == [100, 0, 0, round(2 - COST, 2)])
    check("both in one bar counts as the stop", one([(100, 103, 98, 100)], 2, 1) == [0, 100, 0, round(-1 - COST, 2)])
    check("a gap through the stop fills at the open", one([(100, 100.5, 99.8, 100), (95, 96, 94, 95)], 2, 1) == [0, 100, 0, round(-5 - COST, 2)])
    check("a gap over the target fills at the open", one([(100, 100.5, 99.8, 100), (105, 106, 104, 105)], 2, 1) == [100, 0, 0, round(5 - COST, 2)])
    check("neither: the last close decides", one([(100, 100.4, 99.8, 100.3)], 2, 1) == [0, 0, 100, round(0.3 - COST, 2)])
    r = np.random.default_rng(1); s = np.exp(np.cumsum(r.normal(0, .0015, (60, BARS, 4)).reshape(60 * BARS, 4)[:, 3])).reshape(60, BARS) * 50
    o = np.concatenate([[50.], s.reshape(-1)[:-1]]).reshape(60, BARS); b = np.stack([o, np.maximum(o, s) * 1.0005, np.minimum(o, s) * .9995, s], 2)
    x = odds(b); y = {(c[0], c[1]): c for c in x["d5"]}
    check("shares add to 100", all(abs(sum(c[2:5]) - 100) <= 1 and abs(sum(c[6:9]) - 100) <= 1 for k in ("d1", "d5") for c in x[k]))
    check("a neutral walk: a wide target is reached less often", y[(1, 3)][6] > y[(5, 3)][6] and y[(3, 3)][6] < 62)
    check("a neutral walk earns nothing: the average is about minus the cost", all(abs(c[9] + COST) < .12 for c in x["d5"]))
    check("same seed, same answer", odds(b) == x)
    t0 = int(D.datetime(2026, 12, 28, 9, 30, tzinfo=NY).timestamp() * 1000); full = [dict(t=t0 + k * 300000, o=10, h=11, l=9, c=10) for k in range(78)]
    check("sessions: a full day is kept, a half day is not", len(sessions(full)) == 1 and len(sessions(full[:42])) == 0)
    z = r.normal(size=(60, 30)); z[:, :5] = z[:, :1] * 1.5 + z[:, :5]; z = (z - z.mean(0)) / z.std(0); u = ["S%d" % i for i in range(30)]
    lead_score.clear(); lead_score.update({t: 2.0 for t in u}); g = groups(u, u, z)
    check("groups: the five that move together are found, noise is not", len(g) == 1 and set(g[0]) == set(u[:5]))
    check("keys never leave", clean("x" + (F or "k")) != "" and "print(url" not in open(__file__).read().replace('"print(url"', ""))
    print("SELFTEST", "PASS" if ok else "FAIL"); return 0 if ok else 1

if __name__ == "__main__":
    m = (sys.argv[1:] or ["quotes"])[0]
    if m == "selftest": sys.exit(selftest())
    print(VERSION, m, stamp())
    try: {"pre": lambda: (qs(), pre()), "quotes": qs, "first": lambda: (first(), qs()), "close": close}[m]()
    except Exception as e: print("failed:", clean("%s: %s" % (type(e).__name__, e))); sys.exit(1)
