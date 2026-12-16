#!/usr/bin/env python3
"""Trendmonitor Mediawijsheid.

Haalt per thema aandachtscijfers op uit vier bronnen en telt ze op tot één aandachtsindex:
  - Google Trends (zoekinteresse in Nederland)          weegt 35%
  - Wikipedia-paginaweergaven (Wikimedia Pageviews-API) weegt 25%
  - Nieuws via RSS (Google Nieuws-RSS, Nederlandstalig)  weegt 25%
  - TikTok Creative Center (handmatige maandcheck)       weegt 15%

Elke bron wordt eerst gedeeld door zijn eigen gemiddelde van de 12 weken ervoor, zodat
grote en kleine thema's vergelijkbaar zijn. De score is de index van de laatste volledige
week tegenover het gemiddelde van de 12 weken ervoor.

Bestanden in data/:
  trends-themas.json  invoer: thema's en zoekwoorden (zelf aanpassen)
  trends-tiktok.json  invoer: maandcheck TikTok (zelf aanpassen)
  trends-ruw.json     tussenopslag van de opgehaalde weekcijfers (niet op de pagina)
  trends.json         uitkomst voor de pagina trends.html
  trends-log.txt      verslag van de laatste ronde

Gebruik: python scripts/trends.py            (ophalen en berekenen)
         python scripts/trends.py --rekenen  (alleen opnieuw berekenen uit trends-ruw.json)
"""
import datetime as dt
import email.utils
import json
import os
import sys
import time
import urllib.parse
import xml.etree.ElementTree as ET

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
GEWICHT = {'gt': 0.35, 'wp': 0.25, 'nw': 0.25, 'tt': 0.15}
N_WEKEN = 13
BEWAAR_WEKEN = 30
MAX_FACTOR = 4.0  # één bron kan een thema hooguit vier keer zo hoog laten uitkomen als normaal
UA = 'NM-Trendmonitor/1.0 (https://nmdashboard.oirik.com; trendmonitor Netwerk Mediawijsheid)'
MAANDEN = ['jan', 'feb', 'mrt', 'apr', 'mei', 'jun', 'jul', 'aug', 'sep', 'okt', 'nov', 'dec']

LOG = []


def log(*a):
    regel = ' '.join(str(x) for x in a)
    print(regel, flush=True)
    LOG.append(regel)


def lees(naam, standaard=None):
    pad = os.path.join(DATA, naam)
    if not os.path.exists(pad):
        return standaard
    with open(pad, encoding='utf-8') as f:
        return json.load(f)


def schrijf(naam, inhoud):
    with open(os.path.join(DATA, naam), 'w', encoding='utf-8') as f:
        json.dump(inhoud, f, ensure_ascii=False, indent=0)
        f.write('\n')


def weeksleutel(d):
    j, w, _ = d.isocalendar()
    return f'{j}-W{w:02d}'


def laatste_weken(vandaag=None):
    """Maandagen van de laatste N_WEKEN volledige weken, oudste eerst."""
    vandaag = vandaag or dt.date.today()
    deze_maandag = vandaag - dt.timedelta(days=vandaag.weekday())
    laatste = deze_maandag - dt.timedelta(days=7)
    return [laatste - dt.timedelta(days=7 * i) for i in range(N_WEKEN - 1, -1, -1)]


def weeklabel(ma):
    zo = ma + dt.timedelta(days=6)
    if ma.month == zo.month:
        datum = f'{ma.day}–{zo.day} {MAANDEN[zo.month - 1]} {zo.year}'
    else:
        datum = f'{ma.day} {MAANDEN[ma.month - 1]} – {zo.day} {MAANDEN[zo.month - 1]} {zo.year}'
    return {'sleutel': weeksleutel(ma), 'week': ma.isocalendar()[1], 'label': datum}


def per_week(dagwaarden, maandagen):
    """dagwaarden: {date: getal} -> {weeksleutel: som} voor de gevraagde weken."""
    sleutels = {weeksleutel(m) for m in maandagen}
    uit = {}
    for d, v in dagwaarden.items():
        k = weeksleutel(d)
        if k in sleutels:
            uit[k] = uit.get(k, 0) + v
    return uit


# ---------------------------------------------------------------- Wikipedia

