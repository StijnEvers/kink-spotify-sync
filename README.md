# Radio zonder gepraat

Dit script zet wat radiozenders draaien in een Spotify-playlist per zender. Dubbele nummers worden overgeslagen, dus elke playlist groeit alleen met nieuwe nummers.

| Zender | Playlist | Wanneer |
|---|---|---|
| KINK | KINK zonder gepraat | vandaag en gisteren |
| CREAM | CREAM zonder gepraat | vandaag en gisteren |
| NPO 3FM | 3FM zonder gepraat | de laatste ~50 nummers (3FM toont niet meer) |

De sync draait elk uur (GitHub slaat geplande runs soms over). Spotify staat maar een beperkt aantal zoekopdrachten toe, dus per run zoekt het script hooguit 150 nieuwe nummers op, eerlijk verdeeld over de zenders; de rest volgt in de volgende runs. Nummers die het al kent kosten geen zoekopdracht.

Playlists die nog niet bestaan maakt het script zelf aan (privé). Zenders staan in [`stations.json`](stations.json).

## Hoe het werkt

1. GitHub Actions start `radio_sync.py` elk uur.
2. KINK: de lijst van gisteren via `api.kink.nl/v2/played-tracks`. CREAM: de pagina's `creamradio.nl/gedraaid/<datum>`. 3FM: de laatste nummers via `npo3fm.nl/api/tracks` (soms met Spotify-link erbij).
3. Elk nummer wordt op Spotify gezocht op titel en artiest. Live-, karaoke- en coverversies krijgen minder voorrang.
4. Gevonden koppelingen (artiest + titel → Spotify-nummer) worden onthouden in een cache, zodat elk nummer maar één keer gezocht wordt. Spotify staat maar een beperkt aantal zoekopdrachten toe; wat in één run niet lukt, gaat de volgende run verder.
5. Nummers die nog niet in de playlist staan worden toegevoegd. Wat niet gevonden wordt, staat onder "Not found on Spotify" in het log.
6. Faalt één zender, dan gaan de andere gewoon door; de run wordt dan rood zodat GitHub je mailt.

Er zijn geen extra Python-pakketten nodig.

## Zender toevoegen
Voeg een blok toe aan `stations.json`. Zenders op hetzelfde platform als KINK/CREAM (te herkennen aan `api.<site>/cache/...` plaatjes en een `/gedraaid/<datum>`-pagina) werken met `"source": "angrybytes"`. NPO-zenders met `"source": "npo"` en hun `/api/tracks`-adres. Andere zenders hebben een eigen stukje code nodig.

## Eenmalige installatie

### 1. Spotify-app aanmaken
1. Ga naar <https://developer.spotify.com/dashboard> en log in met je Spotify-account.
2. Klik **Create app**. Naam en beschrijving maken niet uit.
3. Vul bij **Redirect URIs** exact in: `http://127.0.0.1:8888/callback`
4. Vink **Web API** aan en sla op.
5. Open de app > **Settings** en noteer de **Client ID** en **Client Secret**.

Spotify vereist mogelijk een Premium-account voor apps in ontwikkelmodus.

### 2. Inloggen en playlist maken (op je eigen computer)
```bash
git clone <deze repo>
cd kink-spotify-sync
python3 setup_spotify.py
```
Vul Client ID en Secret in, log in via de browser, en laat de playlist-vraag leeg om een nieuwe privé-playlist "KINK zonder gepraat" te maken (of plak de link van een bestaande playlist). Het script toont daarna vier waarden.

### 3. Waarden in GitHub zetten
In deze repo: **Settings > Secrets and variables > Actions > New repository secret**. Maak er vier aan:

| Naam | Waarde |
|---|---|
| `SPOTIFY_CLIENT_ID` | Client ID |
| `SPOTIFY_CLIENT_SECRET` | Client Secret |
| `SPOTIFY_REFRESH_TOKEN` | uit stap 2 |
| `SPOTIFY_PLAYLIST_ID` | uit stap 2 |

### 4. Testen
Ga naar **Actions > Radio sync > Run workflow**. Vink eerst **dry run** aan om te zien wat er zou gebeuren, en draai hem daarna zonder. Je kunt ook één zender kiezen, of een datum invullen om een oudere dag alsnog toe te voegen.

## Lokaal draaien
```bash
export SPOTIFY_CLIENT_ID=... SPOTIFY_CLIENT_SECRET=... SPOTIFY_REFRESH_TOKEN=... SPOTIFY_PLAYLIST_ID=...
python3 radio_sync.py --dry-run                      # alle zenders, niets wijzigen
python3 radio_sync.py --station kink 2026-12-01      # één zender, één dag
```

## Goed om te weten
- De zender-API's zijn niet officieel. Past een zender zijn site aan, dan faalt alleen die zender.
- Andere KINK-zenders (80's, 90's, Distortion) gebruiken een ander `stream`-nummer in `stations.json`.
