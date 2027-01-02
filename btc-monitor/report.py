"""Zet de ruwe resultaten om in een leesbare README.md (Nederlands)."""
import json, datetime
from pathlib import Path
ROOT=Path(__file__).resolve().parent.parent; DATA=ROOT/'btc-monitor'/'data'
NAMES={'breakout':'Uitbraak','pullback':'Terugval in stijgende trend','reversion':'Herstel na scherpe daling','hold':'Gewoon kopen en houden'}
LIVE=[('strict','Streng (6 van 6 signalen)'),('balanced','Gebalanceerd (5 van 6)'),('experimental','Experimenteel (4 van 6)'),('bench','Kortetermijn-momentum (15 min)')]
MIN_TRADES=30
def num(x,d=1,sign=False):
    if x is None: return '–'
    s=f'{x:+,.{d}f}' if sign else f'{x:,.{d}f}'
    return s.replace(',','\0').replace('.',',').replace('\0','.')
pct=lambda x,sign=True: '–' if x is None else num(x,1,sign)+'%'
def label(key):
    kind,n=key.rsplit('_',1); return f"{NAMES[kind]} ({ {'1h':'uur','4h':'4 uur','24h':'dag'}[n] })"
def load(name):
    p=DATA/name; return json.loads(p.read_text()) if p.exists() else None
def verdict(res):
    """De beste regel kiezen op de oefenperiode, beoordelen op de controleperiode."""
    rules={k:v for k,v in res.items() if not k.startswith('hold_') and v['development']['closed']>=MIN_TRADES}
    if not rules: return ['Geen enkele strategie had genoeg trades in de oefenperiode om te kiezen.']
    best=max(rules,key=lambda k:rules[k]['development']['net_pct']); b=rules[best]; h=b['holdout']; hold=res['hold_24h']['holdout']
    out=[f"Beste in de oefenperiode: **{label(best)}** ({pct(b['development']['net_pct'])}). In de controleperiode: **{pct(h['net_pct'])}**, grootste daling {pct(h['drawdown_pct'],False)}. Kopen en houden: {pct(hold['net_pct'])}, grootste daling {pct(hold['drawdown_pct'],False)}."]
    fails=[]
    if b['development']['net_pct']<=0: fails.append('verloor al in de oefenperiode')
    if h['closed']<MIN_TRADES: fails.append(f"te weinig trades in de controleperiode ({h['closed']}, minstens {MIN_TRADES} nodig)")
    if h['net_pct']<=0: fails.append('verlies in de controleperiode')
    if b['holdout_double_cost']['net_pct']<=0: fails.append('verlies bij dubbele kosten')
    if h['net_pct']<=hold['net_pct']: fails.append('bracht minder op dan kopen en houden')
    out.append('**Oordeel: nog geen bewezen voordeel** – '+'; '.join(fails)+'.' if fails else '**Oordeel: doorstaat de historische controle.** Nu moet de strategie zich nog bewijzen in de live test.')
    return out
def build():
    s=load('summary.json'); r=load('research.json')
    L=['# BTC-strategietest (fictief geld)','','Deze pagina wordt automatisch bijgewerkt. Er worden **geen echte orders** geplaatst.','']
    if r:
        d=lambda t: datetime.datetime.fromtimestamp(t,datetime.timezone.utc).strftime('%d-%m-%Y')
        L+=['## Welke strategie werkt het best?','']
        for x in verdict(r['results']): L+=[x,'']
        L+=[f"Oefenperiode: {d(r['start'])} tot {d(r['split'])}. Controleperiode: tot {d(r['forward'])}. Live: vanaf dan, berekend tot {d(r['end'])}.",'',
            '| Strategie | Oefen | Controle | Grootste daling (controle) | Trades (controle) | Live | Trades (live) |','|---|--:|--:|--:|--:|--:|--:|']
        for k,v in sorted(r['results'].items(),key=lambda x:-x[1]['development']['net_pct']):
            h=v['holdout']; f=v['forward']
            L.append(f"| {label(k)} | {pct(v['development']['net_pct'])} | {pct(h['net_pct'])} | {pct(h['drawdown_pct'],False)} | {h['closed']} | {pct(f['net_pct']) if f['bars'] else '–'} | {f['closed']} |")
        L+=['',f"Nettoresultaat na kosten ({num(r['fee_slippage_per_side']*100,2)}% per aankoop of verkoop). Ontbrekende koersuren: {r['missing_hours']} van {r['hours']+r['missing_hours']}.",'']
    if s:
        led={'strict':s['paper_ledger'],'bench':s['candle_benchmark'],**{k:v['ledger'] for k,v in s['paper_variants'].items()}}
        when=datetime.datetime.fromisoformat(s['timestamp']).strftime('%d-%m-%Y %H:%M')
        L+=['## Robots met orderboekgegevens','',f'Elk begon met €100. Laatste meting: {when} UTC.','','| Robot | Saldo | Trades | Winst | Kosten | Nu in positie |','|---|--:|--:|--:|--:|:-:|']
        for k,n in LIVE:
            l=led[k]; t=l['stats']; a=l.get('active')
            L.append(f"| {n} | €{num(l['cash_eur'],2)} | {t['closed']} | {pct(t['winrate']*100,False) if t['winrate'] is not None else '–'} | €{num(t['estimated_cost_eur'],2)} | {'ja' if a and a['state']=='open' else 'nee'} |")
        L+=['','“Winst” is het deel van de trades met winst. Het saldo telt een open positie pas mee na verkoop.','',
            'De eerste drie robots zien alleen het moment waarop GitHub de meting start. In de praktijk is dat enkele keren per dag, niet elke 5 minuten. Ze missen dus kansen; lees hun cijfers als steekproef.','']
    L+=['## Goed om te weten','',f'- Minder dan {MIN_TRADES} trades zegt nog niets over een strategie.','- Resultaten uit het verleden voorspellen de toekomst niet. Dit is geen financieel advies.','']
    return '\n'.join(L)
if __name__=='__main__': (ROOT/'README.md').write_text(build())
