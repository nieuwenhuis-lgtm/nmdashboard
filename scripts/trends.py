#!/usr/bin/env python3
"""Trendmonitor Mediawijsheid.

Haalt per thema aandachtscijfers op uit vier bronnen en telt ze op tot één aandachtsindex:
  Publiek (samen 50%, elk even zwaar):
  - Google Trends (zoekinteresse in Nederland)
  - Wikipedia-paginaweergaven (Wikimedia Pageviews-API)
  - YouTube-zoekopdrachten (Google Trends, YouTube)
  Professionals (samen 50%, elk even zwaar):
  - Nieuws via RSS (Google Nieuws-RSS, Nederlandstalig)
  - GDELT (volume Nederlandstalig nieuws, Engelse zoektermen)
  - Vakmedia via RSS (feeds in trends-bronnen.json)
  - Podcasts (Podcast Index, Nederlandstalige afleveringen; sleutel als GitHub-secret)
  - Parlement (officiële bekendmakingen: volledige tekst Kamerstukken, Kamervragen, Handelingen)
  - Bluesky (Nederlandstalige berichten)
  - Mastodon (openbare hashtags op mastodon.nl)
  - OpenAlex (wetenschappelijke publicaties)

Elke bron wordt eerst gedeeld door zijn eigen gemiddelde van de 10 weken ervoor, zodat
grote en kleine thema's vergelijkbaar zijn. De score is de index van de laatste volledige
week tegenover het gemiddelde van de 10 weken ervoor.

Bestanden in data/:
  trends-themas.json  invoer: thema's en zoekwoorden (zelf aanpassen)
  trends-bronnen.json invoer: lijst met vakmedia-feeds (zelf aanpassen)
  trends-ruw.json     tussenopslag van de opgehaalde weekcijfers (niet op de pagina)
  trends.json         uitkomst voor de pagina trends.html
  trends-log.txt      verslag van de laatste ronde

Gebruik: python scripts/trends.py            (ophalen en berekenen)
         python scripts/trends.py --vakmedia (alleen vakmedia-feeds verzamelen, dagelijks)
         python scripts/trends.py --rekenen  (alleen opnieuw berekenen uit trends-ruw.json)
"""
import datetime as dt
import email.utils
import json
import os
import re
import sys
import time
import traceback
import urllib.parse
import xml.etree.ElementTree as ET

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
# Twee groepen: het publiek en professionals wegen elk 50%. Binnen een groep weegt elke bron even zwaar.
GROEPEN = {'publiek': (0.50, ('gt', 'wp', 'yt')), 'professionals': (0.50, ('nw', 'gd', 'vm', 'mh', 'tz', 'pc', 'tk', 'gr', 'po', 'bs', 'md', 'oa'))}
# Bronnen die hetzelfde meten vormen samen één categorie (die weegt als één); bron -> categorie
CATEGORIE = {'gd': 'nw'}  # Nieuws en reguliere media: Google Nieuws en GDELT


def categorieen(bronnen):
    uit = {}
    for b in bronnen:
        uit.setdefault(CATEGORIE.get(b, b), []).append(b)
    return uit


GEWICHT = {b: g / len(categorieen(bronnen)) / len(categorieen(bronnen)[CATEGORIE.get(b, b)])
           for g, bronnen in GROEPEN.values() for b in bronnen}
BRONNEN = tuple(GEWICHT)
OMVANG_BRONNEN = ('nw', 'gd', 'wp', 'tk', 'gr', 'po', 'bs', 'md', 'vm', 'mh', 'tz', 'pc', 'oa')
# Google Trends geeft geen aantallen; voor de omvang meten we elk thema tegen dezelfde vaste ijkterm.
ANKER = 'bibliotheek'
ANKER_YT = 'muziek'  # op YouTube wordt anders gezocht: een eigen, grotere ijkterm
GLAD = ()  # bronnen die per vier weken worden opgeteld (nu geen)  # bronnen met echte aantallen, vergelijkbaar tussen thema's
N_WEKEN = 13
NEGEER = []
BASIS = 10  # vergelijken met het gemiddelde van de 10 weken ervoor
BEWAAR_WEKEN = 30
MAX_FACTOR = 4.0  # één bron kan een thema hooguit vier keer zo hoog laten uitkomen als normaal
UA = 'NM-Trendmonitor/1.0 (https://nmdashboard.oirik.com; trendmonitor Netwerk Mediawijsheid)'
MAANDEN = ['jan', 'feb', 'mrt', 'apr', 'mei', 'jun', 'jul', 'aug', 'sep', 'okt', 'nov', 'dec']

LOG = []
START = time.monotonic()
MAX_MINUTEN = 45  # daarna stopt het ophalen; de volgende ronde gaat verder waar deze bleef


def tijd_op():
    return time.monotonic() - START > MAX_MINUTEN * 60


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

def nl_artikel(art):
    """Geeft het Nederlandstalige Wikipedia-artikel terug (nl:titel), of None als dat er niet is.
    Engelse artikelen worden via de taallinks omgezet naar hun Nederlandse versie."""
    taal, titel = art.split(':', 1)
    if taal == 'nl':
        return titel
    try:
        r = requests.get(f'https://{taal}.wikipedia.org/w/api.php',
                         params={'action': 'query', 'titles': titel.replace('_', ' '), 'prop': 'langlinks',
                                 'lllang': 'nl', 'redirects': 1, 'format': 'json'},
                         headers={'User-Agent': UA}, timeout=30)
        r.raise_for_status()
        for pagina in (r.json().get('query', {}).get('pages') or {}).values():
            for ll in pagina.get('langlinks', []) or []:
                return (ll.get('*') or ll.get('title') or '').replace(' ', '_') or None
    except Exception as e:  # noqa: BLE001
        log(f'  Wikipedia: taallink niet op te halen voor {art}: {str(e)[:80]}')
    return None


def haal_wikipedia(themas, maandagen, ruw):
    """Alleen de Nederlandstalige Wikipedia: zo meten we (vooral) Nederlandse lezers, niet de hele wereld."""
    start = maandagen[0].strftime('%Y%m%d')
    eind = (maandagen[-1] + dt.timedelta(days=6)).strftime('%Y%m%d')
    ok = 0
    for t in themas:
        totaal, gelukt = {}, 0
        titels = []
        for art in t.get('wiki', []):
            nl = nl_artikel(art)
            if nl and nl not in titels:
                titels.append(nl)
            elif not nl:
                log(f'  Wikipedia: geen Nederlandse versie van {art}')
            time.sleep(0.2)
        for titel in titels:
            url = ('https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/'
                   f'nl.wikipedia.org/all-access/user/{urllib.parse.quote(titel, safe="")}/daily/{start}/{eind}')
            try:
                r = requests.get(url, headers={'User-Agent': UA}, timeout=30)
                if r.status_code == 404:
                    log(f'  Wikipedia: artikel niet gevonden: nl:{titel}')
                    continue
                r.raise_for_status()
                dagen = {dt.datetime.strptime(i['timestamp'][:8], '%Y%m%d').date(): i['views'] for i in r.json().get('items', [])}
                for k, v in per_week(dagen, maandagen).items():
                    totaal[k] = totaal.get(k, 0) + v
                gelukt += 1
            except Exception as e:  # noqa: BLE001
                log(f'  Wikipedia: fout bij nl:{titel}: {e}')
            time.sleep(0.2)
        bron = ruw.setdefault(t['naam'], {})
        if gelukt:
            for m in maandagen:
                totaal.setdefault(weeksleutel(m), 0)
            bron['wp'] = totaal
            bron['wp_artikelen'] = titels
            ok += 1
        else:
            bron.pop('wp', None)
            log(f'  Wikipedia: geen Nederlandstalig artikel voor {t["naam"]}')
    log(f'Wikipedia (alleen Nederlandstalig): {ok} van {len(themas)} thema\'s opgehaald')
    return ok


