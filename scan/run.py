# Runner for the nightly scan: robust macro download with fall-backs, and a scope guard
# (stocks outside the tested sample are kept only when their daily swing is inside the range seen in it).
import os, sys, io, time, subprocess, urllib.request as U
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import numpy as np, pandas as pd, scan
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36", "Accept": "text/csv,*/*"}

def grab(url):
    try:
        return U.urlopen(U.Request(url, headers=UA), timeout=int(os.environ.get("TMO","30"))).read().decode("utf-8", "ignore"), "ok"
    except Exception as e:
        why = "%s %s" % (type(e).__name__, getattr(e, "code", ""))
    try:
        r = subprocess.run(["curl", "-sL", "--max-time", os.environ.get("TMO","40"), "-A", UA["User-Agent"], url], capture_output=True, timeout=60)
        t = r.stdout.decode("utf-8", "ignore")
        if len(t) > 500: return t, "curl"
        why += " | curl %d bytes" % len(t)
    except Exception as e:
        why += " | curl %s" % type(e).__name__
    return None, why

def ser(txt, dcol=0, vcol=1):
    x = pd.read_csv(io.StringIO(txt)); d = pd.to_datetime(x.iloc[:, dcol], errors="coerce"); v = pd.to_numeric(x.iloc[:, vcol], errors="coerce")
    s = pd.Series(v.values, index=d).dropna(); return s[s.index.notna()].sort_index()

def fred(cache=None):
    cache = cache or scan.DATA + "/fred"; os.makedirs(cache, exist_ok=True); out = {}
    start = str(pd.Timestamp.now().normalize().date() - pd.Timedelta(days=900))
    for s in scan.FRED:
        f = "%s/%s.csv" % (cache, s); got = None
        txt, how = grab("https://fred.stlouisfed.org/graph/fredgraph.csv?id=%s&cosd=%s" % (s, start))
        if txt and txt.count("\n") > 100:
            try: got = ser(txt)
            except Exception: got = None
        if got is None or len(got) < 100:
            print("macro", s, "main source failed:", how)
            try:
                if s == "VIXCLS":
                    t2, h2 = grab("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"); got = ser(t2, 0, 4) if t2 else None
                elif s in ("DGS10", "DGS2"):
                    parts = []
                    for y in (pd.Timestamp.now().year - 2, pd.Timestamp.now().year - 1, pd.Timestamp.now().year):
                        t2, h2 = grab("https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/%d/all?type=daily_treasury_yield_curve&field_tdr_date_value=%d&page&_format=csv" % (y, y))
                        if t2:
                            x = pd.read_csv(io.StringIO(t2)); col = "10 Yr" if s == "DGS10" else "2 Yr"
                            parts.append(pd.Series(pd.to_numeric(x[col], errors="coerce").values, index=pd.to_datetime(x["Date"], errors="coerce")))
                    got = pd.concat(parts).dropna().sort_index() if parts else None
                if got is not None and len(got) > 100: print("macro", s, "from the second source, rows", len(got))
            except Exception as e:
                print("macro", s, "second source failed:", type(e).__name__); got = None
        if got is not None and len(got) > 100 and "seed" not in str(how):
            got.rename("v").rename_axis("date").to_csv(f)
        else:
            try: got = ser(open(f).read()); print("macro", s, "from the saved copy, last", got.index.max().date())
            except Exception:
                try:
                    x = pd.read_csv(HERE + "/fred_seed.csv"); got = pd.Series(pd.to_numeric(x[s], errors="coerce").values, index=pd.to_datetime(x["date"])).dropna()
                    print("macro", s, "from the seed file, last", got.index.max().date())
                except Exception: got = pd.Series(dtype=float); print("macro series missing:", s)
        out[s] = got
    return out
scan.fred = fred

_snap = scan.snapshot
def snapshot(df, mk, ref, date):
    x = _snap(df, mk, ref, date)
    if len(x) and x.isref.any():
        lim = x.loc[x.isref, "vol20"].quantile(0.95); n0 = len(x)
        x = x[x.isref | (x.vol20 <= lim)].reset_index(drop=True)
        print("scope: kept %d of %d (outside-sample stocks only when their daily swing is inside the tested range, up to %.1f%%)" % (len(x), n0, 100 * lim))
    return x
scan.snapshot = snapshot

# a one-day fall of half the price or more (or a one-day jump to double or more) is almost always a break in the price record
# (a company splitting in two, a restructuring) and not a fall the model was tested on: such a stock is not scored.
BAD = set()
_feat = scan.features
def features(df, ref, fr):
    d, mk = _feat(df, ref, fr)
    try:
        m = d.groupby("ticker").r1.min(); BAD.update(m[m <= -0.5].index)
        # a one-day jump to double or more is the same kind of break in the other direction
        # (a ticker symbol handed to another company, a reverse split not adjusted): not scored either.
        mx = d.groupby("ticker").r1.max(); BAD.update(mx[mx >= 1.0].index)
        print("price-record breaks set aside:", len(BAD))
    except Exception: pass
    return d, mk
scan.features = features
_snap2 = scan.snapshot
def snapshot2(df, mk, ref, date):
    x = _snap2(df, mk, ref, date)
    return x[~x.ticker.isin(BAD)].reset_index(drop=True) if len(x) else x
scan.snapshot = snapshot2
_save = scan.book_save
def book_save(bk):
    out = [p["t"] for p in bk.get("pending", []) if p["t"] in BAD]
    if out: print("removed from the paper book before entry (price-record break):", out)
    bk["pending"] = [p for p in bk.get("pending", []) if p["t"] not in BAD]
    gone = [p["t"] for p in bk.get("open", []) if p["t"] in BAD]
    if gone: print("removed from the paper book, entry cancelled (price-record break):", gone)
    bk["open"] = [p for p in bk.get("open", []) if p["t"] not in BAD]
    _save(bk)
scan.book_save = book_save

_main = scan.main
def main():
    # the model must not run blind: if the macro readings are missing, say so and stop before any alert
    fr = fred(); miss = [s for s in scan.FRED if not len(fr.get(s, []))]
    if miss:
        print("STOP: macro readings missing:", miss); scan.push("مسح الخلية: ما اشتغل اليوم", "قراءات السوق العامة ما انسحبت (%d من 7)، فما طلّعت أسهم حتى ما يكون الحكم ناقص." % len(miss), "2"); return
    scan.fred = lambda cache=None: fr
    _main()
    worth_note()

def worth_note():
    # add the "company worth owning" reading (8 checks on the business, from company.py) to every candidate of today's file.
    # It describes the company for the judge; it is not a gate and not a buy signal.
    import json, os
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        comp = json.load(open(here + "/out/company.json")).get("c", {}); f = here + "/out/latest.json"; d = json.load(open(f)); n = 0
        for k in ("new", "top", "watch"):
            for r in d.get(k, []) if isinstance(d.get(k), list) else []:
                c = comp.get(r.get("t"))
                if c and "g" in c:
                    r["worth"] = c["g"]; n += 1
                    r["worth_ar"] = ("شركة قوية: نجحت بكل الفحوص الـ 8" if c["g"] == 8 else "نجحت بـ %d من 8 فحوص؛ الضعيف: %s" % (c["g"], c.get("gw", "")))
                elif isinstance(r, dict): r["worth_ar"] = "ما في قراءة لشغل الشركة: لازم تنقرا باليد"
        json.dump(d, open(f, "w"), ensure_ascii=False); print("worth reading added to", n, "candidates")
    except Exception as e: print("worth note skipped:", e)
if __name__ == "__main__":
    main()