def haal_wikipedia(themas, maandagen, ruw):
    start = maandagen[0].strftime('%Y%m%d')
    eind = (maandagen[-1] + dt.timedelta(days=6)).strftime('%Y%m%d')
    ok = 0
    for t in themas:
        totaal, gelukt = {}, 0
        for art in t.get('wiki', []):
            taal, titel = art.split(':', 1)
            url = ('https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/'
                   f'{taal}.wikipedia.org/all-access/user/{urllib.parse.quote(titel, safe="")}/daily/{start}/{eind}')
            try:
                r = requests.get(url, headers={'User-Agent': UA}, timeout=30)
                if r.status_code == 404:
                    log(f'  Wikipedia: artikel niet gevonden: {art}')
                    continue
                r.raise_for_status()
                dagen = {dt.datetime.strptime(i['timestamp'][:8], '%Y%m%d').date(): i['views'] for i in r.json().get('items', [])}
                for k, v in per_week(dagen, maandagen).items():
                    totaal[k] = totaal.get(k, 0) + v
                gelukt += 1
            except Exception as e:  # noqa: BLE001
                log(f'  Wikipedia: fout bij {art}: {e}')
            time.sleep(0.2)
        if gelukt:
            for m in maandagen:
                totaal.setdefault(weeksleutel(m), 0)
            ruw.setdefault(t['naam'], {}).setdefault('wp', {}).update(totaal)
            ok += 1
    log(f'Wikipedia: {ok} van {len(themas)} thema\'s opgehaald')
    return ok


# ---------------------------------------------------------------- Google Trends

def haal_trends(themas, maandagen, ruw):
    try:
        from pytrends.request import TrendReq
    except ImportError:
        log('Google Trends: pytrends niet geïnstalleerd, overgeslagen')
        return 0
    tijdvak = 'today 12-m'  # weekcijfers over een jaar: ook kleinere zoektermen blijven zichtbaar
    pt = TrendReq(hl='nl-NL', tz=-60, timeout=(10, 30), requests_args={'headers': {'User-Agent': UA}})
    ok, fouten_op_rij = 0, 0
    for t in themas:
        if fouten_op_rij >= 4:
            log('Google Trends: te veel weigeringen achter elkaar, rest overgeslagen (vorige cijfers blijven staan)')
            break
        woorden = t.get('trends', [])[:5]
        if not woorden:
            continue
        for poging in range(3):
            try:
                pt.build_payload(woorden, timeframe=tijdvak, geo='NL')
                df = pt.interest_over_time()
                dagen = {}
                if df is not None and not df.empty:
                    kol = [c for c in df.columns if c != 'isPartial']
                    som = df[kol].sum(axis=1)
                    # Google-weken lopen van zondag t/m zaterdag; tel ze bij de week van de maandag erna
                    dagen = {i.date() + dt.timedelta(days=1): float(v) for i, v in som.items()}
                week = per_week(dagen, maandagen)
                for m in maandagen:
                    week.setdefault(weeksleutel(m), 0)
                ruw.setdefault(t['naam'], {})['gt'] = week
                ok += 1
                fouten_op_rij = 0
                break
            except Exception as e:  # noqa: BLE001
                wacht = 60 * (poging + 1)
                log(f'  Google Trends: fout bij {t["naam"]} (poging {poging + 1}): {str(e)[:120]}')
                if poging < 2:
                    time.sleep(wacht)
        else:
            fouten_op_rij += 1
        time.sleep(8)
    log(f'Google Trends: {ok} van {len(themas)} thema\'s opgehaald')
    return ok


# ---------------------------------------------------------------- Nieuws (RSS)

