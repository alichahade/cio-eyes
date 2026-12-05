# Company layer for the nightly scan: reads each company's own filed numbers (SEC, free, no key),
# builds the same readings the company score was tested on, and writes scan/out/company.json.
# The score measures how cheap a company is against its own business (sales, cash, free cash). It is shown as a reading, never used as a gate.
import os, sys, json, time, gzip, glob, urllib.request as U
import numpy as np, pandas as pd
HERE = os.path.dirname(os.path.abspath(__file__)); DATA = os.environ.get("DATA", "data")
UA = {"User-Agent": "cio-eyes-scan/1.0", "Accept-Encoding": "gzip"}
G2 = ["rev_yoy", "rev_acc", "ni_chg", "op_m", "op_m_chg", "gm", "ni_m", "roe", "roa", "cfo_a", "accr", "lev", "cash_a", "debt_a", "sh_yoy", "rd_rev", "ep", "sp", "bp", "fcfp", "cashp", "opp", "lmcap"]
FLOW = {"rev": ["RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet", "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueGoodsNet", "RevenuesNetOfInterestExpense"],
        "ni": ["NetIncomeLoss", "ProfitLoss"], "op": ["OperatingIncomeLoss"], "gp": ["GrossProfit"],
        "cfo": ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
        "capex": ["PaymentsToAcquirePropertyPlantAndEquipment"], "rd": ["ResearchAndDevelopmentExpense"]}
STOCK = {"assets": ["Assets"], "eq": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"], "liab": ["Liabilities"],
         "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"], "debt": ["LongTermDebtNoncurrent", "LongTermDebt"], "sh": ["CommonStockSharesOutstanding"]}

def get(url, tries=4):
    for a in range(tries):
        try:
            r = U.urlopen(U.Request(url, headers=UA), timeout=60); b = r.read()
            return gzip.decompress(b) if r.headers.get("Content-Encoding") == "gzip" else b
        except Exception as e:
            if getattr(e, "code", 0) in (403, 404): return None
            time.sleep(2 + 3 * a)
    return None

