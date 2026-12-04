# Trader brain v1 (paper), set from the minute lab (1,179 cases, Dec 2025 to Dec 2026): a stock 8% under its prior close is bought only
# (A) when the market is weak (SPY -1% or worse) after it turns up, or (B) when it opened on the gap in a normal market.
# Stop 4%, otherwise sold at the next open. Never prints keys.
import os,sys,json,time,glob,base64,datetime as D,urllib.request as U,urllib.error
from zoneinfo import ZoneInfo
NY=ZoneInfo("America/New_York");NL=ZoneInfo("Europe/Amsterdam")
E=os.environ.get;F=E("F","");M=E("M","");T=E("T","");N=E("N","")
S="trader/state";os.makedirs(S,exist_ok=True)
# settings (tuned from the lab results)
DROP=0.92;RISK=30.0;MAXPOS=2500.0;GATE=-1.0;STOPP=0.04;NU=80;FRESH=8;TRIAL=True
T0=time.time();BUD=340*60;LAST={}
def now(): return D.datetime.now(NY)
def mins(): n=now();return n.hour*60+n.minute
def get(url,host,gap):
    for a in range(4):
        w=gap-(time.time()-LAST.get(host,0))
        if w>0: time.sleep(w)
        LAST[host]=time.time()
        try:
            r=U.urlopen(U.Request(url,headers={"User-Agent":"trader","Content-Type":"application/json"}),timeout=20)
            return json.loads(r.read() or b"null")
        except urllib.error.HTTPError as e:
            if e.code==429: time.sleep(15);continue
            return None
        except Exception: time.sleep(3)
    return None
def quote(s):
    j=get("https://finnhub.io/api/v1/quote?symbol=%s&token=%s"%(s,F),"f",1.5)
    return j if j and j.get("c") and j.get("pc") else None
def tbars(s):
    j=get("https://api.tiingo.com/iex/%s/prices?startDate=%s&resampleFreq=1min&token=%s"%(s,now().date(),T),"t",1.0)
    out=[]
    for x in j if isinstance(j,list) else []:
        try:
            dt=D.datetime.fromisoformat(x["date"].replace("Z","+00:00")).astimezone(NY)
            if dt.date()==now().date(): out.append((dt.hour*60+dt.minute,x["open"],x["high"],x["low"],x["close"]))
        except Exception: pass
    return out
