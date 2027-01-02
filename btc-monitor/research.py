"""Historical + forward test of fixed BTC/EUR rules. Paper only, no orders.

All rules use closed candles only, so a late or skipped GitHub run never
misses a signal: each run simply recalculates everything from the candles.
Periods: development (choose a rule), holdout (check it), forward (data that
did not exist yet when the rules were fixed; never move FORWARD).
"""
import json, math, sys, time, datetime, urllib.request, urllib.parse
from pathlib import Path
UTC=datetime.timezone.utc
HOUR=3600; DAY=24*HOUR
def day(y,m,d): return int(datetime.datetime(y,m,d,tzinfo=UTC).timestamp())
START=day(2020,1,1); SPLIT=day(2024,1,1); FORWARD=day(2027,1,3)
COST=.0035
KINDS=('breakout','pullback','reversion','hold'); FRAMES=(1,4,24)
MAX_MISSING=.02

def request(a,b):
    iso=lambda t: datetime.datetime.fromtimestamp(t,UTC).isoformat()
    q=urllib.parse.urlencode(dict(start=iso(a),end=iso(b),granularity=HOUR))
    for attempt in range(5):
        try:
            req=urllib.request.Request('https://api.exchange.coinbase.com/products/BTC-EUR/candles?'+q,headers={'User-Agent':'btc-paper-research/2'})
            with urllib.request.urlopen(req,timeout=25) as f: return json.load(f)
        except Exception:
            if attempt==4: raise
            time.sleep(2**attempt)

def fetch(end):
    rows={}
    def add(data,a,b):
        for t,l,h,o,c,v in data:
            if a<=t<b and 0<l<=min(o,c) and h>=max(o,c): rows[t]=(t,o,h,l,c,v)
    for a in range(START,end,240*HOUR):
        b=min(a+240*HOUR,end); add(request(a,b),a,b); time.sleep(.15)
    # Second attempt for days with holes; exchange outages stay missing.
    for d in sorted({t//DAY*DAY for t in range(START,end,HOUR) if t not in rows}):
        add(request(d,d+DAY),d,d+DAY); time.sleep(.15)
    return [rows[t] for t in sorted(rows)],[t for t in range(START,end,HOUR) if t not in rows]

def aggregate(rows,n):
    """Combine hours into n-hour bars; drop a bar if over a quarter is missing."""
    groups={}
    for r in rows: groups.setdefault(r[0]//(n*HOUR)*(n*HOUR),[]).append(r)
    return [(t,g[0][1],max(x[2] for x in g),min(x[3] for x in g),g[-1][4],sum(x[5] for x in g))
            for t,g in sorted(groups.items()) if len(g)>=.75*n]

def test(rows,kind,lo,hi,cost=COST):
    """Signal on a closed bar, execution at the next available open."""
    cash=100.; qty=entry=trail=costs=dd=0.; peak=100.; trades=[]; pending=None; bars=0; held=0
    for i,(t,o,h,l,c,v) in enumerate(rows):
        if t<lo or t>=hi or i<50: continue
        bars+=1
        if pending=='buy' and not qty:
            entry=cash; qty=cash/(o*(1+cost)); costs+=qty*o*cost; cash=0.; trail=o
        elif pending=='sell' and qty:
            cash=qty*o*(1-cost); costs+=qty*o*cost; trades.append(cash-entry); qty=0.
        pending=None
        prev=rows[i-20:i]; closes=[x[4] for x in prev]; ma=sum(closes)/20
        slow=sum(x[4] for x in rows[i-50:i])/50
        if qty:
            held+=1; trail=max(trail,c)
            if kind=='breakout': leave=c<min(x[3] for x in rows[i-10:i])
            elif kind=='pullback': leave=c<slow
            elif kind=='reversion': leave=c>=ma
            else: leave=False
            if leave or (kind!='hold' and c<trail*.90): pending='sell'
        else:
            if kind=='breakout': enter=c>max(x[2] for x in prev)
            elif kind=='pullback': enter=c>ma and ma>slow and rows[i-1][4]<=ma
            elif kind=='reversion':
                sd=math.sqrt(sum((x-ma)**2 for x in closes)/20)
                enter=c<ma-2*sd and abs(ma/slow-1)<.02
            else: enter=True
            if enter: pending='buy'
        equity=cash+qty*c*(1-cost); peak=max(peak,equity); dd=max(dd,1-equity/peak)
    equity=cash+(qty*c*(1-cost) if qty else 0) if bars else 100.
    if qty:
        last=[r for r in rows if r[0]<hi][-1]; equity=qty*last[4]*(1-cost)
    wins=[x for x in trades if x>0]; losses=[x for x in trades if x<=0]
    avg=lambda xs: sum(xs)/len(xs) if xs else None
    return dict(equity=equity,net_pct=equity-100,bars=bars,closed=len(trades),
        winrate=len(wins)/len(trades) if trades else None,avg_win=avg(wins),avg_loss=avg(losses),
        drawdown_pct=dd*100,costs=costs,open=bool(qty),time_in_market=held/bars if bars else None)

def self_test():
    up=[(i*HOUR,100+i,100.5+i,99+i,100+i,1) for i in range(200)]
    r=test(up,'hold',0,200*HOUR)
    want=100*299/(151*1.0035)*(1-.0035)   # buy at open of bar 51, mark at last close
    assert abs(r['equity']-want)<1e-9 and r['open'] and r['closed']==0
    assert test(up,'breakout',0,200*HOUR,0)['net_pct']>0
    assert test(up,'hold',999*HOUR,1000*HOUR)['net_pct']==0
    crash=up+[((200+i)*HOUR,250,251,200,201,1) for i in range(5)]
    r=test(crash,'breakout',0,205*HOUR)
    assert r['closed']==1 and not r['open']
    # No look-ahead: adding later bars must not change an earlier period.
    assert test(up,'breakout',0,150*HOUR)==test(up[:150],'breakout',0,150*HOUR)
    # One missing hour keeps the daily bar; a large outage drops it.
    assert len(aggregate(up[:5]+up[6:48],24))==2
    assert len(aggregate(up[:5]+up[15:48],24))==1

def main():
    self_test()
    end=int(time.time())//DAY*DAY
    rows,missing=fetch(end)
    share=len(missing)/((end-START)/HOUR)
    if share>MAX_MISSING: raise RuntimeError(f'{share:.1%} of candles missing; no results published')
    hole=longest=0; prev=None
    for t in missing:
        hole=hole+1 if prev==t-HOUR else 1; longest=max(longest,hole); prev=t
    results={}
    for n in FRAMES:
        bars=aggregate(rows,n)
        for kind in KINDS:
            results[f'{kind}_{n}h']={label:test(bars,kind,a,b,cost) for label,a,b,cost in [
                ('development',START,SPLIT,COST),('holdout',SPLIT,FORWARD,COST),
                ('holdout_double_cost',SPLIT,FORWARD,2*COST),('forward',FORWARD,end,COST)]}
    out=dict(source='Coinbase BTC-EUR',start=START,split=SPLIT,forward=FORWARD,end=end,
        generated=datetime.datetime.now(UTC).isoformat(),hours=len(rows),missing_hours=len(missing),
        longest_missing_hours=longest,fee_slippage_per_side=COST,
        execution='next available open; close-based exits; open positions valued net of exit cost',results=results)
    p=Path(__file__).parent/'data'/'research.json'; p.write_text(json.dumps(out,indent=1)+'\n')
if __name__=='__main__':
    if '--self-test' in sys.argv: self_test(); print('PASS')
    else: main()