def tel_nieuws(woorden, ma):
    zo = ma + dt.timedelta(days=6)
    q = ' OR '.join(f'"{w}"' for w in woorden) + f' after:{ma.isoformat()} before:{(zo + dt.timedelta(days=1)).isoformat()}'
    url = 'https://news.google.com/rss/search?' + urllib.parse.urlencode({'q': q, 'hl': 'nl', 'gl': 'NL', 'ceid': 'NL:nl'})
    r = requests.get(url, headers={'User-Agent': UA}, timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    n = 0
    for item in root.iter('item'):
        pd = item.findtext('pubDate')
        try:
            d = email.utils.parsedate_to_datetime(pd).date() if pd else None
        except (TypeError, ValueError):
            d = None
        if d is None or ma <= d <= zo:
            n += 1
    return n


def haal_nieuws(themas, maandagen, ruw):
    ok, verzoeken = 0, 0
    altijd = {weeksleutel(m) for m in maandagen[-2:]}  # laatste twee weken altijd vernieuwen
    for t in themas:
        woorden = t.get('nieuws', [])
        if not woorden:
            continue
        bestaand = ruw.setdefault(t['naam'], {}).setdefault('nw', {})
        gelukt = True
        for m in maandagen:
            k = weeksleutel(m)
            if k in bestaand and k not in altijd:
                continue
            for poging in range(3):
                try:
                    bestaand[k] = tel_nieuws(woorden, m)
                    verzoeken += 1
                    break
                except Exception as e:  # noqa: BLE001
                    if poging == 2:
                        log(f'  Nieuws: fout bij {t["naam"]} {k}: {str(e)[:100]}')
                        gelukt = False
                    else:
                        time.sleep(30 * (poging + 1))
            time.sleep(2)
        if gelukt:
            ok += 1
    log(f'Nieuws via RSS: {ok} van {len(themas)} thema\'s bijgewerkt ({verzoeken} zoekvragen)')
    return ok


# ---------------------------------------------------------------- Berekenen

def gemiddelde(xs):
    return sum(xs) / len(xs) if xs else 0


def bereken(themas, maandagen, ruw, tiktok):
    sleutels = [weeksleutel(m) for m in maandagen]
    tt_actief = bool(tiktok.get('maand'))
    trending = {h.lower() for h in tiktok.get('trending', [])}
    uit = []
    for t in themas:
        reeksen = {}
        for b in ('gt', 'wp', 'nw'):
            data = ruw.get(t['naam'], {}).get(b, {})
            vals = [data.get(k) for k in sleutels]
            if any(v is None for v in vals):
                continue
            nullen = sum(1 for v in vals[:12] if v <= 0)
            if nullen > 3:
                log(f'  Berekenen: {t["naam"]} · {b} te dun ({nullen} van 12 weken nul), telt niet mee')
                continue
            reeksen[b] = vals
        norm = {b: [min(MAX_FACTOR, (v + 1) / (gemiddelde(vals[:12]) + 1)) for v in vals] for b, vals in reeksen.items()}
        is_trending = bool(t.get('tiktok')) and t['tiktok'].lower() in trending
        if tt_actief and t.get('tiktok'):
            norm['tt'] = [1.0] * (N_WEKEN - 4) + [1.5 if is_trending else 1.0] * 4
        if not reeksen:
            log(f'  Berekenen: geen bruikbare cijfers voor {t["naam"]}')
            continue
        som_w = sum(GEWICHT[b] for b in norm)
        index = [sum(GEWICHT[b] * norm[b][j] for b in norm) / som_w for j in range(N_WEKEN)]
        score = index[-1] / gemiddelde(index[:12]) - 1
        bron_score = {b: norm[b][-1] / gemiddelde(norm[b][:12]) - 1 for b in reeksen}
        bevestigd = [b for b, s in bron_score.items() if abs(score) > 0.1 and s * score > 0 and abs(s) > 0.15]
        if is_trending and score > 0.1:
            bevestigd.append('tt')
        pad = []
        if score > 0.1:
            for b, vals in reeksen.items():
                basis = gemiddelde(vals[:8])
                for j in range(1, N_WEKEN):
                    if basis > 0 and vals[j] > 1.25 * basis:
                        pad.append({'bron': b, 'week': maandagen[j].isocalendar()[1]})
                        break
            if is_trending:
                pad.append({'bron': 'tt', 'week': None})
        uit.append({
            'naam': t['naam'],
            'cluster': t['cluster'],
            'zoekwoorden': t.get('nieuws', [])[:3],
            'index': [round(x, 3) for x in index],
            'score': round(score, 3),
            'bronnen': list(norm.keys()),
            'bevestigd': bevestigd,
            'pad': pad,
        })
    return uit


def main():
    alleen_rekenen = '--rekenen' in sys.argv
    themas = lees('trends-themas.json', [])
    tiktok = lees('trends-tiktok.json', {}) or {}
    ruw = lees('trends-ruw.json', {}) or {}
    maandagen = laatste_weken()
    nu = dt.datetime.now(dt.timezone.utc)
    log(f'Trendmonitor-ronde {nu.isoformat(timespec="minutes")} · weken {weeksleutel(maandagen[0])} t/m {weeksleutel(maandagen[-1])} · {len(themas)} thema\'s')

    status = {}
    if not alleen_rekenen:
        status['wp'] = haal_wikipedia(themas, maandagen, ruw)
        status['nw'] = haal_nieuws(themas, maandagen, ruw)
        status['gt'] = haal_trends(themas, maandagen, ruw)
        # oude weken opruimen en verdwenen thema's weghalen
        grens = weeksleutel(maandagen[-1] - dt.timedelta(days=7 * BEWAAR_WEKEN))
        namen = {t['naam'] for t in themas}
        ruw = {n: {b: {k: v for k, v in w.items() if k >= grens} for b, w in bron.items()} for n, bron in ruw.items() if n in namen}
        schrijf('trends-ruw.json', ruw)

    resultaat = bereken(themas, maandagen, ruw, tiktok)
    telling = {b: sum(1 for r in resultaat if b in r['bronnen']) for b in GEWICHT}
    log('Meegeteld per bron: ' + ', '.join(f'{b}={n}' for b, n in telling.items()))
    top = sorted(resultaat, key=lambda r: -r['score'])
    log('Hoogste scores: ' + '; '.join(f'{r["naam"]} {r["score"]:+.0%}' for r in top[:5]))
    log('Laagste scores: ' + '; '.join(f'{r["naam"]} {r["score"]:+.0%}' for r in top[-3:]))

    schrijf('trends.json', {
        'bijgewerkt': nu.isoformat(timespec='minutes'),
        'weken': [weeklabel(m) for m in maandagen],
        'gewicht': GEWICHT,
        'tiktok_maand': tiktok.get('maand', ''),
        'meegeteld': telling,
        'themas': resultaat,
    })
    with open(os.path.join(DATA, 'trends-log.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(LOG) + '\n')


if __name__ == '__main__':
    main()
