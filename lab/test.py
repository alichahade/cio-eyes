# Lab test on minute data: buy an intraday 8% drop, compare entries and exits. Results in percent after 0.2% costs.
import os,json,gzip,glob,datetime as D
from zoneinfo import ZoneInfo
NY=ZoneInfo("America/New_York");R="data";COST=0.002;POS=2000
def bars(f):
    out=[]
    try:
        with gzip.open(f,"rt") as h:
            for ln in h:
                p=ln.split(",")
                if len(p)<6: continue
                dt=D.datetime.fromtimestamp(int(p[0])/1000,NY);m=dt.hour*60+dt.minute
                if 570<=m<960: out.append((m,float(p[1]),float(p[2]),float(p[3]),float(p[4]),float(p[5])))
    except Exception: pass
    return out
def daily(d):
    out={}
    try:
        for ln in open("%s/daily/%s.csv"%(R,d)):
            p=ln.strip().split(",")
            if len(p)==6: out[p[0]]=tuple(float(v) for v in p[1:])
    except Exception: pass
    return out
def sim(b,i,e,sl,mode,tg=0,blind=False):
    if blind and sl and b[i][3]<=sl: return sl/e-1
    hi=e
    for j in range(i+1,len(b)):
        m,o,h,l,c,v=b[j]
        if sl and l<=sl: return min(sl,o)/e-1
        if mode=="trail":
            if hi>=e*1.02:
                lv=e+0.6*(hi-e)
                if l<=lv: return min(lv,o)/e-1
            hi=max(hi,h)
        elif mode=="tgt" and tg and h>=tg: return max(tg,o)/e-1
    return None
dates=sorted(os.path.basename(f)[:-4] for f in glob.glob(R+"/daily/*.csv") if os.path.getsize(f)>0)
nxt={a:b for a,b in zip(dates,dates[1:])}
rows=[];nev=0;ncand=[];used=set()
for ef in sorted(glob.glob(R+"/events/*.json")):
    d=os.path.basename(ef)[:-5];e=json.load(open(ef));ncand.append(e["ncand"])
    sb=bars("%s/spy/%s.csv.gz"%(R,d));sp=bars("%s/spy/%s.csv.gz"%(R,e["prev"]))
    spc=sp[-1][4] if sp else (sb[0][1] if sb else 0)
    nd=daily(nxt[d]) if d in nxt else {}
    for t,pc in e["picks"].items():
        b=bars("%s/minute/%s_%s.csv.gz"%(R,d,t))
        if len(b)<200: continue
        L=0.92*pc;i=next((k for k,x in enumerate(b) if x[3]<=L),None)
        if i is None or b[i][0]>930: continue
        nev+=1;used.add(d)
        p0=min(L,b[i][1]);typ="gap" if (i==0 and b[0][1]<=L) else "slide"
        m0=b[i][0];tod="am" if m0<690 else ("mid" if m0<840 else "pm")
        s=next((x[4] for x in reversed(sb) if x[0]<=m0),0)
        spy=(s/spc-1)*100 if s and spc else 0.0
        last=b[-1][4];no=nd.get(t,(0,))[0]
        ents=[("blind",i,p0,None,True)]
        bk={}
        for k in range(i,len(b)): bk.setdefault(b[k][0]//5,[]).append(k)
        ks=sorted(bk);low=b[i][3]
        for a,c in zip(ks,ks[1:]):
            low=min(low,min(b[k][3] for k in bk[a]))
            ph=max(b[k][2] for k in bk[a]);ci=bk[c][-1]
            if b[ci][0]>930: break
            if b[ci][4]>ph:
                low=min(low,min(b[k][3] for k in bk[c]))
                ents.append(("confirm",ci,b[ci][4],low*0.998,False));break
        for en,ei,ep,lowsl,bl in ents:
            stops=[("none",0),("1.5",ep*0.985),("2.5",ep*0.975),("4",ep*0.96)]
            if lowsl: stops.append(("low",lowsl))
            for sn,sl in stops:
                for mode in ("close","trail","tgt","night"):
                    if mode=="tgt" and not sl: continue
                    if mode=="night" and not no: continue
                    tg=ep+3*(ep-sl) if sl else 0
                    r=sim(b,ei,ep,sl,"close" if mode=="night" else mode,tg,bl)
                    if r is None: r=(no if mode=="night" else last)/ep-1
                    rows.append((en,sn,mode,(r-COST)*100,spy,typ,tod))
def st(v):
    n=len(v)
    if not n: return None
    w=[x for x in v if x>0];l=[x for x in v if x<=0]
    aw=sum(w)/len(w) if w else 0;al=sum(l)/len(l) if l else 0
    return (n,100*len(w)/n,sum(v)/n,aw,al,(aw/-al) if al else 0,(sum(w)/-sum(l)) if l and sum(l) else 0)
def table(title,sel,minn=20,top=40):
    g={}
    for r in rows:
        if sel(r): g.setdefault(r[:3],[]).append(r[3])
    out=[(k,st(v)) for k,v in g.items() if len(v)>=minn]
    out.sort(key=lambda x:-x[1][2])
    print("\n== %s =="%title);print("entry   stop mode     n  win%   avg%   avgW   avgL  W/L   PF  $/trade")
    for k,s in out[:top]: print("%-7s %-4s %-6s %4d %5.1f %6.2f %6.2f %6.2f %4.1f %4.2f %7.0f"%(k[0],k[1],k[2],s[0],s[1],s[2],s[3],s[4],s[5],s[6],s[2]*POS/100))
    return out
print("LAB days with events used: %d | first %s last %s | events tested: %d | avg candidates per day in market: %.1f"%(len(used),min(used) if used else "-",max(used) if used else "-",nev,sum(ncand)/max(1,len(ncand))))
table("ALL",lambda r:True)
ok=table("MARKET OK (SPY above -1% at entry)",lambda r:r[4]>-1)
table("MARKET WEAK (SPY -1% or worse at entry)",lambda r:r[4]<=-1)
for name,idx,vals in (("TYPE",5,("gap","slide")),("TIME",6,("am","mid","pm"))):
    for v in vals: table("MARKET OK + %s=%s"%(name,v),lambda r,idx=idx,v=v:r[4]>-1 and r[idx]==v,top=8)