# ---------------------------------------------------------------- Google Trends

def haal_trends(themas, maandagen, ruw, sleutel='gt', gprop=''):
    naam = 'YouTube-zoekopdrachten' if gprop == 'youtube' else 'Google Trends'
    try:
        from pytrends.request import TrendReq
    except ImportError:
        log(f'{naam}: pytrends niet geïnstalleerd, overgeslagen')
        return 0
    tijdvak = 'today 12-m'  # weekcijfers over een jaar: ook kleinere zoektermen blijven zichtbaar
    pt = TrendReq(hl='nl-NL', tz=-60, timeout=(10, 30), requests_args={'headers': {'User-Agent': UA}})
    ok, fouten_op_rij = 0, 0
    for t in themas:
        if tijd_op():
            log(f'{naam}: tijdslimiet bereikt, rest volgende ronde')
            break
        if fouten_op_rij >= 4:
            log(f'{naam}: te veel weigeringen achter elkaar, rest overgeslagen (vorige cijfers blijven staan)')
            break
        woorden = (t.get('youtube') if gprop == 'youtube' and t.get('youtube') else t.get('trends', []))[:5]
        if not woorden:
            continue
        for poging in range(3):
            try:
                pt.build_payload(woorden, timeframe=tijdvak, geo='NL', gprop=gprop)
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
                ruw.setdefault(t['naam'], {})[sleutel] = week
                ok += 1
                fouten_op_rij = 0
                break
            except Exception as e:  # noqa: BLE001
                wacht = 60 * (poging + 1)
                log(f'  {naam}: fout bij {t["naam"]} (poging {poging + 1}): {str(e)[:120]}')
                if poging < 2:
                    time.sleep(wacht)
        else:
            fouten_op_rij += 1
        time.sleep(8)
    log(f'{naam}: {ok} van {len(themas)} thema\'s opgehaald')
    return ok


def haal_trends_omvang(themas, ruw, gprop='', sleutel='gt_omvang', anker=ANKER):
    """Omvang via Google Trends: elk thema samen met dezelfde ijkterm opvragen, zodat de schaal gelijk is.
    Uitkomst = zoekinteresse van het thema als veelvoud van de ijkterm (afgelopen drie maanden)."""
    try:
        from pytrends.request import TrendReq
    except ImportError:
        return 0
    pt = TrendReq(hl='nl-NL', tz=-60, timeout=(10, 30), requests_args={'headers': {'User-Agent': UA}})
    vandaag = dt.date.today()
    naam = 'YouTube omvang' if gprop else 'Google Trends omvang'
    ok, fouten = 0, 0
    for t in themas:
        if tijd_op() or fouten >= 4:
            log(f'{naam}: gestopt (tijd of te veel weigeringen), rest volgende ronde')
            break
        woorden = [w for w in t.get('youtube' if gprop else 'trends', []) if w.lower() != anker][:4]
        if not woorden:
            continue
        oud = ruw.get(t['naam'], {}).get(sleutel) or {}
        if oud.get('anker') == anker and oud.get('vraag') == ' | '.join(woorden) and oud.get('datum') \
                and (vandaag - dt.date.fromisoformat(oud['datum'])).days < 6:
            ok += 1
            continue
        try:
            pt.build_payload([anker] + woorden, timeframe='today 3-m', geo='NL', gprop=gprop)
            df = pt.interest_over_time()
            if df is None or df.empty:
                raise ValueError('geen data')
            a_som = float(df[anker].sum())
            thema = float(df[[c for c in df.columns if c not in ('isPartial', anker)]].sum().sum())
            if a_som <= 0:
                raise ValueError('ijkterm op nul')
            ruw.setdefault(t['naam'], {})[sleutel] = {'waarde': round(thema / a_som, 4), 'anker': anker,
                                                          'vraag': ' | '.join(woorden), 'datum': vandaag.isoformat()}
            ok += 1
            fouten = 0
        except Exception as e:  # noqa: BLE001
            fouten += 1
            log(f'  {naam}: fout bij {t["naam"]}: {str(e)[:100]}')
            time.sleep(30)
        time.sleep(8)
    log(f'{naam} (ijkterm "{anker}"): {ok} van {len(themas)} thema\'s')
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
        bron = ruw.setdefault(t['naam'], {})
        vraag = ' | '.join(woorden)
        if bron.get('nw_vraag') != vraag:  # zoektermen veranderd: alle weken opnieuw tellen
            bron['nw'] = {}
            bron['nw_vraag'] = vraag
        bestaand = bron.setdefault('nw', {})
        gelukt = True
        for m in maandagen:
            k = weeksleutel(m)
            if k in bestaand and k not in altijd:
                continue
            if tijd_op():
                gelukt = False
                break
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
    if tijd_op():
        log('Nieuws via RSS: tijdslimiet bereikt, rest volgende ronde')
    log(f'Nieuws via RSS: {ok} van {len(themas)} thema\'s bijgewerkt ({verzoeken} zoekvragen)')
    return ok


# ---------------------------------------------------------------- Hulpfunctie: per week tellen met geheugen