def timeline(facts, asof=None):
    """every filing date of one company with the numbers known on that date (same code as the study)."""
    g = facts.get("us-gaap", {}); dei = facts.get("dei", {})
    def series(tags, src=g, unit="USD"):
        rows = []
        for pr, t in enumerate(tags):
            for x in src.get(t, {}).get("units", {}).get(unit, []):
                if x.get("form", "")[:4] in ("10-Q", "10-K"): rows.append((x.get("start"), x["end"], x["val"], x["filed"], pr))
        if not rows: return None
        d = pd.DataFrame(rows, columns=["start", "end", "val", "filed", "pr"])
        d["end"] = pd.to_datetime(d.end); d["filed"] = pd.to_datetime(d.filed); d["start"] = pd.to_datetime(d.start)
        if asof is not None: d = d[d.filed < asof]
        return d if len(d) else None
    rec = {}
    for k, tags in FLOW.items():
        d = series(tags)
        if d is None: continue
        d["dur"] = (d.end - d.start).dt.days
        d = d.sort_values(["filed", "pr"]).drop_duplicates(["start", "end"], keep="first")
        q = d[d.dur.between(80, 100)][["end", "val", "filed"]]; ytd = d[d.dur.between(170, 290)][["start", "end", "val", "filed", "dur"]]
        allp = d[["start", "end", "val", "filed", "dur"]]; qs = {r.end: (r.val, r.filed) for r in q.itertuples()}
        for r in pd.concat([ytd, d[d.dur.between(350, 380)][["start", "end", "val", "filed", "dur"]]]).sort_values("dur").itertuples():
            if r.end in qs: continue
            prev = allp[(allp.start == r.start) & (allp.end < r.end) & ((r.end - allp.end).dt.days.between(80, 100))]
            if len(prev): qs[r.end] = (r.val - prev.iloc[-1].val, r.filed)
        if qs: rec[k] = pd.DataFrame([(e, v, f) for e, (v, f) in qs.items()], columns=["end", "val", "filed"]).sort_values("end")
    for k, tags in STOCK.items():
        d = series(tags) if k != "sh" else series(tags, unit="shares")
        if k == "sh":
            d2 = series(["EntityCommonStockSharesOutstanding"], src=dei, unit="shares")
            d = pd.concat([x for x in (d, d2) if x is not None]) if (d is not None or d2 is not None) else None
        if d is None: continue
        rec[k] = d.sort_values(["filed", "pr"]).drop_duplicates(["end"], keep="first")[["end", "val", "filed"]].sort_values("end")
    if "rev" not in rec and "ni" not in rec: return None
    fil = sorted(set(pd.concat([v.filed for v in rec.values()]).tolist())); T = pd.DataFrame({"filed": fil})
    for k, v in rec.items():
        if k in FLOW:
            v = v.sort_values("end").reset_index(drop=True)
            v["ttm"] = v.val.rolling(4).sum().where((v.end - v.end.shift(3)).dt.days.between(260, 290))
            near = pd.merge_asof(v[["end"]].assign(k=v.end - pd.Timedelta(days=365)).sort_values("k"), v[["end", "val"]].rename(columns={"end": "e0", "val": "v0"}).sort_values("e0"),
                                 left_on="k", right_on="e0", direction="nearest", tolerance=pd.Timedelta(days=12))
            v = v.merge(near[["end", "v0"]], on="end", how="left").sort_values("filed")
            m = pd.merge_asof(T, v[["filed", "end", "val", "ttm", "v0"]], on="filed")
            T[k + "_q"] = m.val; T[k + "_ttm"] = m.ttm; T[k + "_q0"] = m.v0
        else:
            v = v.sort_values("filed"); T[k] = pd.merge_asof(T, v[["filed", "val"]], on="filed").val
            if k == "sh":
                vv = v.sort_values("end")
                near = pd.merge_asof(vv[["end"]].assign(k=vv.end - pd.Timedelta(days=365)).sort_values("k"), vv[["end", "val"]].rename(columns={"end": "e0", "val": "v0"}),
                                     left_on="k", right_on="e0", direction="nearest", tolerance=pd.Timedelta(days=60))
                vv = vv.merge(near[["end", "v0"]], on="end", how="left").sort_values("filed"); T["sh0"] = pd.merge_asof(T, vv[["filed", "v0"]], on="filed").v0
    for c in ("rev_q", "rev_q0", "rev_ttm", "ni_q", "ni_q0", "ni_ttm", "op_ttm", "gp_ttm", "cfo_ttm", "capex_ttm", "rd_ttm", "assets", "eq", "liab", "cash", "debt", "sh", "sh0"):
        if c not in T: T[c] = np.nan
    return T

def readings(T, price, today, split=1.0):
    """the 23 readings for the latest filing, with today's price for the value ratios."""
    R = T.copy(); s = lambda x: x.where(np.isfinite(x))
    R["rev_yoy"] = s(R.rev_q / R.rev_q0.where(R.rev_q0 > 0) - 1).clip(-1, 5); R["rev_acc"] = R.rev_yoy - R.rev_yoy.shift(1)
    R["ni_chg"] = s((R.ni_q - R.ni_q0) / R.assets); R["op_m"] = s(R.op_ttm / R.rev_ttm.where(R.rev_ttm > 0)).clip(-2, 1); R["op_m_chg"] = R.op_m - R.op_m.shift(4)
    R["gm"] = s(R.gp_ttm / R.rev_ttm.where(R.rev_ttm > 0)).clip(-1, 1); R["ni_m"] = s(R.ni_ttm / R.rev_ttm.where(R.rev_ttm > 0)).clip(-2, 1)
    R["roe"] = s(R.ni_ttm / R["eq"].where(R["eq"] > 0)).clip(-2, 2); R["roa"] = s(R.ni_ttm / R.assets); R["cfo_a"] = s(R.cfo_ttm / R.assets); R["accr"] = s((R.ni_ttm - R.cfo_ttm) / R.assets)
    R["lev"] = s(1 - R["eq"] / R.assets); R["cash_a"] = s(R.cash / R.assets); R["debt_a"] = s(R.debt / R.assets)
    R["sh_yoy"] = s(R.sh / R.sh0.where(R.sh0 > 0) - 1).clip(-0.5, 1); R["rd_rev"] = s(R.rd_ttm / R.rev_ttm.where(R.rev_ttm > 0)).clip(0, 2)
    R["fcf"] = R.cfo_ttm - R.capex_ttm.fillna(0)
    r = R.iloc[-1]; out = {k: (float(r[k]) if pd.notna(r[k]) else np.nan) for k in G2 if k in R}
    stale = (pd.Timestamp(today) - r.filed).days
    mcap = r.sh * split * price if (pd.notna(r.sh) and price and price > 0) else np.nan
    for k, v in (("ep", "ni_ttm"), ("sp", "rev_ttm"), ("bp", "eq"), ("fcfp", "fcf"), ("cashp", "cash"), ("opp", "op_ttm")):
        out[k] = float(np.clip(r[v] / mcap, -3, 5)) if (mcap == mcap and mcap > 0 and pd.notna(r[v])) else np.nan
    out["lmcap"] = float(np.log(mcap)) if (mcap == mcap and mcap > 0) else np.nan
    if any(out.get(k) == out.get(k) and abs(out[k]) >= 4.99 for k in ("fcfp", "cashp", "ep", "sp")):   # share count does not fit the price (several share classes): drop the value ratios
        for k in ("ep", "sp", "bp", "fcfp", "cashp", "opp", "lmcap"): out[k] = np.nan
    if stale > 200: out = {k: np.nan for k in G2}
    out["stale"] = stale; out["mcap"] = mcap; out["filed"] = str(r.filed.date())
    return out

