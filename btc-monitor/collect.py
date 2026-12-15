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
            if name=="kraken_futures":
                d=[x for x in d["tickers"] if x.get("symbol","").lower() in ("pi_xbtusd","pf_xbtusd","pf_btcusd")]
                if not d: raise ValueError("BTC perpetual not found")
            if isinstance(d,dict) and d.get("error"): raise ValueError(str(d["error"]))
            out["data"]=d
        return name,out
    except Exception as e: return name,{"error":str(e),"source":url}
base="https://api.bitvavo.com/v2/BTC-EUR/"
market_urls={"spot_trades":base+"trades?limit=1000","candles_1":base+"candles?interval=1m&limit=1440","candles_15":base+"candles?interval=15m&limit=192","candles_60":base+"candles?interval=1h&limit=300","funding": "https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=10","open_interest":"https://fapi.binance.com/fapi/v1/openInterest?symbol=BTCUSDT","open_interest_history":"https://fapi.binance.com/futures/data/openInterestHist?symbol=BTCUSDT&period=1h&limit=24","derivatives_bybit":"https://api.bybit.com/v5/market/tickers?category=linear&symbol=BTCUSDT"}
market_urls.update({"onchain_mempool":"https://mempool.space/api/mempool","onchain_fees":"https://mempool.space/api/v1/fees/recommended","kraken_futures":"https://futures.kraken.com/derivatives/api/v3/tickers","deribit_volatility":"https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&resolution=3600&start_timestamp="+str(int((now-datetime.timedelta(days=2)).timestamp()*1000))+"&end_timestamp="+str(int(now.timestamp()*1000)),"fear_greed":"https://api.alternative.me/fng/?limit=7"})
for key in ("funding","open_interest","open_interest_history","derivatives_bybit"): market_urls.pop(key,None)
with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool: indicators=dict(pool.map(market_data,market_urls.items()))
snapshot["indicators"]=indicators
snapshot["schema_version"]=3
for key,v in indicators.items():
    rows=v.get("candles",[])
    if not rows: continue
    closes=[r[4] for r in rows]
    tr=[max(b[2]-b[3],abs(b[2]-a[4]),abs(b[3]-a[4])) for a,b in zip(rows,rows[1:])]
    atr=sum(tr[:14])/14
    for x in tr[14:]: atr=(atr*13+x)/14
    v["atr14_eur"]=atr
    v["atr14_pct"]=100*atr/closes[-1]
    for n in (20,50,200):
        if len(closes)>=n:
            ema=sum(closes[:n])/n
            for x in closes[n:]: ema+=(x-ema)*2/(n+1)
            v["ema"+str(n)+"_eur"]=ema
    v["volume_ratio_last_vs_previous20"]=rows[-1][5]/(sum(r[5] for r in rows[-21:-1])/20) if len(rows)>=21 and sum(r[5] for r in rows[-21:-1]) else None
    v["recent_high_eur"]=max(r[2] for r in rows[-20:])
    v["recent_low_eur"]=min(r[3] for r in rows[-20:])
    profile=collections.defaultdict(float)
    for r in rows: profile[int(((r[2]+r[3]+r[4])/3)//250)*250]+=r[5]
    v["approx_volume_profile_btc"]=[{"from_eur":p,"btc":q} for p,q in sorted(profile.items(),key=lambda x:-x[1])[:20]]
    v["profile_note"]="Approximation using candle typical price, not trade-level volume profile"
for name,b in books.items():
    if "error" in b: continue
    bid=b["bids"]["max_eur"]; ask=b["asks"]["min_eur"]; mid=(bid+ask)/2
    b["spread_eur"]=ask-bid
    b["spread_bps"]=10000*(ask-bid)/mid
    # Only complete buckets inside symmetric windows; coverage may be incomplete.
    b["nearby_depth"]={}
    for pct in (1,2):
        lo=mid*(1-pct/100); hi=mid*(1+pct/100)
        bv=sum(x["eur"] for x in b["bids"]["buckets_250_eur"] if x["from_eur"]>=lo)
        av=sum(x["eur"] for x in b["asks"]["buckets_250_eur"] if x["from_eur"]+250<=hi)
        b["nearby_depth"][str(pct)]={"bid_eur":bv,"ask_eur":av,"coverage":b["bids"]["min_eur"]<=lo and b["asks"]["max_eur"]>=hi,"note":"Whole buckets only; boundary buckets excluded"}
previous=pathlib.Path("btc-monitor/data/latest.json")
if previous.exists():
    try:
        old=json.loads(previous.read_text())
        snapshot["book_comparison"]={"previous_timestamp":old["timestamp"],"changes":{}}
        for name,b in books.items():
            prior=old.get("books",{}).get(name,{})
            if "error" in b or "bids" not in prior: continue
            changes={}
            for side in ("bids","asks"):
                a={x["from_eur"]:x["eur"] for x in prior[side]["buckets_250_eur"]}
                z={x["from_eur"]:x["eur"] for x in b[side]["buckets_250_eur"]}
                common=[p for p in a.keys()|z.keys() if p>=max(prior[side]["min_eur"],b[side]["min_eur"]) and p+250<=min(prior[side]["max_eur"],b[side]["max_eur"])]
                changes[side]=sorted([{"from_eur":p,"change_eur":round(z.get(p,0)-a.get(p,0),2)} for p in common],key=lambda x:-abs(x["change_eur"]))[:15]
            snapshot["book_comparison"]["changes"][name]=changes
    except Exception as e: snapshot["comparison_error"]=str(e)
snapshot["quality"]={"books_ok":sum("error" not in b for b in books.values()),"indicators_ok":sum("error" not in v for v in indicators.values()),"indicator_errors":{k:v["error"] for k,v in indicators.items() if "error" in v},"note":"Snapshots do not establish continuous CVD, actual liquidations or order execution."}


# Experimental spot-only decision support; no execution or account access.
def decision(min_checks=6, experimental_variant=False):
    b=books.get("bitvavo",{})
    m=indicators.get("candles_15",{})
    h=indicators.get("candles_60",{})
    t=indicators.get("spot_trades",{})
    result={"status":"WAIT","experimental":True,"valid_until":(now+datetime.timedelta(minutes=15)).isoformat(),"fee_per_side_assumption":0.0025,"slippage_per_side_assumption":0.001,"reasons":[]}
    if any("error" in x or not x for x in (b,m,h,t)) or snapshot["quality"]["books_ok"]<3:
        result["reasons"].append("Missing required market data"); return result
    rows=m["candles"]; hourly=h["candles"]; price=b["asks"]["min_eur"]; atr=m["atr14_eur"]
    if now.timestamp()*1000-t["end_ms"]>120000 or now.timestamp()*1000-(rows[-1][0]+900000)>1200000:
        result["reasons"].append("Stale trades or candles"); return result
    if atr<=0: return result
    supports=[]; resistances=[]
    for series in (rows[-100:],hourly[-120:]):
        for i in range(2,len(series)-2):
            window=series[i-2:i+3]
            if series[i][3]==min(r[3] for r in window): supports.append(series[i][3])
            if series[i][2]==max(r[2] for r in window): resistances.append(series[i][2])
    result["support_eur"]=sorted(set(x for x in supports if x<price),reverse=True)[:8]
    result["resistance_eur"]=sorted(set(x for x in resistances if x>price))[:8]
    checks={"hourly_trend":h["last_close_eur"]>h.get("ema20_eur",float("inf")),"15m_recovery":rows[-1][4]>m.get("ema20_eur",float("inf")) and rows[-1][4]>rows[-2][4],"spot_buy_flow":t["buy_share"]>=0.55,"volume_confirmation":(m.get("volume_ratio_last_vs_previous20") or 0)>=1.0,"spread_ok":b["spread_bps"]<=10,"depth_ok":b["nearby_depth"]["1"]["coverage"] and b["nearby_depth"]["1"]["bid_eur"]>=b["nearby_depth"]["1"]["ask_eur"]}
    result["checks"]=checks
    result["reasons"]=[k for k,v in checks.items() if not v]
    if sum(bool(v) for v in checks.values())<min_checks or not checks['spread_ok'] or (experimental_variant and not any(checks[k] for k in ('hourly_trend','15m_recovery','spot_buy_flow'))): return result
    if not experimental_variant and (not result["support_eur"] or not result["resistance_eur"]): result["reasons"].append("No confirmed pivot levels"); return result
    import math
    entry=math.floor(price)
    stop=math.floor(entry-1.5*atr) if experimental_variant else math.floor(min(result["support_eur"][0]-0.25*atr,entry-1.5*atr))
    target=math.ceil(entry*(1+0.0035)/(1-0.0035)*(1+2*(1-stop*(1-0.0035)/(entry*(1+0.0035))))) if experimental_variant else math.floor(result["resistance_eur"][0]-0.15*atr)
    cost=0.0035
    risk=1-stop*(1-cost)/(entry*(1+cost))
    reward=target*(1-cost)/(entry*(1+cost))-1
    if stop<=0 or risk<=0 or reward/risk<2: result["reasons"].append("Nearest resistance offers less than 2:1 net reward/risk"); return result
    result.update(status="PAPER_CANDIDATE",entry_limit_eur=entry,stop_trigger_eur=stop,target_limit_eur=target,net_reward_risk=round(reward/risk,3),net_gain_pct=round(reward*100,3),estimated_loss_pct=round(risk*100,3),max_holding_hours=120,entry_expiry_minutes=15)
    return result
try: snapshot["decision"]=decision()
except Exception as e: snapshot["decision"]={"status":"WAIT","error":str(e)}
snapshot["schema_version"]=4
# Store compact historical summaries, not repeated raw candles or trades.

# Paper ledger and gap-aware sampled trade flow.
def extensions():
    old=json.loads(previous.read_text()) if previous.exists() else {}
    t=indicators.get("spot_trades",{})
    rows=t.get("trades",[])
    prior=old.get("flow_history",{})
    if rows:
        last=prior.get("last_ms",0)
        overlap=bool(last and rows[0]["timestamp"]<last)
        fresh=[r for r in rows if r["timestamp"]>last] if overlap else rows
        delta=sum(float(r["amount"])*float(r["price"])*(1 if r["side"]=="buy" else -1) for r in fresh)
        snapshot["flow_history"]={"last_ms":rows[-1]["timestamp"],"segment_delta_eur":delta+(prior.get("segment_delta_eur",0) if overlap else 0),"gap_count":prior.get("gap_count",0)+int(bool(last and not overlap)),"overlap":overlap,"note":"Sampled CVD resets on gaps; equal timestamp boundary may omit trades"}
    snapshot["paper_ledger"]=advance_ledger(old.get("paper_ledger"),snapshot["decision"])
    snapshot["paper_variants"]={}
    for name,n in (("balanced",5),("experimental",4)):
        d=decision(n,True)
        snapshot["paper_variants"][name]={"decision":d,"ledger":advance_ledger(old.get("paper_variants",{}).get(name,{}).get("ledger"),d)}

def advance_ledger(prior,d):
    ledger=prior or {"initial_eur":100,"cash_eur":100,"closed":[],"active":None}
    candles=indicators.get("candles_1",{}).get("candles",[])
    active=ledger.get("active")
    cost=0.0035
    if active and candles:
        eligible=[r for r in candles if r[0]>=active["cursor_ms"]]
        if eligible and eligible[0][0]>active["cursor_ms"]:
            active["data_gap"]=True
        if not active.get("data_gap"):
            for r in eligible:
                ts,o,hi,lo,cl,vol=r
                if ts!=active["cursor_ms"]:
                    active["data_gap"]=True; break
                active["cursor_ms"]=ts+60000
                if active["state"]=="pending":
                    if ts>=active["expiry_ms"]:
                        ledger["active"]=None; break
                    if lo<active["entry_limit_eur"]:
                        active["state"]="open"; active["filled_ms"]=ts
                    else: continue
                stop=active["stop_trigger_eur"]; target=active["target_limit_eur"]
                exit_price=None; reason=None
                if lo<=stop: exit_price=min(o,stop); reason="stop"
                elif hi>target and ts>active["filled_ms"]: exit_price=target; reason="target"
                elif ts>=active["filled_ms"]+120*3600000: exit_price=o; reason="timeout"
                if exit_price is not None:
                    pnl=active["budget_eur"]*(exit_price*(1-cost)/(active["entry_limit_eur"]*(1+cost))-1)
                    ledger["cash_eur"]+=pnl
                    ledger["closed"].append(dict(active,exit_eur=exit_price,pnl_eur=pnl,reason=reason,exit_ms=ts))
                    ledger["active"]=None; break
    if not ledger.get("active") and d.get("status")=="PAPER_CANDIDATE" and ledger["cash_eur"]>0:
        start=(int(now.timestamp()*1000)//60000+1)*60000
        ledger["active"]=dict(d,state="pending",cursor_ms=start,expiry_ms=start+15*60000,budget_eur=ledger["cash_eur"])
    pnls=[x["pnl_eur"] for x in ledger["closed"]]
    wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    equity=peak=ledger["initial_eur"]; dd=0
    for pnl in pnls:
        equity+=pnl; peak=max(peak,equity); dd=max(dd,(peak-equity)/peak)
    ledger["stats"]={"closed":len(pnls),"wins":len(wins),"net_pnl_eur":ledger["cash_eur"]-ledger["initial_eur"],"winrate":len(wins)/len(pnls) if pnls else None,"avg_win_eur":sum(wins)/len(wins) if wins else None,"avg_loss_eur":sum(losses)/len(losses) if losses else None,"closed_equity_drawdown_pct":dd*100,"estimated_cost_eur":sum(x["budget_eur"]*cost/(1+cost)*(1+x["exit_eur"]/x["entry_limit_eur"]) for x in ledger["closed"])}
    ledger["note"]="New automated test series, excludes earlier manual exercise. Candle simulation, stop first on ambiguity, strict limit touch, no real orders; gaps freeze active trade."
    return ledger
snapshot["validation"]={"status":"forward_test","note":"Full historical strategy cannot be reconstructed from candles without historical order books and trade flow. No claimed backtest performance."}
try: extensions()
except Exception as e: snapshot["extension_error"]=str(e)
snapshot["schema_version"]=6

root=pathlib.Path("btc-monitor/data"); root.mkdir(parents=True,exist_ok=True)
(root/"latest.json").write_text(json.dumps(snapshot,indent=2))
history=root/"history"; history.mkdir(exist_ok=True)
(history/(now.strftime("%Y%m%dT%H%M%SZ")+".json")).write_text(json.dumps({"timestamp":snapshot["timestamp"],"decision":snapshot["decision"],"quality":snapshot["quality"],"paper_ledger":snapshot.get("paper_ledger"),"paper_variants":snapshot.get("paper_variants"),"indicators":{k:{a:b for a,b in v.items() if a not in ("candles","trades","data","approx_volume_profile_btc")} for k,v in indicators.items()}},separators=(",",":")))
for f in history.glob("*.json"):
    if f.name < (now-datetime.timedelta(days=30)).strftime("%Y%m%dT%H%M%SZ"): f.unlink()
print(json.dumps({k: v.get("error","ok") for k,v in books.items()}))
