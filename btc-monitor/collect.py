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
def market_data(item):
    name,url=item
    try:
        req=urllib.request.Request(url,headers={"User-Agent":"btc-market-monitor/2.0","Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=15) as r: d=json.load(r)
        out={"source":url,"timestamp":datetime.datetime.now(UTC).isoformat()}
        if name=="spot_trades":
            rows=sorted(d,key=lambda x:x["timestamp"])
            if not rows: raise ValueError("empty trades")
            buy=sum(float(x["amount"])*float(x["price"]) for x in rows if x["side"]=="buy")
            sell=sum(float(x["amount"])*float(x["price"]) for x in rows if x["side"]=="sell")
            out.update(count=len(rows),start_ms=rows[0]["timestamp"],end_ms=rows[-1]["timestamp"],buy_eur=buy,sell_eur=sell,delta_eur=buy-sell,buy_share=buy/(buy+sell),note="Sample delta only, not continuous CVD",trades=rows)
        elif name.startswith("candles_"):
            interval=int(name.split("_")[1])
            rows=sorted([[int(x[0])]+[float(v) for v in x[1:6]] for x in d])
            rows=[x for x in rows if x[0]+interval*60000<=int(now.timestamp()*1000)]
            if len(rows)<15: raise ValueError("insufficient candles")
            closes=[x[4] for x in rows]
            changes=[b-a for a,b in zip(closes,closes[1:])]
            gain=sum(max(x,0) for x in changes[:14])/14
            loss=sum(max(-x,0) for x in changes[:14])/14
            for x in changes[14:]:
                gain=(gain*13+max(x,0))/14
                loss=(loss*13+max(-x,0))/14
            vol=sum(x[5] for x in rows)
            out.update(rsi14=100-100/(1+gain/loss) if loss else (100 if gain else 50),vwap_approx_eur=sum((x[2]+x[3]+x[4])/3*x[5] for x in rows)/vol if vol else None,volume_btc=vol,last_close_eur=closes[-1],candles=rows,note="Closed candles only; VWAP approximation over returned window")
        else:
            if isinstance(d,dict) and ("code" in d or d.get("retCode",0)!=0): raise ValueError(str(d))
            out["data"]=d
        return name,out
    except Exception as e: return name,{"error":str(e),"source":url}
base="https://api.bitvavo.com/v2/BTC-EUR/"
market_urls={"spot_trades":base+"trades?limit=1000","candles_1":base+"candles?interval=1m&limit=1440","candles_15":base+"candles?interval=15m&limit=192","candles_60":base+"candles?interval=1h&limit=168","funding": "https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=10","open_interest":"https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT","open_interest_history":"https://fapi.binance.com/futures/data/openInterestHist?symbol=BTCUSDT&period=1h&limit=24","derivatives_bybit":"https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT"}
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool: indicators=dict(pool.map(market_data,market_urls.items()))
snapshot["indicators"]=indicators
snapshot["schema_version"]=2

root=pathlib.Path("btc-monitor/data"); root.mkdir(parents=True,exist_ok=True)
(root/"latest.json").write_text(json.dumps(snapshot,indent=2))
history=root/"history"; history.mkdir(exist_ok=True)
(history/(now.strftime("%Y%m%dT%H%M%SZ")+".json")).write_text(json.dumps(snapshot,separators=(",",":")))
for f in history.glob("*.json"):
    if f.name < (now-datetime.timedelta(days=30)).strftime("%Y%m%dT%H%M%SZ"): f.unlink()
print(json.dumps({k: v.get("error","ok") for k,v in books.items()}))