def tel_per_week(themas, maandagen, ruw, sleutel, naam, woorden_van, tel, pauze=1.0, versie='', budget_min=None):
    """Telt per thema per week met tel(woorden, maandag); bewaart eerdere weken, vernieuwt de laatste twee."""
    ok, verzoeken, fouten = 0, 0, 0
    begin = time.monotonic()
    altijd = {weeksleutel(m) for m in maandagen[-2:]}
    for t in themas:
        woorden = woorden_van(t)
        if not woorden:
            continue
        bron = ruw.setdefault(t['naam'], {})
        vraag = ' | '.join(woorden) + versie
        if bron.get(sleutel + '_vraag') != vraag:
            bron[sleutel] = {}
            bron[sleutel + '_vraag'] = vraag
        bestaand = bron.setdefault(sleutel, {})
        gelukt = True
        for m in maandagen:
            k = weeksleutel(m)
            if k in bestaand and k not in altijd:
                continue
            if fouten >= 8 or tijd_op() or (budget_min and time.monotonic() - begin > budget_min * 60):
                gelukt = False
                break
            for poging in range(3):
                try:
                    bestaand[k] = tel(woorden, m)
                    verzoeken += 1
                    fouten = 0
                    break
                except Exception as e:  # noqa: BLE001
                    if poging == 2:
                        log(f'  {naam}: fout bij {t["naam"]} {k}: {str(e)[:120]}')
                        gelukt = False
                        fouten += 1
                    else:
                        time.sleep(20 * (poging + 1))
            time.sleep(pauze)
        if gelukt:
            ok += 1
    if fouten >= 8:
        log(f'{naam}: te veel fouten achter elkaar, rest overgeslagen')
    log(f'{naam}: {ok} van {len(themas)} thema\'s bijgewerkt ({verzoeken} zoekvragen)')
    return ok


# ---------------------------------------------------------------- Vakmedia (RSS, dagelijks verzameld)

