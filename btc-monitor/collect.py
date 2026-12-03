import json, urllib.request, datetime, pathlib, collections, concurrent.futures
UTC=datetime.timezone.utc
now=datetime.datetime.now(UTC)
urls={"bitvavo":"https://api.bitvavo.com/v2/BTC-EUR/book?depth=1000","kraken":"https://api.kraken.com/0/public/Depth?pair=XBTEUR&count=500","coinbase":"https://api.exchange.coinbase.com/products/BTC-EUR/book?level=2","bitstamp":"https://www.bitstamp.net/api/v2/order_book/btceur/"}
def collect(item):
    name,url=item
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"btc-market-monitor/1.0","Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=20) as r: d=json.load(r)
        if name=="kraken": d=next(iter(d["result"].values()))
        out={"source":url,"timestamp":datetime.datetime.now(UTC).isoformat()}
        for side in ("bids","asks"):
            levels=[(float(x[0]),float(x[1])) for x in d[side] if float(x[0])>0 and float(x[1])>0]
            if not levels: raise ValueError("empty book")
            buckets=collections.defaultdict(float)
            for p,q in levels: buckets[int(p//250)*250]+=p*q
            out[side]={"levels":len(levels),"min_eur":min(p for p,q in levels),"max_eur":max(p for p,q in levels),"top_levels":[{"price_eur":p,"btc":q,"eur":round(p*q,2)} for p,q in sorted(levels,key=lambda x:x[0]*x[1],reverse=True)[:30]],"buckets_250_eur":[{"from_eur":p,"eur":round(v,2)} for p,v in sorted(buckets.items())]}
        return name,out
    except Exception as e: return name,{"error":str(e),"source":url}
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool: books=dict(pool.map(collect,urls.items()))
snapshot={"timestamp":now.isoformat(),"books":books,"note":"Visible resting orders only; missing depth is unknown, not zero. Orders may be cancelled."}
root=pathlib.Path("btc-monitor/data"); root.mkdir(parents=True,exist_ok=True)
(root/"latest.json").write_text(json.dumps(snapshot,indent=2))
history=root/"history"; history.mkdir(exist_ok=True)
(history/(now.strftime("%Y%m%dT%H%M%SZ")+".json")).write_text(json.dumps(snapshot,separators=(",",":")))
for f in history.glob("*.json"):
    if f.name < (now-datetime.timedelta(days=30)).strftime("%Y%m%dT%H%M%SZ"): f.unlink()
print(json.dumps({k: v.get("error","ok") for k,v in books.items()}))