def words(o):
    w = []
    if o.get("rev_yoy") == o.get("rev_yoy"): w.append(("مبيعاتها طالعة %.0f%% عن السنة الماضية" if o["rev_yoy"] >= 0 else "مبيعاتها نازلة %.0f%% عن السنة الماضية") % abs(100 * o["rev_yoy"]))
    if o.get("op_m") == o.get("op_m"): w.append("هامش التشغيل %.0f%%" % (100 * o["op_m"]))
    if o.get("sp") == o.get("sp") and o["sp"] > 0: w.append("سعرها %.1f مرة مبيعاتها" % (1 / o["sp"]))
    if o.get("fcfp") == o.get("fcfp"): w.append("الكاش الحر %.1f%% من قيمتها" % (100 * o["fcfp"]))
    if o.get("sh_yoy") == o.get("sh_yoy") and abs(o["sh_yoy"]) >= 0.01: w.append("عم تشتري أسهمها" if o["sh_yoy"] < 0 else "عم تصدر أسهم جديدة")
    return "، ".join(w[:4])

# "a company worth owning": eight plain checks on the business itself, no price in it. Tested 2016-2026 on index members that
# survived: the strong group fell 30% or more within a year 5.9 times in 100 against 8.6 for the weak group; it did NOT earn more.
# It describes the company; it is not a buy signal and not a gate.
WORTH = [("earns", "ما بتربح"), ("cash", "شغلها ما بيجيب كاش"), ("margin", "هامشها ضعيف"), ("ret", "عائدها على راس المال ضعيف"),
         ("grows", "مبيعاتها مش عم تكبر"), ("holds", "هامشها عم ينزل"), ("debt", "دينها تقيل"), ("nodilute", "عم تصدر أسهم جديدة")]
def worth(o):
    g = lambda k: o.get(k) if o.get(k) == o.get(k) else None
    ni_m, cfo, op_m, roe, roa, rev, dm, dn, debt, sh = (g(k) for k in ("ni_m", "cfo_a", "op_m", "roe", "roa", "rev_yoy", "op_m_chg", "ni_chg", "debt_a", "sh_yoy"))
    c = {"earns": ni_m is not None and ni_m > 0, "cash": cfo is not None and cfo > 0,
         "margin": (op_m is not None and op_m >= 0.10) or (op_m is None and ni_m is not None and ni_m >= 0.08),
         "ret": (roe is not None and roe >= 0.10) or (roa is not None and roa >= 0.05),
         "grows": rev is not None and rev > 0,
         "holds": (dm is not None and dm > -0.03) or (dm is None and dn is not None and dn > -0.2),
         "debt": debt is None or debt <= 0.40, "nodilute": sh is not None and sh <= 0.02}
    return sum(c.values()), "، ".join(ar for k, ar in WORTH if not c[k])

