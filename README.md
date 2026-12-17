# Trends Dashboard – Netwerk Mediawijsheid

Openbaar dashboard dat laat zien hoe campagnes en onderwerpen online leven. Eerste rubriek: **Week van de Mediawijsheid 2026**.

## Wat staat waar

| Bestand | Wat het is |
|---|---|
| `index.html` | Startpagina: "Kies een dashboard" met een tegel per dashboard |
| `trends.html` | Trendmonitor Mediawijsheid (losse pagina, zie hieronder) |
| `dashboard.html` | De dashboards zelf; `dashboard.html#wvdm2026`, `#mud`, `#mdi` of `#mmo` opent direct het juiste onderwerp |
| `data/week-van-de-mediawijsheid-2026.json` | Vermeldingen Week van de Mediawijsheid 2026 (`#wvdm2026`) |
| `data/media-ukkie-dagen.json` | Vermeldingen Media Ukkie Dagen (`#mud`) |
| `data/mediadiamant.json` | Vermeldingen MediaDiamant (`#mdi`) |
| `data/monitor-mediaopvoeding.json` | Vermeldingen Monitor Mediaopvoeding (`#mmo`) |
| `assets/logo.svg` | Logo Netwerk Mediawijsheid |
| `assets/bg-wvdm2026.jpg` | Achtergrondfoto voor de rubriek Week van de Mediawijsheid 2026 |
| `assets/dash-shim.js` | Laadt de gegevens en tekent de onderdelen (slaat verborgen vermeldingen over) |
| `beheer/index.html` | Beheerpagina: vermeldingen verbergen of handmatig toevoegen (met wachtwoord) |

## Online zetten (eenmalig)

Settings → Pages → Source: *Deploy from a branch* → branch `main`, map `/ (root)` → Save.
Het dashboard staat op `https://nmdashboard.oirik.com/` (eigen domein, ingesteld via het bestand `CNAME` en een CNAME-record bij TransIP).

## Gegevens: één bestand per monitor

Elke monitor heeft een eigen bestand in `data/` (zie de tabel hierboven). Het dashboard laadt alleen het bestand van de gekozen monitor.

- Een zoekronde voor een monitor schrijft **alleen** naar het bestand van die monitor. Het oude gezamenlijke bestand `data/vermeldingen.json` bestaat niet meer.
- Elke regel houdt het veld `onderwerp` met de naam van de monitor (bijvoorbeeld `"Media Ukkie Dagen"`).
- De `id`'s (w/a/i/f/l + nummer) zijn uniek over **alle** bestanden samen: kies een nieuw nummer dat hoger is dan het hoogste nummer met dat voorvoegsel in alle bestanden.
- Geen dubbele links binnen een bestand. Laat de velden `verborgen` en `handmatig` met rust.
- Opmaak: `json.dump(lijst, f, ensure_ascii=False, indent=0)`.
- Het veld `afbeelding` blijft altijd leeg (`""`): het dashboard toont geen foto's van derden.
- Privépersonen: het veld `bron` wordt `"Persoonlijk account"`, met de organisatie of rol tussen haakjes als die bekend is (bijv. `"Persoonlijk account (GGD Fryslân)"`). Geen namen van personen in `titel` en `samenvatting`: schrijf "de afzender" of een rol ("een onderzoeker"). Uitzondering: publieke functionarissen in hun rol (bijv. een staatssecretaris).
- De dataset van het dashboard in Claude blijft één gezamenlijke lijst van alle monitors.

## Een rubriek toevoegen

Nieuwe vermeldingen krijgen een eigen `onderwerp` en een eigen bestand in `data/`. Voeg dat bestand toe aan `BESTANDEN` in `assets/dash-shim.js` en aan `MONITORS` in `beheer/index.html`, en zet een optie in het keuzemenu en een eigen achtergrondfoto in `assets/`.

## Trendmonitor Mediawijsheid (`trends.html`)

Losse pagina, **niet** gekoppeld aan de startpagina: `https://nmdashboard.oirik.com/trends.html`. Toont één samengestelde **aandachtsindex** per thema: hoeveel meer of minder aandacht een thema krijgt dan normaal (de 10 weken ervoor).

