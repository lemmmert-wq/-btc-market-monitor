import json, urllib.request, datetime, pathlib, collections, concurrent.futures
import sys
# Paper-only simulation, version 7. No private API, account or order endpoints.
import copy, math, time
MINUTE = 60000
QUARTER = 15 * MINUTE
COST = 0.0035

def new_ledger():
    return {"initial_eur":100, "cash_eur":100, "closed":[], "active":None,
            "candidates":0, "fills":0, "expired":0, "gap_events":0}

def stats(ledger):
    pnls=[x["pnl_eur"] for x in ledger["closed"]]
    wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    equity=peak=ledger["initial_eur"]; dd=0
    for pnl in pnls:
        equity+=pnl; peak=max(peak,equity); dd=max(dd,(peak-equity)/peak)
    costs=sum(x["budget_eur"]*COST/(1+COST)*(1+x["exit_eur"]/x["entry_limit_eur"]) for x in ledger["closed"])
    ledger["stats"]={"closed":len(pnls),"wins":len(wins),"losses":len(losses),
        "net_pnl_eur":ledger["cash_eur"]-ledger["initial_eur"],
        "winrate":len(wins)/len(pnls) if pnls else None,
        "avg_win_eur":sum(wins)/len(wins) if wins else None,
        "avg_loss_eur":sum(losses)/len(losses) if losses else None,
        "closed_equity_drawdown_pct":dd*100 if pnls else None,
        "estimated_cost_eur":costs,
        "open_trade_drawdown_pct":None,
        "max_observed_close_drawdown_pct":ledger.get("max_observed_close_drawdown_pct"),
        "candidates":ledger.get("candidates",0),"fills":ledger.get("fills",0),
        "expired":ledger.get("expired",0),"gap_events":ledger.get("gap_events",0),
        "verified_no_trade_minutes":ledger.get("verified_no_trade_minutes",0),
        "reconstructed_candle_minutes":ledger.get("reconstructed_candle_minutes",0)}
    return ledger

def close_position(ledger, a, price, ts, reason):
    qty=a["budget_eur"]/(a["entry_limit_eur"]*(1+COST))
    pnl=qty*price*(1-COST)-a["budget_eur"]
    ledger["cash_eur"]+=pnl
    ledger["closed"].append(dict(a,exit_eur=price,exit_ms=ts,pnl_eur=pnl,
        estimated_cost_eur=qty*COST*(a["entry_limit_eur"]+price),
        reason=reason,fill_type="hypothetical_candle"))
    ledger["active"]=None

def mark_close(ledger, price):
    a=ledger.get("active")
    mark=ledger["cash_eur"]
    if a and a["state"]=="open":
        mark=a["budget_eur"]*price*(1-COST)/(a["entry_limit_eur"]*(1+COST))
    peak=max(ledger.get("observed_equity_peak_eur",ledger["initial_eur"]),mark)
    ledger["observed_equity_peak_eur"]=peak
    ledger["max_observed_close_drawdown_pct"]=max(ledger.get("max_observed_close_drawdown_pct") or 0,100*(peak-mark)/peak)

def flag_gap(ledger, a, expected):
    if a.get("missing_candle_ms")!=expected:
        ledger["gap_events"]=ledger.get("gap_events",0)+1
    a["data_gap"]=True
    a["missing_candle_ms"]=expected