def cik_map():
    mp = {}
    b = get("https://www.sec.gov/files/company_tickers.json")
    if b:
        try:
            for x in json.loads(b).values(): mp.setdefault(x["ticker"].upper().replace("-", "."), int(x["cik_str"]))
        except Exception: pass
    print("ticker list from the regulator:", len(mp))
    try:
        for ln in open(HERE + "/cik.txt"):
            t, c = ln.strip().split(","); mp.setdefault(t, int(c))
    except Exception: pass
    return mp

def main():
    sys.path.insert(0, HERE); import scan
    out_f = HERE + "/out/company.json"; os.makedirs(HERE + "/out", exist_ok=True)
    try: old = json.load(open(out_f))
    except Exception: old = {"made": "2000-01-01", "c": {}}
    today = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    force = len(sys.argv) > 1 and sys.argv[1] == "force"
    has_g = any("g" in v for v in list(old.get("c", {}).values())[:5])
    if not force and has_g and (today - pd.Timestamp(old["made"])).days < 6 and len(old.get("c", {})) > 300: print("company file is fresh"); return
    if os.environ.get("M"): scan.pull()
    ref = pd.read_csv(HERE + "/ref.txt", header=None, names=["ticker", "s", "e"], dtype=str); cur = set(ref[ref.e.isna()].ticker)
    fs = sorted(f for f in glob.glob(DATA + "/daily/*.csv") if os.path.getsize(f) > 1000)[-60:]
    if not fs: print("no price files yet"); return
    px = pd.concat([pd.read_csv(f, header=None, names=["t", "o", "h", "l", "c", "v"], dtype={"t": str}) for f in fs]); px["dv"] = px.c * px.v
    liq = px.groupby("t").dv.median(); lastc = pd.read_csv(fs[-1], header=None, names=["t", "o", "h", "l", "c", "v"], dtype={"t": str}).set_index("t").c
    floor = liq.reindex(list(cur)).quantile(0.05); uni = sorted(set(liq[liq >= floor].index) | (cur & set(liq.index)))
    mp = cik_map(); model = scan.Model(HERE + "/company.b64"); res = {}; t0 = time.time(); miss = 0
    for i, t in enumerate(uni):
        if time.time() - t0 > 5400: print("time budget reached at", i); break
        c = mp.get(t)
        if not c or t not in lastc.index: miss += 1; continue
        b = get("https://data.sec.gov/api/xbrl/companyfacts/CIK%010d.json" % c); time.sleep(0.15)
        if not b: miss += 1; continue
        try:
            T = timeline(json.loads(b).get("facts", {}))
            if T is None or not len(T): miss += 1; continue
            o = readings(T, float(lastc[t]), today)
        except Exception: miss += 1; continue
        if sum(1 for k in G2 if o.get(k) == o.get(k)) < 8: miss += 1; continue
        o["cs"] = float(model.predict(np.array([[o.get(k, np.nan) for k in G2]], dtype=np.float32))[0]); o["w"] = words(o); o["g"], o["gw"] = worth(o); res[t] = o
        if i % 200 == 0: print(i, len(uni), "scored", len(res), flush=True)
    rv = np.sort([o["cs"] for t, o in res.items() if t in cur])
    for t, o in res.items(): o["cq"] = float(np.searchsorted(rv, o["cs"], "right") / max(len(rv), 1))
    keep = {t: {"cs": round(o["cs"], 4), "cq": round(o["cq"], 3), "w": o["w"], "g": int(o["g"]), "gw": o["gw"], "filed": o["filed"]} for t, o in res.items()}
    if len(keep) < 200 and len(old.get("c", {})) >= len(keep): print("too few companies scored (%d); keeping the old file" % len(keep)); return
    json.dump({"made": str(today.date()), "n": len(keep), "c": keep}, open(out_f, "w"), ensure_ascii=False)
    print("companies scored:", len(keep), "no numbers:", miss)

if __name__ == "__main__":
    main()