def lees_feed(url):
    r = requests.get(url, headers={'User-Agent': UA}, timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    items = []
    atom = '{http://www.w3.org/2005/Atom}'
    for it in list(root.iter('item')) + list(root.iter(atom + 'entry')):
        titel = (it.findtext('title') or it.findtext(atom + 'title') or '').strip()
        tekst = (it.findtext('description') or it.findtext(atom + 'summary') or '')
        link = it.findtext('link') or ''
        if not link:
            l = it.find(atom + 'link')
            link = l.get('href', '') if l is not None else ''
        datum = it.findtext('pubDate') or it.findtext(atom + 'published') or it.findtext(atom + 'updated') or ''
        try:
            d = email.utils.parsedate_to_datetime(datum).date()
        except (TypeError, ValueError, IndexError):
            try:
                d = dt.date.fromisoformat(datum[:10])
            except ValueError:
                d = None
        items.append({'id': link or titel, 'tekst': schoon(titel + ' . ' + tekst), 'datum': d})
    return items


_URL = re.compile(r'https?://\S+|www\.\S+|\S+\.(?:com|nl|be|fm|io)/\S*')
_VOETTEKST = re.compile(r'[^.!?\n]*(?:privacy|cookie)[^.!?\n]*(?:policy|information|informatie|beleid|verklaring|statement|for more)[^.!?\n]*[.!?]?', re.I)


def schoon(tekst):
    """Haalt links en standaard-voetteksten (zoals 'See acast.com/privacy for more information') uit een tekst."""
    tekst = re.sub(r'<[^>]+>', ' ', str(tekst))
    tekst = _VOETTEKST.sub(' ', tekst)
    return _URL.sub(' ', tekst).lower()


def bevat_term(tekst, termen):
    """True als een van de termen als los woord (of woordgroep) in de tekst staat."""
    return any(re.search(r'(?<![\w])' + re.escape(w.lower()) + r'(?![\w])', tekst) for w in termen if len(w) >= 3)


def lees_pagina(url, pad):
    """Voor organisaties zonder RSS: leest de nieuwspagina en geeft de links naar berichten (adres bevat `pad`)."""
    r = requests.get(url, headers={'User-Agent': UA}, timeout=30)
    r.raise_for_status()
    items, gezien = [], set()
    for href, tekst in re.findall(r'<a[^>]+href="([^"#]+)"[^>]*>(.*?)</a>', r.text, flags=re.S | re.I):
        tekst = re.sub(r'<[^>]+>', ' ', tekst)
        tekst = re.sub(r'\s+', ' ', tekst).strip()
        adres = urllib.parse.urljoin(url, href)
        if pad not in adres or adres.rstrip('/') == url.rstrip('/') or len(tekst) < 15 or adres in gezien:
            continue
        gezien.add(adres)
        items.append({'id': adres, 'tekst': schoon(tekst), 'datum': None})
    return items


def haal_vakmedia(themas, ruw, sleutel='vm', lijst='vakmedia', naam='Vakmedia'):
    """Leest de feeds (of nieuwspagina's) en telt per thema per week de berichten die een zoekterm bevatten."""
    feeds = (lees('trends-bronnen.json', {}) or {}).get(lijst, [])
    opslag = ruw.setdefault('_' + lijst, {'gezien': {}, 'start': None})
    gezien = opslag['gezien']
    paginas = opslag.setdefault('paginas', [])
    vandaag = dt.date.today()
    nieuw, werkt = 0, 0
    for f in feeds:
        try:
            if f.get('pad'):
                items = lees_pagina(f['url'], f['pad'])
                if f['url'] not in paginas:  # eerste keer: wat er al staat is oud, niet meetellen
                    for it in items:
                        gezien[it['id']] = vandaag.isoformat()
                    paginas.append(f['url'])
                    werkt += 1
                    log(f'  {naam}: {f["naam"]} voor het eerst gelezen ({len(items)} berichten als bestaand gemarkeerd)')
                    continue
                for it in items:
                    it['datum'] = vandaag  # geen datum op de pagina: dag van eerste verschijnen
            else:
                items = lees_feed(f['url'])
            werkt += 1
        except Exception as e:  # noqa: BLE001
            log(f'  {naam}: feed werkt niet: {f["naam"]} ({str(e)[:80]})')
            continue
        for it in items:
            if not it['datum'] or it['id'] in gezien:
                continue
            gezien[it['id']] = it['datum'].isoformat()
            k = weeksleutel(it['datum'])
            for t in themas:
                termen = [w.lower() for w in t.get('nieuws', []) + t.get('trends', [])]
                if bevat_term(it['tekst'], termen):
                    tel = ruw.setdefault(t['naam'], {}).setdefault(sleutel, {})
                    tel[k] = tel.get(k, 0) + 1
            nieuw += 1
        time.sleep(0.5)
    if opslag.get('start_versie') != 2:
        # meten vanaf de week waarin we begonnen te verzamelen (feeds hebben geen volledige geschiedenis)
        opslag['start'] = weeksleutel(vandaag)
        opslag['start_versie'] = 2
        for t in themas:
            tel = ruw.get(t['naam'], {}).get(sleutel, {})
            for k in [k for k in tel if k < opslag['start']]:
                del tel[k]
    # oude 'gezien'-regels opruimen (ouder dan een half jaar)
    grens = (vandaag - dt.timedelta(days=190)).isoformat()
    opslag['gezien'] = {k: v for k, v in gezien.items() if v >= grens}
    log(f'{naam}: {werkt} van {len(feeds)} bronnen gelezen, {nieuw} nieuwe berichten (meten sinds {opslag["start"]})')
    return werkt


def vakmedia_reeksen(themas, maandagen, ruw, sleutel='vm', lijst='vakmedia'):
    """Vult weken zonder treffers met 0, maar alleen vanaf het moment dat we verzamelen."""
    start = (ruw.get('_' + lijst) or {}).get('start')
    if not start:
        return
    for t in themas:
        tel = ruw.setdefault(t['naam'], {}).setdefault(sleutel, {})
        for m in maandagen:
            k = weeksleutel(m)
            if k >= start:
                tel.setdefault(k, 0)


# ---------------------------------------------------------------- Bluesky

def tel_bluesky(woorden, ma):
    van = ma.isoformat() + 'T00:00:00Z'
    tot = (ma + dt.timedelta(days=7)).isoformat() + 'T00:00:00Z'
    uris = set()
    for w in woorden[:3]:
        q = f'"{w}"' if ' ' in w else w
        r = requests.get('https://api.bsky.app/xrpc/app.bsky.feed.searchPosts',
                         params={'q': q, 'lang': 'nl', 'since': van, 'until': tot, 'limit': 100, 'sort': 'latest'},
                         headers={'User-Agent': UA}, timeout=30)
        r.raise_for_status()
        for p in r.json().get('posts', []):
            uris.add(p.get('uri'))
        time.sleep(0.3)
    return len(uris)


# ---------------------------------------------------------------- OpenAlex (wetenschap)

def tel_openalex(woorden, ma):
    zo = ma + dt.timedelta(days=6)
    n = 0
    for w in woorden[:3]:
        flt = (f'title_and_abstract.search:{w.replace(",", " ")},from_publication_date:{ma.isoformat()},'
               f'to_publication_date:{zo.isoformat()},authorships.institutions.country_code:nl')  # alleen met een Nederlandse instelling
        r = requests.get('https://api.openalex.org/works', params={'filter': flt, 'per-page': 1, 'mailto': 'trendmonitor@netwerkmediawijsheid.nl'},
                         headers={'User-Agent': UA}, timeout=30)
        r.raise_for_status()
        n += r.json().get('meta', {}).get('count', 0)
        time.sleep(2.0)
    return n


# ---------------------------------------------------------------- Opkomende zoektermen (Google Trends)

def haal_opkomend(themas, ruw):
    """Vraagt per thema welke verwante zoektermen in Nederland snel stijgen (laatste 3 maanden)."""
    try:
        from pytrends.request import TrendReq
    except ImportError:
        return 0
    pt = TrendReq(hl='nl-NL', tz=-60, timeout=(10, 30), requests_args={'headers': {'User-Agent': UA}})
    opslag = ruw.setdefault('_opkomend', {})
    ok, fouten = 0, 0
    negeer = [w.lower() for w in (lees('trends-negeer.json', {}) or {}).get('woorden', [])]
    for t in themas:
        if tijd_op() or fouten >= 4:
            log('Opkomende zoektermen: gestopt (tijd of te veel weigeringen), rest volgende ronde')
            break
        woorden = t.get('trends', [])[:5]
        if not woorden:
            continue
        bekend = {w.lower() for w in t.get('trends', []) + t.get('nieuws', []) + t.get('youtube', [])}
        try:
            pt.build_payload(woorden, timeframe='today 3-m', geo='NL')
            rel = pt.related_queries() or {}
            gevonden = {}
            for kw, delen in rel.items():
                df = (delen or {}).get('rising')
                if df is None or df.empty:
                    continue
                for _, rij in df.iterrows():
                    q = str(rij.get('query', '')).strip().lower()
                    if not q or q in bekend or len(q) < 5 or any(n in q for n in negeer):
                        continue
                    gevonden[q] = max(gevonden.get(q, 0), int(rij.get('value', 0)))
            opslag[t['naam']] = [{'term': q, 'stijging': v} for q, v in sorted(gevonden.items(), key=lambda x: -x[1])[:6]]
            ok += 1
            fouten = 0
        except Exception as e:  # noqa: BLE001
            fouten += 1
            log(f'  Opkomende zoektermen: fout bij {t["naam"]}: {str(e)[:100]}')
            time.sleep(30)
        time.sleep(8)
    log(f'Opkomende zoektermen: {ok} van {len(themas)} thema\'s opgehaald')
    return ok


# ---------------------------------------------------------------- Parlement: officiële bekendmakingen (volledige tekst)

SRU_URL = 'https://repository.overheid.nl/sru'
SRU_FILTER = {'aan': True}


def vergaderjaren(ma):
    j = ma.year
    return [f'{j - 1}-{j}', f'{j}-{j + 1}']


def tel_overheid(woorden, ma):
    """Aantal Kamerstukken, Kamervragen en Handelingen in een week waarin een zoekterm voorkomt."""
    zo = ma + dt.timedelta(days=6)
    tekst = ' OR '.join(f'cql.textAndIndexes="{w}"' for w in woorden[:4])
    basis = f'c.product-area==officielepublicaties AND ({tekst}) AND dt.available>={ma.isoformat()} AND dt.available<={zo.isoformat()}'
    for poging in ('met', 'zonder'):
        q = basis
        if SRU_FILTER['aan'] and poging == 'met':
            q += ' AND (' + ' OR '.join(f'w.vergaderjaar=="{v}"' for v in vergaderjaren(ma)) + ')'
        elif poging == 'met':
            continue
        r = requests.get(SRU_URL, params={'query': q, 'maximumRecords': 1, 'startRecord': 1}, headers={'User-Agent': UA}, timeout=60)
        r.raise_for_status()
        m = re.search(r'numberOfRecords>\s*(\d+)\s*<', r.text)
        if m:
            return int(m.group(1))
        if poging == 'met' and SRU_FILTER['aan']:
            SRU_FILTER['aan'] = False
            log('  Parlement: filter op vergaderjaar niet bruikbaar, verder zonder (telt dan alle officiële publicaties)')
            continue
        diag = re.search(r'<[^>]*message>([^<]+)<', r.text)
        raise ValueError('geen aantal in antwoord' + (f': {diag.group(1)}' if diag else ''))
    raise ValueError('geen aantal in antwoord')


# ---------------------------------------------------------------- Gemeenteraden (OpenBesluitvorming)

OBV_URL = 'https://openbesluitvorming.nl/api/search'


def _obv_term(w):
    w = w.replace('"', '').strip()
    return f'"{w}"' if ' ' in w else w


def tel_gemeenteraden(woorden, ma):
    """Aantal raadsstukken, vergaderingen en moties van gemeenten, provincies en waterschappen in een week
    met een van de (hooguit twee) belangrijkste zoektermen. Per term een eigen vraag: OR wordt niet ondersteund."""
    zo = ma + dt.timedelta(days=6)
    totaal = 0
    for w in [w for w in woorden if len(w) >= 3][:2]:
        for poging in range(3):
            r = requests.get(OBV_URL, params={'query': _obv_term(w), 'dateFrom': ma.isoformat(), 'dateTo': zo.isoformat(), 'limit': 1},
                             headers={'User-Agent': UA}, timeout=60)
            if r.status_code in (429, 503):
                time.sleep(min(60, int(r.headers.get('Retry-After') or 10)) + 1)
                continue
            break
        r.raise_for_status()
        totaal += int(r.json().get('totalCount') or 0)
        time.sleep(1.1)
    return totaal


# ---------------------------------------------------------------- Politie (nieuwsberichten politie.nl)

def _datum(tekst):
    tekst = str(tekst or '')
    for fmt, n in (('%Y-%m-%d', 10), ('%d-%m-%Y', 10), ('%Y%m%d', 8)):
        try:
            return dt.datetime.strptime(tekst[:n], fmt).date()
        except ValueError:
            pass
    return None


def haal_politie(themas, maandagen, ruw):
    """Nieuwsberichten van de politie per week waarin een zoekterm voorkomt (open data van politie.nl)."""
    van = maandagen[0].strftime('%Y%m%d')
    tot = (maandagen[-1] + dt.timedelta(days=6)).strftime('%Y%m%d')
    ok, verzoeken, fouten = 0, 0, 0
    begin = time.monotonic()
    for t in themas:
        if tijd_op() or fouten >= 6 or time.monotonic() - begin > 6 * 60:
            log('Politie: gestopt (tijd of te veel fouten), rest volgende ronde')
            break
        termen = list(dict.fromkeys(w for w in t.get('nieuws', []) + t.get('trends', []) if len(w) >= 4))[:5]
        if not termen:
            continue
        gezien, dagen, gelukt = set(), {}, True
        for w in termen:
            offset = 0
            while offset < 500:
                try:
                    r = requests.get('https://api.politie.nl/v4/nieuws',
                                     params={'query': w[:100], 'fromdate': van, 'todate': tot, 'maxnumberofitems': 25, 'offset': offset},
                                     headers={'User-Agent': UA, 'Accept': 'application/json'}, timeout=60)
                    verzoeken += 1
                    if r.status_code == 204:
                        break
                    r.raise_for_status()
                    data = r.json()
                except Exception as e:  # noqa: BLE001
                    fouten += 1
                    gelukt = False
                    log(f'  Politie: fout bij {t["naam"]} ({w}): {str(e)[:120]}')
                    break
                for it in data.get('nieuwsberichten') or []:
                    uid = it.get('uid') or it.get('url') or it.get('titel')
                    d = _datum(it.get('publicatieDatum') or it.get('publicatiedatum'))
                    if uid in gezien or not d:
                        continue
                    # de zoekdienst van de politie vindt ook losse woorden ("school"): alleen tellen als de hele term erin staat
                    tekst = schoon(' . '.join([str(it.get('titel', '')), str(it.get('introductie', '')), json.dumps(it.get('alineas') or [], ensure_ascii=False)]))
                    if not bevat_term(tekst, [w]):
                        continue
                    gezien.add(uid)
                    dagen[d] = dagen.get(d, 0) + 1
                if (data.get('iterator') or {}).get('last', True):
                    break
                offset += 25
                time.sleep(0.5)
            time.sleep(0.5)
        if gelukt:
            week = per_week(dagen, maandagen)
            ruw.setdefault(t['naam'], {})['po'] = {weeksleutel(m): week.get(weeksleutel(m), 0) for m in maandagen}
            ok += 1
            fouten = 0
    log(f'Politie: {ok} van {len(themas)} thema\'s opgehaald ({verzoeken} verzoeken)')
    return ok


# ---------------------------------------------------------------- GDELT (Nederlandstalig nieuws, Engelse zoektermen)

def haal_gdelt(themas, maandagen, ruw):
    """Aantal Nederlandstalige nieuwsartikelen per week. GDELT zoekt in Engelse vertalingen, dus Engelse termen."""
    van = maandagen[0].strftime('%Y%m%d') + '000000'
    tot = (maandagen[-1] + dt.timedelta(days=6)).strftime('%Y%m%d') + '235959'
    ok, fouten = 0, 0
    begin = time.monotonic()
    for t in themas:
        if tijd_op() or fouten >= 2 or time.monotonic() - begin > 8 * 60:
            log('GDELT: gestopt (tijd of GDELT weigert verzoeken), rest volgende ronde')
            break
        woorden = [w for w in t.get('engels', []) if len(w) >= 3][:5]
        if not woorden:
            continue
        delen = [f'"{w}"' if (' ' in w or '-' in w or '.' in w) else w for w in woorden]
        q = (delen[0] if len(delen) == 1 else '(' + ' OR '.join(delen) + ')') + ' sourcelang:dutch'
        try:
            for poging in range(2):  # GDELT weigert snel (429): één keer wachten en opnieuw proberen
                r = requests.get('https://api.gdeltproject.org/api/v2/doc/doc',
                                 params={'query': q, 'mode': 'timelinevolraw', 'format': 'json', 'startdatetime': van, 'enddatetime': tot},
                                 headers={'User-Agent': UA}, timeout=60)
                if r.status_code != 429:
                    break
                time.sleep(20)
            r.raise_for_status()
            if not r.text.strip().startswith('{'):
                raise ValueError(r.text.strip()[:120])
            reeks = (r.json().get('timeline') or [])
            serie = next((s for s in reeks if 'count' in str(s.get('series', '')).lower() and 'total' not in str(s.get('series', '')).lower()), reeks[0] if reeks else None)
            dagen = {}
            for p in (serie or {}).get('data', []):
                d = dt.datetime.strptime(str(p['date'])[:8], '%Y%m%d').date()
                dagen[d] = dagen.get(d, 0) + int(p.get('value', 0))
            week = per_week(dagen, maandagen)
            bestaand = ruw.setdefault(t['naam'], {}).setdefault('gd', {})
            if ruw[t['naam']].get('gd_vraag') != q:
                bestaand.clear()
                ruw[t['naam']]['gd_vraag'] = q
            eerste = min(dagen) if dagen else None
            for m in maandagen:
                k = weeksleutel(m)
                if k in week:
                    bestaand[k] = week[k]
                elif eerste and m >= eerste:
                    bestaand[k] = 0
            ok += 1
            fouten = 0
        except Exception as e:  # noqa: BLE001
            fouten += 1
            log(f'  GDELT: fout bij {t["naam"]}: {str(e)[:120]}')
        time.sleep(12)  # GDELT staat hooguit één verzoek per 5 seconden toe; ruim nemen
    log(f'GDELT: {ok} van {len(themas)} thema\'s opgehaald')
    return ok


# ---------------------------------------------------------------- Podcasts (Podcast Index, Nederlandstalig, dagelijks verzameld)

def haal_podcasts(themas, ruw):
    """Leest de nieuwste Nederlandstalige podcastafleveringen en telt per thema per week de afleveringen met een zoekterm."""
    sleutel = os.environ.get('PODCASTINDEX_KEY', '').strip()
    geheim = os.environ.get('PODCASTINDEX_SECRET', '').strip()
    if not sleutel or not geheim:
        log('Podcasts: nog geen sleutel ingesteld (PODCASTINDEX_KEY en PODCASTINDEX_SECRET), overgeslagen')
        return 0
    import hashlib
    nu = str(int(time.time()))
    kop = {'User-Agent': UA, 'X-Auth-Key': sleutel, 'X-Auth-Date': nu,
           'Authorization': hashlib.sha1((sleutel + geheim + nu).encode()).hexdigest()}
    api = 'https://api.podcastindex.org/api/1.0'
    sinds = int(time.time()) - 3 * 86400  # drie dagen terug: dagelijkse rondes overlappen, 'gezien' voorkomt dubbel tellen
    # 1. Nederlandstalige podcasts die de laatste dagen een nieuwe aflevering hadden
    r = requests.get(f'{api}/recent/feeds', params={'max': 1000, 'lang': 'nl', 'since': sinds}, headers=kop, timeout=60)
    r.raise_for_status()
    feeds = [f for f in (r.json().get('feeds') or []) if str(f.get('language') or 'nl').lower().startswith('nl')]
    ids = [str(f['id']) for f in feeds if f.get('id')]
    # 2. de nieuwe afleveringen van die podcasts, in blokken van 200
    items = []
    for i in range(0, len(ids), 200):
        r = requests.get(f'{api}/episodes/byfeedid', params={'id': ','.join(ids[i:i + 200]), 'since': sinds, 'max': 1000, 'fulltext': ''},
                         headers=kop, timeout=60)
        r.raise_for_status()
        for it in r.json().get('items') or []:
            it.setdefault('feedLanguage', 'nl')
            items.append(it)
        time.sleep(1)
    log(f'Podcasts: {len(ids)} Nederlandstalige podcasts met nieuwe afleveringen')
    opslag = ruw.setdefault('_podcasts', {'gezien': {}, 'start': None})
    if opslag.get('versie') != 2:  # oude tellingen telden 'privacy' in standaard-voetteksten mee: opnieuw tellen
        opslag['gezien'] = {}
        opslag['versie'] = 2
        for t in themas:
            ruw.get(t['naam'], {}).pop('pc', None)
    if not opslag.get('start'):
        opslag['start'] = weeksleutel(dt.date.today())
    gezien = opslag['gezien']
    nieuw, nl = 0, 0
    for it in items:
        taal = str(it.get('feedLanguage') or it.get('language') or 'nl').lower()
        if not taal.startswith('nl'):
            continue
        nl += 1
        ident = str(it.get('id') or it.get('guid') or it.get('title'))
        if ident in gezien:
            continue
        stamp = it.get('datePublished')
        if not stamp:
            continue
        d = dt.datetime.fromtimestamp(int(stamp), dt.timezone.utc).date()
        gezien[ident] = d.isoformat()
        nieuw += 1
        tekst = schoon(str(it.get('title', '')) + ' . ' + str(it.get('description', '')))
        k = weeksleutel(d)
        if k < opslag['start']:
            continue
        for t in themas:
            termen = [w.lower() for w in t.get('nieuws', []) + t.get('trends', [])]
            if bevat_term(tekst, termen):
                pc = ruw.setdefault(t['naam'], {}).setdefault('pc', {})
                pc[k] = pc.get(k, 0) + 1
    grens = (dt.date.today() - dt.timedelta(days=190)).isoformat()
    opslag['gezien'] = {k: v for k, v in gezien.items() if v >= grens}
    log(f'Podcasts: {len(items)} recente afleveringen, waarvan {nl} Nederlandstalig, {nieuw} nieuw (meten sinds {opslag["start"]})')
    return nieuw


def podcast_reeksen(themas, maandagen, ruw):
    start = (ruw.get('_podcasts') or {}).get('start')
    if not start:
        return
    for t in themas:
        pc = ruw.setdefault(t['naam'], {}).setdefault('pc', {})
        for m in maandagen:
            k = weeksleutel(m)
            if k >= start:
                pc.setdefault(k, 0)


# ---------------------------------------------------------------- Mastodon (hashtags op mastodon.nl)

MASTODON = 'https://mastodon.nl'


def hashtags_van(t):
    """Hashtags per thema: eigen lijst 'hashtags', anders de losse woorden uit de zoektermen."""
    if t.get('hashtags'):
        return [h.lstrip('#').lower() for h in t['hashtags']][:5]
    tags = []
    for w in t.get('trends', []) + t.get('nieuws', []):
        w = w.lower().replace('-', '').replace('.', '')
        if ' ' in w or not w.isalnum() or len(w) < 4:
            continue
        if w not in tags:
            tags.append(w)
    return tags[:4]


def haal_mastodon(themas, maandagen, ruw):
    """Telt per thema per week de openbare Mastodon-berichten met een van de hashtags."""
    van = dt.datetime.combine(maandagen[0], dt.time(), dt.timezone.utc)
    ok = 0
    for t in themas:
        if tijd_op():
            log('Mastodon: tijdslimiet bereikt, rest volgende ronde')
            break
        tags = hashtags_van(t)
        if not tags:
            continue
        posts, volledig, oudste = {}, True, None
        try:
            for tag in tags:
                url = f'{MASTODON}/api/v1/timelines/tag/{urllib.parse.quote(tag)}'
                params = {'limit': 40}
                for _ in range(15):  # hooguit 600 berichten per hashtag
                    r = requests.get(url, params=params, headers={'User-Agent': UA}, timeout=30)
                    if r.status_code == 429:
                        time.sleep(60)
                        continue
                    r.raise_for_status()
                    batch = r.json()
                    if not batch:
                        break
                    klaar = False
                    for p in batch:
                        d = dt.datetime.fromisoformat(p['created_at'].replace('Z', '+00:00'))
                        if d < van:
                            klaar = True
                            continue
                        posts[p.get('uri') or p['id']] = d.date()
                        oudste = min(oudste, d.date()) if oudste else d.date()
                    if klaar:
                        break
                    params['max_id'] = batch[-1]['id']
                    time.sleep(1)
                else:
                    volledig = False  # te veel berichten: oudere weken onbekend
                time.sleep(1)
            dagen = {}
            for d in posts.values():
                dagen[d] = dagen.get(d, 0) + 1
            week = per_week(dagen, maandagen)
            uit = {}
            for m in maandagen:
                k = weeksleutel(m)
                if volledig or (oudste and m + dt.timedelta(days=6) >= oudste):
                    uit[k] = week.get(k, 0)
            ruw.setdefault(t['naam'], {})['md'] = uit
            ok += 1
        except Exception as e:  # noqa: BLE001
            log(f'  Mastodon: fout bij {t["naam"]}: {str(e)[:120]}')
    log(f'Mastodon: {ok} van {len(themas)} thema\'s opgehaald')
    return ok


# ---------------------------------------------------------------- Berekenen

def gemiddelde(xs):
    return sum(xs) / len(xs) if xs else 0


def bereken(themas, maandagen, ruw):
    global NEGEER
    NEGEER = [w.lower() for w in (lees('trends-negeer.json', {}) or {}).get('woorden', [])]
    sleutels = [weeksleutel(m) for m in maandagen]
    uit = []
    for t in themas:
        reeksen = {}
        absoluut = {}
        opbouw = {}
        for b in BRONNEN:
            data = ruw.get(t['naam'], {}).get(b, {})
            if b in GLAD:  # som van de week en de drie weken ervoor
                alle = sorted(data)
                vals = []
                for k in sleutels:
                    if k not in data:
                        vals.append(None)
                        continue
                    i = alle.index(k)
                    vals.append(sum(data[x] for x in alle[max(0, i - 3):i + 1]))
            else:
                vals = [data.get(k) for k in sleutels]
            if b in ('vm', 'mh', 'tz', 'pc') and any(v is not None for v in vals):
                # verzamelde bronnen (sinds week 51): omvang al tonen op basis van de weken die er zijn
                er = [v for v in vals if v is not None]
                absoluut[b] = round(gemiddelde(er[-1 - BASIS:]), 1)
            if vals[-1] is None:
                continue
            # Bronnen die pas kort meten (vakmedia, podcasts): vergelijk met de weken die er al zijn,
            # eerst 1 week, dan 2, ... tot het gewone gemiddelde van BASIS weken.
            beschikbaar = 0
            for v in reversed(vals):
                if v is None:
                    break
                beschikbaar += 1
            if any(v is None for v in vals[-beschikbaar:]) or beschikbaar < 2:
                continue
            n_basis = min(BASIS, beschikbaar - 1)
            if b in OMVANG_BRONNEN and b not in absoluut:
                absoluut[b] = round(gemiddelde(vals[-1 - n_basis:]), 1)  # gemiddeld per week
            nullen = sum(1 for v in vals[-1 - n_basis:-1] if v <= 0)
            if nullen > 0.3 * n_basis:
                log(f'  Berekenen: {t["naam"]} · {b} te dun ({nullen} van {n_basis} weken nul), telt niet mee')
                continue
            reeksen[b] = vals
            if n_basis < BASIS:
                opbouw[b] = n_basis
        norm = {}
        for b, vals in reeksen.items():
            n_basis = opbouw.get(b, BASIS)
            gem = gemiddelde(vals[-1 - n_basis:-1]) + 1
            norm[b] = [1.0 if v is None else min(MAX_FACTOR, (v + 1) / gem) for v in vals]  # vóór de eerste meting: neutraal
        if not reeksen:
            log(f'  Berekenen: geen bruikbare cijfers voor {t["naam"]}')
            continue
        # eerst per groep middelen (elke bron even zwaar), dan de groepen 60/40 combineren;
        # heeft een groep voor dit thema geen bruikbare bron, dan telt alleen de andere groep
        groep_index, groep_w = [], []
        for g, bronnen in GROEPEN.values():
            cats = [[b for b in leden if b in norm] for leden in categorieen(bronnen).values()]
            cats = [c for c in cats if c]  # per categorie het gemiddelde van haar bruikbare bronnen
            if cats:
                groep_index.append([gemiddelde([gemiddelde([norm[b][j] for b in c]) for c in cats]) for j in range(N_WEKEN)])
                groep_w.append(g)
        index = [sum(w * gi[j] for w, gi in zip(groep_w, groep_index)) / sum(groep_w) for j in range(N_WEKEN)]
        score = index[-1] / gemiddelde(index[-1 - BASIS:-1]) - 1
        bron_score = {b: norm[b][-1] / gemiddelde(norm[b][-1 - opbouw.get(b, BASIS):-1]) - 1 for b in reeksen}
        bevestigd = [b for b, s in bron_score.items() if abs(score) > 0.1 and s * score > 0 and abs(s) > 0.15]
        pad = []
        if score > 0.1:
            for b, vals in reeksen.items():
                if b in opbouw:
                    continue  # nog te kort gemeten voor een verspreidingspad
                basis = gemiddelde(vals[:8])
                for j in range(1, N_WEKEN):
                    if basis > 0 and vals[j] > 1.25 * basis:
                        pad.append({'bron': b, 'week': maandagen[j].isocalendar()[1]})
                        break
        deze_week = weeksleutel(dt.date.today() - dt.timedelta(days=dt.date.today().weekday()))
        lopend = {b: ruw.get(t['naam'], {}).get(b, {}).get(deze_week) for b in ('vm', 'mh', 'tz', 'pc')}
        lopend = {b: v for b, v in lopend.items() if v is not None}
        go = (ruw.get(t['naam'], {}).get('gt_omvang') or {}).get('waarde')
        if go is not None:
            absoluut['gt'] = round(100 * go, 1)  # zoekinteresse als % van de ijkterm
        yo = (ruw.get(t['naam'], {}).get('yt_omvang') or {}).get('waarde')
        if yo is not None:
            absoluut['yt'] = round(100 * yo, 1)  # YouTube-zoekinteresse als % van de ijkterm
        uit.append({
            'naam': t['naam'],
            'cluster': t['cluster'],
            'zoekwoorden': list(dict.fromkeys(w.lower() for w in t.get('trends', []) + t.get('nieuws', []) + t.get('youtube', []))),
            'index': [round(x, 3) for x in index],
            'score': round(score, 3),
            'bronnen': list(norm.keys()),
            'bevestigd': bevestigd,
            'pad': pad,
            'absoluut': absoluut,
            'opbouw': opbouw,  # bronnen die nog met minder dan BASIS weken vergelijken
            'lopend': lopend,  # lopende week tot nu toe (vakmedia en podcasts, dagelijks bijgehouden)
            'opkomend': [o for o in (ruw.get('_opkomend') or {}).get(t['naam'], []) if len(o['term']) >= 5 and not any(n in o['term'] for n in NEGEER)],
        })
    # Omvang: per bron de plaats van elk thema in de ranglijst (0 = kleinste, 1 = grootste),
    # gemiddeld over de bronnen met echte aantallen, plus Google Trends gemeten tegen een vaste ijkterm.
    # YouTube idem, met een eigen ijkterm.
    # Bronnen in dezelfde categorie (Nieuws en reguliere media) tellen samen als één: hun plaatsen worden eerst gemiddeld.
    for b in OMVANG_BRONNEN + ('gt', 'yt'):
        mee = sorted((r for r in uit if b in r['absoluut']), key=lambda r: r['absoluut'][b])
        for i, r in enumerate(mee):
            r.setdefault('_rang', {}).setdefault(CATEGORIE.get(b, b), []).append(i / (len(mee) - 1) if len(mee) > 1 else 0.5)
    for r in uit:
        rang = [gemiddelde(v) for v in r.pop('_rang', {}).values()]
        r['omvang'] = round(100 * gemiddelde(rang)) if rang else None
    return uit


def main():
    alleen_rekenen = '--rekenen' in sys.argv
    themas = lees('trends-themas.json', [])
    ruw = lees('trends-ruw.json', {}) or {}
    if '--vakmedia' in sys.argv:  # dagelijkse ronde: alleen de vakmedia-feeds verzamelen
        log(f'Vakmedia-ronde {dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")}')
        haal_vakmedia(themas, ruw)
        haal_vakmedia(themas, ruw, sleutel='mh', lijst='meldhulp', naam='Meld- en hulporganisaties')
        haal_vakmedia(themas, ruw, sleutel='tz', lijst='toezicht', naam='Toezichthouders')
        try:
            haal_podcasts(themas, ruw)
        except Exception:  # noqa: BLE001
            log('FOUT bij podcasts:\n' + traceback.format_exc()[-1500:])
        schrijf('trends-ruw.json', ruw)
        # De weekcijfers blijven die van maandag; alleen 'deze week tot nu toe' en het tijdstip worden ververst.
        uit = lees('trends.json', None)
        if uit:
            vandaag = dt.date.today()
            deze_week = weeksleutel(vandaag - dt.timedelta(days=vandaag.weekday()))
            for r in uit.get('themas', []):
                lop = {b: ruw.get(r['naam'], {}).get(b, {}).get(deze_week) for b in ('vm', 'mh', 'tz', 'pc')}
                r['lopend'] = {b: v for b, v in lop.items() if v is not None}
            uit['dagelijks'] = dt.datetime.now(dt.timezone.utc).isoformat(timespec='minutes')
            schrijf('trends.json', uit)
        return
    maandagen = laatste_weken()
    nu = dt.datetime.now(dt.timezone.utc)
    log(f'Trendmonitor-ronde {nu.isoformat(timespec="minutes")} · weken {weeksleutel(maandagen[0])} t/m {weeksleutel(maandagen[-1])} · {len(themas)} thema\'s')

    status = {}
    if not alleen_rekenen:
        stappen = [
            ('wp', lambda: haal_wikipedia(themas, maandagen, ruw)),
            ('tk', lambda: tel_per_week(themas, maandagen, ruw, 'tk', 'Parlement (officiële bekendmakingen)', lambda t: t.get('nieuws', []), tel_overheid, pauze=0.3)),
            ('vm', lambda: haal_vakmedia(themas, ruw)),
            ('mh', lambda: haal_vakmedia(themas, ruw, sleutel='mh', lijst='meldhulp', naam='Meld- en hulporganisaties')),
            ('tz', lambda: haal_vakmedia(themas, ruw, sleutel='tz', lijst='toezicht', naam='Toezichthouders')),
            ('pc', lambda: haal_podcasts(themas, ruw)),
            ('gt', lambda: haal_trends(themas, maandagen, ruw)),
            ('gt_omvang', lambda: haal_trends_omvang(themas, ruw)),
            ('yt', lambda: haal_trends(themas, maandagen, ruw, sleutel='yt', gprop='youtube')),
            ('yt_omvang', lambda: haal_trends_omvang(themas, ruw, gprop='youtube', sleutel='yt_omvang', anker=ANKER_YT)),
            ('opkomend', lambda: haal_opkomend(themas, ruw)),
            ('nw', lambda: haal_nieuws(themas, maandagen, ruw)),
            ('bs', lambda: tel_per_week(themas, maandagen, ruw, 'bs', 'Bluesky', lambda t: t.get('nieuws', []), tel_bluesky, pauze=0.5)),
            ('md', lambda: haal_mastodon(themas, maandagen, ruw)),
            ('po', lambda: haal_politie(themas, maandagen, ruw)),
            ('gr', lambda: tel_per_week(themas, maandagen, ruw, 'gr', 'Gemeenteraden (OpenBesluitvorming)', lambda t: t.get('nieuws', []), tel_gemeenteraden, pauze=0.5, versie=' | v2', budget_min=8)),
            ('oa', lambda: tel_per_week(themas, maandagen, ruw, 'oa', 'OpenAlex', lambda t: t.get('onderzoek', []), tel_openalex, pauze=3, versie=' | NL')),
            ('gd', lambda: haal_gdelt(themas, maandagen, ruw)),  # als laatste: GDELT weigert vaak en mag de rest niet ophouden
        ]
        for sleutel, stap in stappen:
            try:
                status[sleutel] = stap()
            except Exception:  # noqa: BLE001 - één bron mag de ronde nooit laten mislukken
                log(f'FOUT in bron {sleutel}:\n' + traceback.format_exc()[-1500:])
            schrijf('trends-ruw.json', ruw)  # tussenstand bewaren
            log(f'  (na {sleutel}: {round((time.monotonic() - START) / 60, 1)} min)')
        # oude weken opruimen en verdwenen thema's weghalen
        grens = weeksleutel(maandagen[-1] - dt.timedelta(days=7 * BEWAAR_WEKEN))
        namen = {t['naam'] for t in themas}
        ruw = {n: (bron if n.startswith('_') else {b: ({k: v for k, v in w.items() if k >= grens} if isinstance(w, dict) else w) for b, w in bron.items()}) for n, bron in ruw.items() if n in namen or n.startswith('_')}
        schrijf('trends-ruw.json', ruw)

    vakmedia_reeksen(themas, maandagen, ruw)
    vakmedia_reeksen(themas, maandagen, ruw, sleutel='mh', lijst='meldhulp')
    vakmedia_reeksen(themas, maandagen, ruw, sleutel='tz', lijst='toezicht')
    podcast_reeksen(themas, maandagen, ruw)
    resultaat = bereken(themas, maandagen, ruw)
    telling = {b: sum(1 for r in resultaat if b in r['bronnen']) for b in GEWICHT}
    log('Meegeteld per bron: ' + ', '.join(f'{b}={n}' for b, n in telling.items()))
    top = sorted(resultaat, key=lambda r: -r['score'])
    log('Hoogste scores: ' + '; '.join(f'{r["naam"]} {r["score"]:+.0%}' for r in top[:5]))
    log('Laagste scores: ' + '; '.join(f'{r["naam"]} {r["score"]:+.0%}' for r in top[-3:]))

    schrijf('trends.json', {
        'bijgewerkt': nu.isoformat(timespec='minutes'),
        'dagelijks': nu.isoformat(timespec='minutes'),
        'weken': [weeklabel(m) for m in maandagen],
        'gewicht': GEWICHT,
        'groepen': {k: {'gewicht': g, 'bronnen': list(b)} for k, (g, b) in GROEPEN.items()},
        'meegeteld': telling,
        'themas': resultaat,
    })
    with open(os.path.join(DATA, 'trends-log.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(LOG) + '\n')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        log('FOUT bij berekenen:\n' + traceback.format_exc()[-2000:])
        raise
    finally:
        with open(os.path.join(DATA, 'trends-log.txt'), 'w', encoding='utf-8') as f:
            f.write('\n'.join(LOG) + '\n')