def advance_ledger(prior,d,candles,signal_ms,asof_ms=None,empty_minutes=(),reconstructed_minutes=()):
    ledger=copy.deepcopy(prior) if prior else new_ledger()
    a=ledger.get("active")
    if a:
        # Retry the exact missing candle on later runs; never permanently freeze
        # merely because a previous run had incomplete data.
        lookup={r[0]:r for r in candles}
        end=((asof_ms if asof_ms is not None else signal_ms)//MINUTE)*MINUTE
        while a["cursor_ms"]<end:
            ts=a["cursor_ms"]
            if a["state"]=="pending" and ts>=a["expiry_ms"]:
                ledger["expired"]=ledger.get("expired",0)+1
                ledger["active"]=None; break
            if ts not in lookup:
                if ts not in empty_minutes:
                    flag_gap(ledger,a,ts); break
                # Verified absence of market prints: advance time, not price.
                # No synthetic OHLC, no fill, stop, target or drawdown update.
                a.pop("missing_candle_ms",None); a.pop("data_gap",None)
                a.setdefault("verified_no_trade_minutes",[]).append(ts)
                ledger["verified_no_trade_minutes"]=ledger.get("verified_no_trade_minutes",0)+1
                a["cursor_ms"]=ts+MINUTE
                continue
            a.pop("missing_candle_ms",None); a.pop("data_gap",None)
            if ts in reconstructed_minutes:
                a.setdefault("reconstructed_candle_minutes",[]).append(ts)
                ledger["reconstructed_candle_minutes"]=ledger.get("reconstructed_candle_minutes",0)+1
            _,o,hi,lo,cl,vol=lookup[ts]
            a["cursor_ms"]=ts+MINUTE
            if a["state"]=="pending":
                if lo<a["entry_limit_eur"]:
                    a["state"]="open"; a["filled_ms"]=ts
                    ledger["fills"]=ledger.get("fills",0)+1
                else:
                    continue
            stop=a["stop_trigger_eur"]; target=a["target_limit_eur"]
            if lo<=stop:
                close_position(ledger,a,min(o,stop),ts,"stop")
            elif hi>target and ts>a["filled_ms"]:
                close_position(ledger,a,target,ts,"target")
            elif ts>=a["filled_ms"]+120*3600000:
                close_position(ledger,a,o,ts,"timeout")
            mark_close(ledger,cl)
            if not ledger["active"]: break
    if not ledger.get("active") and d.get("status")=="PAPER_CANDIDATE" and ledger["cash_eur"]>0:
        start=(signal_ms//MINUTE+1)*MINUTE
        expiry=signal_ms+15*MINUTE
        # Only simulate fills in complete minute bars entirely inside validity.
        expiry=expiry//MINUTE*MINUTE
        if start<expiry:
            ledger["active"]=dict(d,state="pending",cursor_ms=start,expiry_ms=expiry,
                budget_eur=ledger["cash_eur"],signal_ms=signal_ms,fill_type="hypothetical_candle",
                market_regime="above_hourly_ema20" if d.get("checks",{}).get("hourly_trend") else "below_or_equal_hourly_ema20")
            ledger["candidates"]=ledger.get("candidates",0)+1
    ledger["note"]="Forward paper only; strict limit penetration, stop first, full post-signal candles, verified no-trade minutes advance without fills, unresolved bars retry, no real orders."
    return stats(ledger)

def candle_benchmark(prior, candles, asof_ms):
    # Fixed independent benchmark: 15m return positive and close above
    # trailing SMA20; next candle open, ATR14 stop and 2:1 net target,
    # 6-hour maximum holding time. Never reconstruct order book signals.
    ledger=copy.deepcopy(prior) if prior else new_ledger()
    if "activation_ms" not in ledger:
        ledger["activation_ms"]=(asof_ms//QUARTER+1)*QUARTER
        ledger["cursor_ms"]=ledger["activation_ms"]
        ledger["warmup"]=[]
        ledger["strategy_id"]="candle_momentum_15m_v1"
    end=(asof_ms//QUARTER)*QUARTER
    bars={r[0]:r for r in candles if r[0]+QUARTER<=asof_ms}
    # Before activation, historical candles may warm up indicators only.
    if ledger["cursor_ms"]==ledger["activation_ms"]:
        ledger["warmup"]=[]
        for ts in range(ledger["activation_ms"]-20*QUARTER,ledger["activation_ms"],QUARTER):
            if ts not in bars: ledger["warmup"]=[]
            else: ledger["warmup"].append(bars[ts])
    while ledger["cursor_ms"]<end:
        ts=ledger["cursor_ms"]
        if ts not in bars:
            if ledger.get("missing_candle_ms")!=ts: ledger["gap_events"]+=1
            ledger["missing_candle_ms"]=ts
            break
        ledger.pop("missing_candle_ms",None)
        r=bars[ts]; _,o,hi,lo,cl,vol=r
        a=ledger.get("active")
        if a and a["state"]=="pending":
            if ts!=a["entry_ms"]: raise ValueError("benchmark pending cursor mismatch")
            stop=o-1.5*a["atr_eur"]
            if o>0 and stop>0 and stop<o:
                risk=1-stop*(1-COST)/(o*(1+COST))
                target=o*(1+COST)/(1-COST)*(1+2*risk)
                a.update(state="open",entry_limit_eur=o,stop_trigger_eur=stop,
                    target_limit_eur=target,filled_ms=ts)
                ledger["fills"]+=1
            else:
                ledger["active"]=None
        a=ledger.get("active")
        if a and a["state"]=="open":
            if ts>=a["filled_ms"]+24*QUARTER: close_position(ledger,a,o,ts,"timeout")
            elif lo<=a["stop_trigger_eur"]: close_position(ledger,a,min(o,a["stop_trigger_eur"]),ts,"stop")
            elif hi>a["target_limit_eur"]: close_position(ledger,a,a["target_limit_eur"],ts,"target")
        mark_close(ledger,cl)
        window=(ledger["warmup"]+[r])[-20:]
        ledger["warmup"]=window
        if not ledger.get("active") and len(window)==20 and ledger["cash_eur"]>0:
            sma=sum(x[4] for x in window)/20
            tr=[max(b[2]-b[3],abs(b[2]-a[4]),abs(b[3]-a[4])) for a,b in zip(window,window[1:])]
            atr=sum(tr[-14:])/14
            if cl>sma and cl>window[-2][4] and atr>0:
                ledger["active"]={"state":"pending","signal_ms":ts+QUARTER,
                    "entry_ms":ts+QUARTER,"atr_eur":atr,"budget_eur":ledger["cash_eur"],
                    "fill_type":"hypothetical_candle","regime":"above_sma20"}
                ledger["candidates"]+=1
        ledger["cursor_ms"]=ts+QUARTER
    ledger["note"]="Separate predeclared candle-only forward benchmark; delayed replay of post-activation closed candles, next bar open, no order book or live execution claims; missing bars retry."
    return stats(ledger)

def verify_missing_minute(ts, fetch_page, candle_lookup, asof_ms):
    """Use complete public trade pages, not an invented flat candle.
    Require evidence of activity either side of the missing minute; cross-check
    adjacent known candle extremes and BTC volumes against the public prints.
    Refuse to infer open/close when several boundary prints share a timestamp
    with different prices. Later trades are used only to validate completeness,
    never to change the past signal or fill price.
    """
    # Nearest known candle on each side: several quiet minutes in a row are
    # normal, so the direct neighbours may be missing as well.
    left=next((ts-k*MINUTE for k in range(1,31) if ts-k*MINUTE in candle_lookup),None)
    right=next((ts+k*MINUTE for k in range(1,31) if ts+k*MINUTE in candle_lookup),None)
    if left is None or right is None or right+MINUTE>asof_ms:
        raise ValueError("Closed candles required on both sides")
    lo,hi=left,right+MINUTE
    page=fetch_page(max(0,lo-1),hi+1)
    if not isinstance(page,list) or not page or len(page)>=1000:
        raise ValueError("Missing or capped trade evidence")
    ids=set(); groups={k:[] for k in range(lo,hi,MINUTE)}
    for x in page:
        t=x["timestamp"]; ident=x["id"]; price=float(x["price"]); size=float(x["amount"])
        if not isinstance(t,int) or not lo-1<=t<=hi+1 or not ident or ident in ids:
            raise ValueError("Invalid public trade timestamp or ID")
        if not math.isfinite(price) or not math.isfinite(size) or price<=0 or size<=0:
            raise ValueError("Invalid public trade price or amount")
        ids.add(ident)
        if lo<=t<hi: groups[t//MINUTE*MINUTE].append((t,price,size))
    for k in (left,right):
        adjacent=groups[k]; bar=candle_lookup[k]
        if (not adjacent or
            not math.isclose(max(x[1] for x in adjacent),bar[2],abs_tol=1e-8,rel_tol=0) or
            not math.isclose(min(x[1] for x in adjacent),bar[3],abs_tol=1e-8,rel_tol=0) or
            not math.isclose(sum(x[2] for x in adjacent),bar[5],abs_tol=1e-7,rel_tol=1e-7)):
            raise ValueError("Adjacent trade evidence does not match candle")
    trades=sorted(groups[ts])
    if not trades: return None,len(page)
    first={p for t,p,q in trades if t==trades[0][0]}
    last={p for t,p,q in trades if t==trades[-1][0]}
    if len(first)!=1 or len(last)!=1:
        raise ValueError("Ambiguous opening or closing print")
    prices=[x[1] for x in trades]
    return [ts,next(iter(first)),max(prices),min(prices),next(iter(last)),sum(x[2] for x in trades)],len(page)

def recover_missing_minutes(candles, cursor, asof_ms, fetch_page):
    """Bound retries; never skip an unresolved minute."""
    merged={r[0]:r for r in candles}; empty=set(); reconstructed=set(); evidence=[]
    deadline=time.monotonic()+120
    if cursor is None: return candles,empty,reconstructed,evidence
    end=min(asof_ms//MINUTE*MINUTE,cursor+7*1439*MINUTE)
    for ts in range(cursor,end,MINUTE):
        if ts in merged: continue
        if len(evidence)>=60 or time.monotonic()>=deadline: break
        try:
            bar,count=verify_missing_minute(ts,fetch_page,merged,asof_ms)
            if bar is None:
                empty.add(ts); status="verified_no_trades"
            else:
                merged[ts]=bar; reconstructed.add(ts); status="reconstructed_from_public_trades"
            evidence.append({"timestamp_ms":ts,"status":status,"trade_page_count":count})
        except Exception as exc:
            evidence.append({"timestamp_ms":ts,"status":"unresolved","error":str(exc)})
    return sorted(merged.values()),empty,reconstructed,evidence

def update_sampled_flow(prior, old_rows, rows, fetch_page):
    """Deduplicate by trade ID, repair gaps only if all bounded pages are complete."""
    if not rows:
        return dict(prior,unavailable=True,note="No current sample; previous counters retained")
    rows=sorted(rows,key=lambda x:x["timestamp"])
    last=prior.get("last_ms",0)
    latest=rows[-1]["timestamp"]
    if last and latest<last:
        return dict(prior,unavailable=True,note="Current sample older than previous sample")
    boundary=set(prior.get("boundary_ids",[])) or {x.get("id") for x in old_rows if x["timestamp"]==last and x.get("id")}
    current_ids={x.get("id") for x in rows if x.get("id")}
    ids_ok=bool(boundary) and all(x.get("id") for x in rows)
    overlap=bool(last and ids_ok and boundary<=current_ids and rows[0]["timestamp"]<last)
    repaired=False; error=None; calls=0; deadline=time.monotonic()+70
    merged={x.get("id",str(i)):x for i,x in enumerate(rows)}
    if last and not overlap:
        try:
            if not ids_ok: raise ValueError("Missing trade IDs at previous boundary")
            def complete(lo,hi):
                nonlocal calls
                if lo>hi: return
                if hi-lo>24*3600000-2000:
                    mid=(lo+hi)//2; complete(lo,mid); complete(mid+1,hi); return
                if calls>=64 or time.monotonic()>=deadline: raise ValueError("Trade recovery page/time budget exhausted")
                calls+=1
                page=fetch_page(max(0,lo-1),hi+1)
                if not isinstance(page,list): raise ValueError("Invalid public trades page")
                if len(page)>=1000:
                    if lo==hi: raise ValueError("Too many trades at a single timestamp")
                    mid=(lo+hi)//2; complete(lo,mid); complete(mid+1,hi); return
                for x in page:
                    if not x.get("id"): raise ValueError("Missing trade ID")
                    if lo<=x["timestamp"]<=hi: merged[x["id"]]=x
            complete(last,max(last,rows[0]["timestamp"]))
            if not boundary<=set(merged): raise ValueError("Previous trade boundary not recovered")
            repaired=True
        except Exception as exc:
            error=str(exc)
            merged={x.get("id",str(i)):x for i,x in enumerate(rows)}
    continuous=overlap or repaired
    fresh=[x for x in merged.values() if not continuous or x["timestamp"]>last or (x["timestamp"]==last and x.get("id") not in boundary)]
    delta=sum(float(x["amount"])*float(x["price"])*(1 if x["side"]=="buy" else -1) for x in fresh)
    latest_ids=sorted({x["id"] for x in merged.values() if x["timestamp"]==latest and x.get("id")})
    if continuous and latest==last: latest_ids=sorted(set(latest_ids)|boundary)
    return {"last_ms":latest,"boundary_ids":latest_ids,
        "segment_delta_eur":delta+(prior.get("segment_delta_eur",0) if continuous else 0),
        "gap_count":prior.get("gap_count",0)+int(bool(last and not continuous)),
        "recovered_gap_count":prior.get("recovered_gap_count",0)+int(repaired),
        "overlap":overlap,"recovered_this_run":repaired,"recovery_pages":calls,
        "recovery_error":error,
        "note":"Public BTC/EUR taker-flow sample. Bounded complete-page recovery and ID dedup; unresolved gaps start new segment; historical gaps not erased."}

def paper_self_test():
    def eq(a,b): assert abs(a-b)<1e-8,(a,b)
    # Live decision must not fill a candle before it was made.
    d={"status":"PAPER_CANDIDATE","entry_limit_eur":100,"stop_trigger_eur":98,"target_limit_eur":105}
    wait={"status":"WAIT"}
    l=advance_ledger(None,d,[[0,99,110,97,103,1]],30000)
    assert l["active"]["cursor_ms"]==MINUTE and not l["closed"]
    # Persist & restart, strict below-limit penetration, target on later bar.
    l=advance_ledger(l,wait,[[MINUTE,100,106,99,102,1]],2*MINUTE)
    assert l["active"]["state"]=="open" and not l["closed"]
    l=advance_ledger(l,wait,[[2*MINUTE,102,106,100,105,1]],3*MINUTE)
    assert l["closed"][0]["reason"]=="target"
    eq(l["cash_eur"],100*105*(1-COST)/(100*(1+COST)))
    assert l["stats"]["estimated_cost_eur"]>0
    # No duplicates on retries; gap detected and recovered.
    l=advance_ledger(None,d,[],30000)
    l=advance_ledger(l,wait,[[2*MINUTE,100,106,97,100,1]],3*MINUTE)
    assert l["active"]["data_gap"] and not l["closed"]
    l=advance_ledger(l,wait,[[MINUTE,100,106,97,100,1],[2*MINUTE,100,106,97,100,1]],3*MINUTE)
    assert l["closed"][0]["reason"]=="stop" and l["stats"]["gap_events"]==1
    assert len(advance_ledger(l,wait,[],4*MINUTE)["closed"])==1
    # Missing minute only skipped after independent complete public-trade
    # evidence, with adjacent candles checked; synthetic fixtures never persist.
    l=advance_ledger(None,d,[],30000)
    l=advance_ledger(l,wait,[[2*MINUTE,100,106,97,100,1]],3*MINUTE,empty_minutes={MINUTE})
    assert l["closed"][0]["filled_ms"]==2*MINUTE
    assert l["closed"][0]["verified_no_trade_minutes"]==[MINUTE]
    assert l["stats"]["verified_no_trade_minutes"]==1
    l=advance_ledger(None,d,[],30000)
    l=advance_ledger(l,wait,[[MINUTE,100,102,99,101,1]],2*MINUTE)
    l=advance_ledger(l,wait,[],3*MINUTE,empty_minutes={2*MINUTE})
    assert l["active"]["state"]=="open" and not l["closed"] and l["active"]["cursor_ms"]==3*MINUTE
    before=[MINUTE,100,100,100,100,1]; after=[3*MINUTE,102,102,102,102,1]
    fixture=lambda i,t,p: {"id":str(i),"timestamp":t,"amount":"1","price":str(p)}
    prints=[fixture(2,3*MINUTE+10,102),fixture(1,MINUTE+10,100)]
    bars,empty,recon,ev=recover_missing_minutes([before,after],MINUTE,4*MINUTE,lambda lo,hi:prints)
    assert empty=={2*MINUTE} and not recon and len(bars)==2 and ev[0]["status"]=="verified_no_trades"
    bars,empty,recon,ev=recover_missing_minutes([before,after],MINUTE,4*MINUTE,lambda lo,hi:prints+[fixture(3,2*MINUTE+20,97)])
    assert not empty and recon=={2*MINUTE} and bars[1]==[2*MINUTE,97,97,97,97,1]
    # Consecutive quiet minutes must not freeze an open position.
    far=[5*MINUTE,102,102,102,102,1]
    bars,empty,recon,ev=recover_missing_minutes([before,far],MINUTE,6*MINUTE,lambda lo,hi:[fixture(1,MINUTE+10,100),fixture(2,5*MINUTE+10,102)])
    assert empty=={2*MINUTE,3*MINUTE,4*MINUTE} and not recon
    bars,empty,recon,ev=recover_missing_minutes([before,far],MINUTE,6*MINUTE,lambda lo,hi:[x for x in (fixture(1,MINUTE+10,100),fixture(3,3*MINUTE+10,97),fixture(2,5*MINUTE+10,102)) if lo<=x["timestamp"]<=hi])
    assert empty=={2*MINUTE,4*MINUTE} and recon=={3*MINUTE}
    for bad in ([],prints[:1],prints*500,prints+[fixture(3,2*MINUTE,97),fixture(4,2*MINUTE,98)]):
        bars,empty,recon,ev=recover_missing_minutes([before,after],MINUTE,4*MINUTE,lambda lo,hi:bad)
        assert not empty and not recon and ev[0]["status"]=="unresolved"
    # Equality doesn't fill; a pending order expires without profit or loss.
    l=advance_ledger(None,d,[],30000)
    bars=[[i*MINUTE,101,103,100,101,1] for i in range(1,16)]
    l=advance_ledger(l,wait,bars,16*MINUTE)
    assert l["active"] is None and l["expired"]==1 and l["cash_eur"]==100
    # Candle benchmark starts prospectively, then catches up two bars after
    # activation with a deterministic signal and a conservative stop.
    t=40*QUARTER
    warm=[[i*QUARTER,100+i*.1,101+i*.1,99+i*.1,100+i*.1,1] for i in range(40)]
    b=candle_benchmark(None,warm,t-1)
    assert b["activation_ms"]==t and not b["closed"]
    b=candle_benchmark(b,warm+[[t,104,105,103,104.5,1]],t+QUARTER)
    assert b["active"]["state"]=="pending" and b["active"]["entry_ms"]==t+QUARTER
    b=candle_benchmark(b,[[t+QUARTER,104.5,120,90,104,1]],t+2*QUARTER)
    assert len(b["closed"])==1 and b["closed"][0]["reason"]=="stop"
    assert b["cash_eur"]<100 and b["stats"]["closed_equity_drawdown_pct"]>0
    assert len(candle_benchmark(b,[],t+2*QUARTER)["closed"])==1
    trade=lambda i,t: {"id":str(i),"timestamp":t,"amount":"1","price":"10","side":"buy"}
    a,b,c,d=trade(1,100),trade(2,100),trade(3,200),trade(4,300)
    f=update_sampled_flow({"last_ms":100,"boundary_ids":["1"],"gap_count":5,"segment_delta_eur":10},[a],[c,d],lambda lo,hi:[a,b,c])
    assert f["recovered_this_run"] and f["gap_count"]==5 and f["segment_delta_eur"]==40
    f2=update_sampled_flow(f,[c,d],[d],lambda lo,hi:[])
    assert f2["segment_delta_eur"]==40 and f2["gap_count"]==5
    bad=update_sampled_flow(f,[c,d],[trade(5,400)],lambda lo,hi:[])
    assert bad["gap_count"]==6 and bad["recovery_error"]
    return {"status":"PASS","source":"synthetic fixtures; excluded from all ledgers",
            "checks":["causal entry","pending fill","target","stop precedence","costs","gap recovery","expiry","idempotence","forward benchmark","drawdown","trade-flow gap recovery and dedup","verified no-trade minute","consecutive no-trade minutes","missing minute reconstructed from complete public prints","incomplete or ambiguous evidence rejected"]}

self_test=paper_self_test()
if "--self-test" in sys.argv:
    print(json.dumps(self_test)); sys.exit(0)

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
    result={"status":"WAIT","experimental":True,"valid_until":(decision_time+datetime.timedelta(minutes=15)).isoformat(),"fee_per_side_assumption":0.0025,"slippage_per_side_assumption":0.001,"reasons":[]}
    if any("error" in x or not x for x in (b,m,h,t)) or snapshot["quality"]["books_ok"]<3:
        result["reasons"].append("Missing required market data"); return result
    rows=m["candles"]; hourly=h["candles"]; price=b["asks"]["min_eur"]; atr=m["atr14_eur"]
    if decision_time.timestamp()*1000-t["end_ms"]>120000 or decision_time.timestamp()*1000-(rows[-1][0]+900000)>1200000 or (decision_time-datetime.datetime.fromisoformat(b["timestamp"])).total_seconds()>120:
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
    if stop<=0 or risk<=0 or reward/risk<2: result["reasons"].append(("Volatility target invalid" if experimental_variant else "Nearest resistance offers less than 2:1 net reward/risk")); return result
    result.update(status="PAPER_CANDIDATE",entry_limit_eur=entry,stop_trigger_eur=stop,target_limit_eur=target,net_reward_risk=round(reward/risk,3),net_gain_pct=round(reward*100,3),estimated_loss_pct=round(risk*100,3),max_holding_hours=120,entry_expiry_minutes=15)
    return result
decision_time=datetime.datetime.now(UTC)
try: snapshot["decision"]=decision()
except Exception as e: snapshot["decision"]={"status":"WAIT","error":str(e)}
snapshot["schema_version"]=4
# Store compact historical summaries, not repeated raw candles or trades.

# Recover closed historical candles in bounded batches (public API only).
def recover_candles(rows, interval, cursor, asof_ms):
    step = interval*MINUTE
    end = asof_ms//step*step
    merged = {r[0]:r for r in rows if r[0]+step<=asof_ms}
    errors=[]
    if cursor is None or cursor>=end:
        return sorted(merged.values()),errors
    start=cursor
    for _ in range(7):
        if start>=end: break
        # Avoid needless API calls when latest data covers the entire chunk.
        stop=min(end,start+1439*step)
        if any(ts not in merged for ts in range(start,stop,step)):
            url=base+"candles?interval="+str(interval)+"m&start="+str(start)+"&end="+str(stop)+"&limit=1440"
            try:
                req=urllib.request.Request(url,headers={"User-Agent":"btc-market-monitor/3.0","Accept":"application/json"})
                with urllib.request.urlopen(req,timeout=12) as res: data=json.load(res)
                if not isinstance(data,list): raise ValueError("Invalid candle response")
                for x in data:
                    row=[int(x[0])]+[float(v) for v in x[1:6]]
                    if len(row)!=6 or row[0]%step or not all(math.isfinite(v) for v in row[1:]) or min(row[1:5])<=0 or row[2]<max(row[1],row[3],row[4]) or row[3]>min(row[1],row[4]) or row[5]<=0:
                        raise ValueError("Invalid historical candle")
                    if start<=row[0]<stop and row[0]+step<=asof_ms:
                        merged[row[0]]=row
            except Exception as exc:
                errors.append({"interval_minutes":interval,"start_ms":start,"error":str(exc)})
                break
        start=stop
    return sorted(merged.values()),errors

def extensions():
    old=json.loads(previous.read_text()) if previous.exists() else {}
    obs_ms=int(now.timestamp()*1000)
    signal_ms=int(decision_time.timestamp()*1000)
    snapshot["decision_timestamp"]=decision_time.isoformat()
    snapshot["self_test"]=self_test
    snapshot["collection_health"]={"target_interval_minutes":5,"previous_interval_minutes":(now-datetime.datetime.fromisoformat(old["timestamp"])).total_seconds()/60 if old.get("timestamp") else None,"backfill_errors":[]}
    t=indicators.get("spot_trades",{})
    rows=t.get("trades",[])
    prior=old.get("flow_history",{})
    def fetch_trade_page(lo,hi):
        url=base+"trades?limit=1000&start="+str(lo)+"&end="+str(hi)
        req=urllib.request.Request(url,headers={"User-Agent":"btc-market-monitor/3.0","Accept":"application/json"})
        with urllib.request.urlopen(req,timeout=4) as res: return json.load(res)
    originals=[old.get("paper_ledger")]+[old.get("paper_variants",{}).get(n,{}).get("ledger") for n in ("balanced","experimental")]
    cursors=[x["active"]["cursor_ms"] for x in originals if x and x.get("active")]
    # Reuse actual closed candles from the last successful snapshot as well.
    def available_candles(key):
        return old.get("indicators",{}).get(key,{}).get("candles",[])+indicators.get(key,{}).get("candles",[])
    candles,errors=recover_candles(available_candles("candles_1"),1,max(0,min(cursors)-MINUTE) if cursors else None,obs_ms)
    snapshot["collection_health"]["backfill_errors"].extend(errors)
    candles,empty,reconstructed,evidence=recover_missing_minutes(candles,min(cursors) if cursors else None,obs_ms,fetch_trade_page)
    snapshot["collection_health"]["minute_recovery"]=evidence
    snapshot["paper_ledger"]=advance_ledger(originals[0],snapshot["decision"],candles,signal_ms,obs_ms,empty,reconstructed)
    snapshot["paper_variants"]={}
    for i,(name,n) in enumerate((("balanced",5),("experimental",4)),1):
        d=decision(n,True)
        snapshot["paper_variants"][name]={"decision":d,"ledger":advance_ledger(originals[i],d,candles,signal_ms,obs_ms,empty,reconstructed)}
    bench=old.get("candle_benchmark")
    qrows,errors=recover_candles(available_candles("candles_15"),15,bench.get("cursor_ms") if bench else None,obs_ms)
    snapshot["collection_health"]["backfill_errors"].extend(errors)
    snapshot["candle_benchmark"]=candle_benchmark(bench,qrows,obs_ms if bench else signal_ms)
    snapshot["flow_history"]=update_sampled_flow(prior,old.get("indicators",{}).get("spot_trades",{}).get("trades",[]),rows,fetch_trade_page)
    snapshot["validation"]={"status":"forward_test","min_closed_per_strategy":30,
        "preferred_closed_per_strategy":[50,100],
        "note":"Separate series, correlated signals are not independent. Candle benchmark may replay only after activation; full order book signals cannot be backfilled. No claimed historical or real performance."}

# Fail closed on unexpected ledger errors: retain last successfully published state.
extensions()
snapshot["schema_version"]=7

def compact_ledger(l):
    return {k:l.get(k) for k in ("initial_eur","cash_eur","active","stats","note","activation_ms","cursor_ms","missing_candle_ms","strategy_id")}|{"last_closed":l["closed"][-1] if l["closed"] else None}

summary={"timestamp":snapshot["timestamp"],"schema_version":7,
    "decision_timestamp":snapshot["decision_timestamp"],
    "decision":snapshot["decision"],"quality":snapshot["quality"],
    "collection_health":snapshot["collection_health"],"flow_history":snapshot["flow_history"],
    "self_test":self_test,"validation":snapshot["validation"],
    "paper_ledger":compact_ledger(snapshot["paper_ledger"]),
    "paper_variants":{k:{"decision":v["decision"],"ledger":compact_ledger(v["ledger"])} for k,v in snapshot["paper_variants"].items()},
    "candle_benchmark":compact_ledger(snapshot["candle_benchmark"]),
    "market_regime":{"hourly_above_ema20":snapshot["decision"].get("checks",{}).get("hourly_trend"),
        "atr15_pct":indicators.get("candles_15",{}).get("atr14_pct"),
        "btc_eur":books.get("bitvavo",{}).get("asks",{}).get("min_eur")}}
root=pathlib.Path("btc-monitor/data"); root.mkdir(parents=True,exist_ok=True)
def write_json(path,value):
    temp=path.with_suffix(".tmp")
    temp.write_text(json.dumps(value,separators=(",",":")))
    temp.replace(path)
write_json(root/"latest.json",snapshot)
write_json(root/"summary.json",summary)
history=root/"history"; history.mkdir(exist_ok=True)
write_json(history/(now.strftime("%Y%m%dT%H%M%SZ")+".json"),summary)
for f in history.glob("*.json"):
    if f.name < (now-datetime.timedelta(days=30)).strftime("%Y%m%dT%H%M%SZ"): f.unlink()
print(json.dumps({"quality":snapshot["quality"],"self_test":self_test,"collection_health":snapshot["collection_health"]}))

