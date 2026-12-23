"""Fixed-rule BTC/EUR research; no orders. Coinbase public hourly candles."""
import json, urllib.request, urllib.parse, time, datetime, statistics, math
from pathlib import Path
UTC=datetime.timezone.utc
START=int(datetime.datetime(2020,1,1,tzinfo=UTC).timestamp())
SPLIT=int(datetime.datetime(2024,1,1,tzinfo=UTC).timestamp())
END=int(datetime.datetime(2026,12,22,tzinfo=UTC).timestamp())
COST=.0035
def fetch():
    rows={}
    for a in range(START,END,240*3600):
        b=min(a+240*3600,END)
        q=urllib.parse.urlencode(dict(start=datetime.datetime.fromtimestamp(a,UTC).isoformat(),end=datetime.datetime.fromtimestamp(b,UTC).isoformat(),granularity=3600))
        for attempt in range(4):
            try:
                req=urllib.request.Request('https://api.exchange.coinbase.com/products/BTC-EUR/candles?'+q,headers={'User-Agent':'btc-paper-research/1'})
                with urllib.request.urlopen(req,timeout=25) as f: data=json.load(f)
                for t,l,h,o,c,v in data:
                    if a<=t<b: rows[t]=(t,o,h,l,c,v)
                break
            except Exception:
                if attempt==3: raise
                time.sleep(2**attempt)
        time.sleep(.15)
    missing=[t for t in range(START,END,3600) if t not in rows]
    for t in missing:
        q=urllib.parse.urlencode(dict(start=datetime.datetime.fromtimestamp(t-3600,UTC).isoformat(),end=datetime.datetime.fromtimestamp(t+7200,UTC).isoformat(),granularity=3600))
        req=urllib.request.Request('https://api.exchange.coinbase.com/products/BTC-EUR/candles?'+q,headers={'User-Agent':'btc-paper-research/1'})
        with urllib.request.urlopen(req,timeout=25) as f:
            for ts,l,h,o,c,v in json.load(f):
                if ts==t: rows[t]=(ts,o,h,l,c,v)
        time.sleep(.25)
    missing=[t for t in range(START,END,3600) if t not in rows]
    return [rows[t] for t in sorted(rows)],missing
def aggregate(rows,n):
    return [(g[0][0],g[0][1],max(x[2] for x in g),min(x[3] for x in g),g[-1][4],sum(x[5] for x in g)) for i in range(len(rows)-n+1) if rows[i][0]%(n*3600)==0 for g in [rows[i:i+n]] if g[-1][0]-g[0][0]==(n-1)*3600]
def test(rows,kind,lo,hi,cost=COST):
    cash=100.; qty=0.; entry=0.; trades=[]; peak=100.; dd=0.; costs=0.; pending=None; trail=0.
    for i,r in enumerate(rows):
        t,o,h,l,c,v=r
        if t<lo or t>=hi or i<50: continue
        if pending=='buy' and not qty:
            entry=cash; qty=cash/(o*(1+cost)); costs+=qty*o*cost; cash=0.; trail=o
        elif pending=='sell' and qty:
            cash=qty*o*(1-cost); costs+=qty*o*cost; trades.append(cash-entry); qty=0.
        pending=None
        prev=rows[i-20:i]; closes=[x[4] for x in prev]; ma=statistics.mean(closes); sd=statistics.pstdev(closes)
        slow=statistics.mean(x[4] for x in rows[i-50:i])
        if qty:
            trail=max(trail,c)
            exit_signal=(c<min(x[3] for x in rows[i-10:i]) if kind=='breakout' else c<slow if kind=='pullback' else c>=ma if kind=='reversion' else False)
            if exit_signal or (kind!='hold' and c<trail*.90): pending='sell'
        else:
            signal=(c>max(x[2] for x in prev) if kind=='breakout' else c>ma and ma>slow and rows[i-1][4]<=ma if kind=='pullback' else c<ma-2*sd and abs(ma/slow-1)<.02 if kind=='reversion' else True)
            if signal: pending='buy'
        equity=cash+qty*c*(1-cost); peak=max(peak,equity); dd=max(dd,1-equity/peak)
    wins=[x for x in trades if x>0]; losses=[x for x in trades if x<=0]
    return dict(equity=equity,net_pct=equity-100,closed=len(trades),winrate=len(wins)/len(trades) if trades else None,avg_win=statistics.mean(wins) if wins else None,avg_loss=statistics.mean(losses) if losses else None,drawdown_pct=dd*100,costs=costs,open=bool(qty))
def main():
    rows,missing=fetch(); results={}
    # Use only the contiguous suffix after the last unresolved gap; never bridge it.
    effective_start=max(START,max(missing,default=START-3600)+3600)
    effective_start=((effective_start+86399)//86400)*86400
    rows=[r for r in rows if r[0]>=effective_start]
    if effective_start>=SPLIT-60*86400: raise RuntimeError('Insufficient contiguous development data; no results published')
    for n in (1,4,24):
        bars=aggregate(rows,n)
        for kind in ('breakout','pullback','reversion','hold'):
            results[f'{kind}_{n}h']={label:test(bars,kind,a,b,cost) for label,a,b,cost in [('development',effective_start,SPLIT,COST),('holdout',SPLIT,END,COST),('holdout_double_cost',SPLIT,END,2*COST)]}
    out=dict(source='Coinbase BTC-EUR',start=effective_start,requested_start=START,missing_hourly_timestamps=missing,split=SPLIT,end=END,fee_slippage_per_side=COST,execution='next bar open; close-based exits; final equity net estimated liquidation cost; no forced close',results=results)
    p=Path(__file__).parent/'data'/'research.json'; p.write_text(json.dumps(out,indent=2))
if __name__=='__main__': main()