def confirm(b,L,cur):
    i=next((k for k,x in enumerate(b) if x[3]<=L*1.003),None)
    if i is None: return None
    bk={}
    for k in range(i,len(b)): bk.setdefault(b[k][0]//5,[]).append(k)
    ks=sorted(bk);low=b[i][3]
    for a,c in zip(ks,ks[1:]):
        low=min(low,min(b[k][3] for k in bk[a]))
        if c*5+5>cur: break
        ph=max(b[k][2] for k in bk[a]);ci=bk[c][-1]
        if b[ci][4]>ph:
            low=min(low,min(b[k][3] for k in bk[c]))
            return (c*5+5,b[ci][4],low*0.998)
    return None
def push(title,body,pri="4"):
    if TRIAL: body+="\nتجريبي على الورق، لسا عم نقيس."
    print("ALERT:",body.replace("\n"," | "))
    if not N: return
    h={"Title":"=?UTF-8?B?"+base64.b64encode(title.encode()).decode()+"?=","Priority":pri}
    try: U.urlopen(U.Request("https://ntfy.sh/"+N,data=body.encode(),headers=h),timeout=20)
    except Exception: print("ntfy failed")
def load():
    try: st=json.load(open(S+"/state.json"))
    except Exception: st={}
    if st.get("date")!=str(now().date()): st={"date":str(now().date()),"s":{},"tg":[],"uni":[],"pos":st.get("pos",{})}
    st.setdefault("pos",{})
    return st
def save(st): json.dump(st,open(S+"/state.json","w"))
def universe(st):
    if st["uni"]: return st["uni"]
    try: cs=set(open("data/cs.txt").read().split())
    except Exception: cs=set()
    fs=sorted(glob.glob("data/daily/*.csv"))[-5:];agg={}
    fresh=bool(fs) and (now().date()-D.date.fromisoformat(os.path.basename(fs[-1])[:-4])).days<=5
    days=[]
    if fresh:
        for f in fs:
            d={}
            for ln in open(f):
                p=ln.strip().split(",")
                if len(p)==6: d[p[0]]=[float(v) for v in p[1:]]
            if d: days.append(d)
    else:
        d=now().date();k=0
        while len(days)<3 and k<8:
            d-=D.timedelta(days=1);k+=1
            if d.weekday()>=5: continue
            j=get("https://api.massive.com/v2/aggs/grouped/locale/us/market/stocks/%s?adjusted=true&apiKey=%s"%(d,M),"m",13)
            r=(j or {}).get("results") or []
            if r: days.append({x["T"]:[x["o"],x["h"],x["l"],x["c"],x["v"]] for x in r if "T" in x})
    for d in days:
        for t,(o,h,l,c,v) in d.items():
            if cs and t not in cs: continue
            if not cs and not (t.isalpha() and len(t)<=4): continue
            agg.setdefault(t,[]).append((c*v,(h-l)/c if c else 0,c))
    sel=[(sum(x[1] for x in v)/len(v),t) for t,v in agg.items() if len(v)==len(days) and sum(x[0] for x in v)/len(v)>=150e6 and v[-1][2]>=8]
    st["uni"]=[t for _,t in sorted(sel,reverse=True)[:NU]]
    print("universe:",len(st["uni"]),"from","lab cache" if fresh else "massive");return st["uni"]
def clock():
    n=D.datetime.now(NL);h=n.hour%12 or 12
    return "%d:%02d %s"%(h,n.minute,"الصبح" if n.hour<12 else ("العصر" if n.hour<18 else "المسا"))
def log(st,sym,v,px,why):
    pnl=(px-v["e"])*v["n"]-0.002*px*v["n"]
    open(S+"/trades.csv","a").write("%s,%s,%.2f,%.2f,%d,%.2f,%s\n"%(st["date"],sym,v["e"],px,v["n"],pnl,why))
    return pnl
def enter(st,sym,v,c,spy,why):
    stop=c*(1-STOPP);n=int(min(RISK/(c-stop),MAXPOS/c))
    if n<1: v["st"]="done";v["why"]="size";return
    v["st"]="in";st["pos"][sym]={"e":c,"stop":stop,"n":n,"day":st["date"]}
    push("دخول: "+sym,"%s نازل %.1f%% اليوم. %s\nشرا حوالي %.2f\nالعدد: %d سهم (حوالي %.0f$)\nاقطع إذا نزل تحت %.2f (خسارة حوالي %.0f$)\nإذا ما انقطع: بيع بكرا عالفتح\nالسوق: SPY %+.1f%%\nالساعة %s"%(sym,(c/v["pc"]-1)*100,why,c,n,n*c,stop,(c-stop)*n,spy,clock()),"5")
def manage(st,spy):
    for sym,p in list(st["pos"].items()):
        q=quote(sym)
        if not q: continue
        c=q["c"]
        if p["day"]!=st["date"]:
            px=q.get("o") or c;r=log(st,sym,p,px,"open");del st["pos"][sym]
            push("بيع عالفتح: "+sym,"بيع %s حوالي %.2f\nالنتيجة حوالي %+.0f$\nالساعة %s"%(sym,px,r,clock()),"5")
        elif c<=p["stop"]:
            r=log(st,sym,p,c,"fail");del st["pos"][sym]
            push("خروج: "+sym,"الصفقة فشلت. بيع %s حوالي %.2f\nالخسارة حوالي %.0f$\nالساعة %s"%(sym,c,-r,clock()),"5")
    for sym,v in list(st["s"].items()):
        if v["st"]!="dropped": continue
        m=mins()
        if m>930: v["st"]="done";v["why"]="late";continue
        if v.get("gap") and spy>GATE:
            q=quote(sym);c=q["c"] if q else 0
            if c and m<=585 and q.get("o") and c<=q["o"]*1.01: enter(st,sym,v,c,spy,"فتح على فجوة والسوق عادي.")
            elif m>585: v["st"]="done";v["why"]="gap late"
            continue
        if spy>GATE or m-v.get("chk",0)<5: continue
        st["tg"]=[x for x in st["tg"] if time.time()-x<3600]
        if len(st["tg"])>=45: continue
        st["tg"].append(time.time());v["chk"]=m
        r=confirm(tbars(sym),DROP*v["pc"],m)
        if not r: continue
        cm,px,low=r;q=quote(sym);c=q["c"] if q else 0
        if not c or m-cm>FRESH or c>px*1.01:
            if m-cm>FRESH: v["st"]="done";v["why"]="missed"
            continue
        enter(st,sym,v,c,spy,"السوق واقع والسهم وقف ورجع يطلع.")
def closeday(st,spy):
    if st.get("sum"): return
    st["sum"]=1;tr=[];wk=[]
    try:
        for ln in open(S+"/trades.csv"):
            p=ln.strip().split(",")
            if p[0]==st["date"]: tr.append(float(p[5]))
            if (now().date()-D.date.fromisoformat(p[0])).days<5: wk.append(float(p[5]))
    except Exception: pass
    dr=len(st["s"]);body="نزلوا 8%% اليوم: %d سهم من %d تحت المراقبة.\nمفتوح لبكرا: %d\nصفقات تسكّرت اليوم: %d (ربح %d، خسارة %d)، الصافي %+.0f$"%(dr,len(st["uni"]),len(st["pos"]),len(tr),len([x for x in tr if x>0]),len([x for x in tr if x<=0]),sum(tr))
    if now().weekday()==4: body+="\nحساب الأسبوع: %d صفقة، الصافي %+.0f$"%(len(wk),sum(wk))
    push("حساب اليوم",body,"3")
def session():
    while True:
        n=now();m=mins()
        if n.weekday()<5 and 571<=m<955: break
        if time.time()-T0>BUD: open(S+"/more","w").write("1");print("waiting for the session");return
        time.sleep(30)
    st=load();uni=universe(st);save(st);spy=0.0
    while time.time()-T0<=BUD and mins()<955:
        q=quote("SPY");spy=(q["c"]/q["pc"]-1)*100 if q else spy
        for k,sym in enumerate(uni):
            if sym not in st["s"] and sym not in st["pos"]:
                q=quote(sym)
                if q and q.get("l") and q["l"]<=DROP*q["pc"] and mins()<=930:
                    st["s"][sym]={"st":"dropped","pc":q["pc"],"gap":bool(q.get("o") and q["o"]<=DROP*q["pc"]),"chk":0}
                    print("dropped:",sym)
            if k%20==19: manage(st,spy)
        manage(st,spy);save(st)
    if mins()>=955: closeday(st,spy)
    save(st);open(S+"/more","w").write("1")
def selftest():
    global TRIAL
    q=quote("SPY");print("finnhub:","OK" if q else "NO");b=tbars("SPY");print("tiingo bars today:",len(b))
    TRIAL=False
    return
    push("مثال دخول: XYZ","هيك بيوصلك تنبيه الدخول:\nXYZ نازل -9.3% اليوم ووقف ورجع يطلع.\nشرا حوالي 41.20\nالعدد: 20 سهم (حوالي 824$)\nاقطع إذا نزل تحت 39.70 (خسارة حوالي 30$)\nالسوق: SPY +0.2%\nالساعة "+clock())
    push("مثال خود الربح: XYZ","هيك بيوصلك تنبيه الربح:\nXYZ طلع وبلّش يتعب. بيع حوالي 43.10\nالربح حوالي 36$")
    push("مثال خروج: XYZ","هيك بيوصلك تنبيه الفشل:\nالصفقة فشلت. بيع XYZ حوالي 39.65\nالخسارة حوالي 31$")
if __name__=="__main__":
    if os.path.exists(S+"/more"): os.remove(S+"/more")
    (selftest if (sys.argv[1:] or ["session"])[0]=="selftest" else session)()
