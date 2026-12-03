# Lab data pull: intraday-drop events (stock trades 8% under prior close) + minute bars. Never prints keys or URLs.
import os,sys,json,time,gzip,random,datetime as D,urllib.request as U,urllib.error
from zoneinfo import ZoneInfo
NY=ZoneInfo("America/New_York")
K=os.environ.get("M","");B="https://api.massive.com";R="data";T0=time.time()
BUD=int(os.environ.get("BUDGET","3000"));DAYS=int(os.environ.get("DAYS","252"));PER=5
for s in ("daily","events","minute","spy"): os.makedirs(R+"/"+s,exist_ok=True)
MORE=R+"/more"
if os.path.exists(MORE): os.remove(MORE)
last=[0.0];calls=[0]
def g(path):
    url=(path if path.startswith("http") else B+path)
    url+=("&" if "?" in url else "?")+"apiKey="+K
    for a in range(6):
        w=12.6-(time.time()-last[0])
        if w>0: time.sleep(w)
        last[0]=time.time();calls[0]+=1
        try:
            r=U.urlopen(U.Request(url,headers={"User-Agent":"lab"}),timeout=40)
            return r.status,json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code==429: time.sleep(30);continue
            return e.code,None
        except Exception:
            time.sleep(5)
    return 0,None
def left(): return BUD-(time.time()-T0)
def stop(msg):
    print(msg);open(MORE,"w").write("1");sys.exit(0)
def fail(msg):
    print("STOP:",msg);sys.exit(0)
# 1) common stocks list
CSF=R+"/cs.txt"
if not os.path.exists(CSF):
    cs=[];p="/v3/reference/tickers?type=CS&market=stocks&active=true&limit=1000"
    while p:
        s,j=g(p)
        if s!=200 or not j: fail("tickers list status %s"%s)
        cs+=[x["ticker"] for x in j.get("results",[])];p=j.get("next_url")
    open(CSF,"w").write("\n".join(cs));print("common stocks:",len(cs))
CS=set(open(CSF).read().split())
def day(d):
    f="%s/daily/%s.csv"%(R,d)
    if not os.path.exists(f):
        if left()<60: stop("budget")
        s,j=g("/v2/aggs/grouped/locale/us/market/stocks/%s?adjusted=true"%d)
        if s!=200 or j is None: fail("grouped daily %s status %s"%(d,s))
        rows=[x for x in (j.get("results") or []) if x.get("T") in CS and x.get("c",0)>=4]
        open(f,"w").write("\n".join("%s,%s,%s,%s,%s,%s"%(x["T"],x["o"],x["h"],x["l"],x["c"],x["v"]) for x in rows))
    out={}
    for ln in open(f):
        p=ln.strip().split(",")
        if len(p)==6: out[p[0]]=tuple(float(v) for v in p[1:])
    return out
def wk(d):
    while d.weekday()>=5: d-=D.timedelta(days=1)
    return d
def spy(d):
    f="%s/spy/%s.csv.gz"%(R,d)
    if os.path.exists(f): return
    if left()<60: stop("budget")
    a=d-D.timedelta(days=70)
    s,j=g("/v2/aggs/ticker/SPY/range/1/minute/%s/%s?adjusted=true&sort=desc&limit=50000"%(a,d))
    if s!=200 or not j or not j.get("results"): print("spy",d,"status",s);return
    by={}
    for x in j["results"]:
        k=D.datetime.fromtimestamp(x["t"]/1000,NY).date()
        by.setdefault(k,[]).append(x)
    ks=sorted(by)
    for k in ks[1:] if len(ks)>1 else ks:
        ff="%s/spy/%s.csv.gz"%(R,k)
        if os.path.exists(ff): continue
        with gzip.open(ff,"wt") as h:
            for x in sorted(by[k],key=lambda x:x["t"]): h.write("%d,%s,%s,%s,%s,%s\n"%(x["t"],x["o"],x["h"],x["l"],x["c"],x["v"]))
d=wk(D.datetime.now(NY).date()-D.timedelta(days=1));n=0;ev=0
while n<DAYS:
    cur=day(d)
    if not cur: d=wk(d-D.timedelta(days=1));continue
    p=wk(d-D.timedelta(days=1));prev=day(p);k=0
    while not prev and k<6: p=wk(p-D.timedelta(days=1));prev=day(p);k+=1
    ef="%s/events/%s.json"%(R,d)
    if not os.path.exists(ef):
        c=sorted(t for t in cur if t in prev and prev[t][3]>=5 and prev[t][3]*prev[t][4]>=30e6 and cur[t][2]<=0.92*prev[t][3])
        random.Random(d.toordinal()).shuffle(c)
        json.dump({"prev":str(p),"ncand":len(c),"picks":{t:prev[t][3] for t in c[:PER]}},open(ef,"w"))
    e=json.load(open(ef))
    for t in e["picks"]:
        f="%s/minute/%s_%s.csv.gz"%(R,d,t)
        if os.path.exists(f): continue
        if left()<60: stop("budget")
        s,j=g("/v2/aggs/ticker/%s/range/1/minute/%s/%s?adjusted=true&sort=asc&limit=50000"%(t,d,d))
        if s!=200 or j is None: print("minute",d,t,"status",s);continue
        with gzip.open(f,"wt") as h:
            for x in j.get("results") or []: h.write("%d,%s,%s,%s,%s,%s\n"%(x["t"],x["o"],x["h"],x["l"],x["c"],x["v"]))
        ev+=1
    spy(d);spy(p)
    n+=1;d=p
print("pull complete: days",n,"calls",calls[0])