| Bestand | Wat het is |
|---|---|
| `data/trends-themas.json` | **Zelf aanpassen**: thema's, cluster, zoekwoorden voor Google Trends (`trends`, max. 5), YouTube (`youtube`, max. 5) en nieuws (`nieuws`), Wikipedia-artikelen (`wiki`, als `nl:Titel` of `en:Titel`; er wordt alleen op de Nederlandstalige Wikipedia geteld, Engelse titels worden via de taallinks omgezet), Engelse onderzoekstermen voor OpenAlex (`onderzoek`; alleen publicaties met een Nederlandse instelling) Engelse nieuwstermen voor GDELT (`engels`) en optioneel Mastodon-hashtags (`hashtags`; anders afgeleid uit de zoektermen) |
| Bronnen zonder sleutel | Ook: gemeenteraden via OpenBesluitvorming (`openbesluitvorming.nl/api/search`) en politienieuws via `api.politie.nl/v4/nieuws`, beide met de Nederlandse `nieuws`-termen |
| `data/trends-negeer.json` | **Zelf aanpassen**: woorden die nooit in 'Nieuw opgedoken' mogen verschijnen |
| `data/trends-bronnen.json` | **Zelf aanpassen**: lijst met RSS-feeds van vakmedia |
| `data/trends.json` | Uitkomst voor de pagina (wordt automatisch geschreven) |
| `data/trends-ruw.json` | Werkbestand met de weekcijfers per bron (niet op de pagina) |
| `data/trends-log.txt` | Verslag van de laatste ronde: lees dit als er iets vreemd lijkt |
| `data/trends-duiding-week.json` | Wekelijkse duiding (`{"week": "...", "alineas": [{"kop": "...", "tekst": "..."}], "opmerking": "..."}`) |
| `data/trends-duiding.json` | Optioneel: maandelijkse duiding (`{"maand": "...", "alineas": [{"kop": "...", "tekst": "..."}]}`) |
| `scripts/trends.py` | Haalt de cijfers op en berekent de index |
| `.github/workflows/trends.yml` | Volledige ronde elke maandag 06:17; elke dag 05:43 alleen de vakmedia verzamelen; ook zodra de themalijst, de feedlijst of het script verandert |

- Weging in twee groepen, binnen een groep weegt elke categorie (bron) even zwaar, ongeacht hoeveel feeds of organisaties eronder vallen: **publiek 50%** (Google Trends, Wikipedia-paginaweergaven, YouTube-zoekopdrachten) en **professionals 50%** (nieuws en media: Google Nieuws-RSS en GDELT samen als één categorie, vakmedia-RSS, meld- en hulporganisaties, toezichthouders, podcasts (Podcast Index, Nederlandstalig), parlement via officiële bekendmakingen, gemeenteraden (OpenBesluitvorming), politie, Bluesky, Mastodon (hashtags op mastodon.nl), OpenAlex). Het script middelt eerst per groep en combineert daarna 50/50, zodat die verhouding blijft staan als een bron voor een thema wegvalt.
- **Omvang** (schakelaar op de pagina): per bron met echte aantallen (nieuws, GDELT, Wikipedia, parlement, Bluesky, vakmedia, OpenAlex) de plaats van elk thema in de ranglijst, gemiddeld tot 0–100. Google Trends telt mee via een vaste ijkterm (`ANKER` in het script, nu "bibliotheek"): elk thema wordt samen met die term opgevraagd, zodat de schaal gelijk is. YouTube telt op dezelfde manier mee, met een eigen ijkterm (`ANKER_YT`, nu "muziek").
- **Kwadrant** (derde knop): omvang (x) tegen verandering (y) per thema.
- **Nieuw opgedoken**: per thema de snel stijgende verwante zoektermen uit Google Trends (Nederland, laatste 3 maanden) die nog niet in de themalijst staan.
- **Podcasts** gebruiken een gratis sleutel van podcastindex.org, opgeslagen als GitHub-secrets `PODCASTINDEX_KEY` en `PODCASTINDEX_SECRET` (Settings → Secrets and variables → Actions). Zonder sleutel slaat het script podcasts over.
- Vakmedia en podcasts tellen pas mee als er 13 weken verzameld zijn (feeds hebben geen geschiedenis).
- Een bron die voor een thema in meer dan 3 van de 10 basisweken 0 geeft, telt voor dat thema niet mee (staat in het log). Kies dan andere zoekwoorden of een ander artikel.
- Met de hand draaien: Actions → Trendmonitor → Run workflow.

## Beheer (vermeldingen verbergen of toevoegen)

Op `https://nmdashboard.oirik.com/beheer/` kun je verkeerde vermeldingen verbergen en zelf berichten toevoegen.

- De pagina schrijft via de GitHub-API rechtstreeks naar het bestand van de gekozen monitor in `data/` (bovenaan kies je de monitor), met een eigen *fine-grained personal access token* (alleen deze repository, *Contents: Read and write*).
- Die sleutel wordt in de browser versleuteld met een zelfgekozen wachtwoord (PBKDF2 + AES-GCM) en alleen op dat apparaat bewaard. Na 30 minuten zonder activiteit vergrendelt de pagina.
- Verbergen = het veld `"verborgen": true`. De regel blijft in het bestand, zodat de automatische zoekronde hem niet opnieuw toevoegt; het dashboard telt en toont hem niet.
- Handmatig toegevoegde regels krijgen `"handmatig": true`. De zoekronde laat beide velden met rust.
