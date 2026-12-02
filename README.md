# KINK zonder gepraat

Elke nacht zet dit script alles wat [KINK](https://kink.nl/gedraaid/kink) de vorige dag draaide in een Spotify-playlist. Dubbele nummers worden overgeslagen, dus de playlist groeit alleen met nieuwe nummers.

## Hoe het werkt

1. GitHub Actions start elke nacht om 03:00 UTC (04:00 in de winter, 05:00 in de zomer) `kink_sync.py`.
2. Het script haalt de lijst van gisteren op bij `api.kink.nl/v2/played-tracks` (stream 1 = KINK).
3. Elk nummer wordt op Spotify gezocht op titel en artiest. Live-, karaoke- en coverversies krijgen minder voorrang.
4. Nummers die nog niet in de playlist staan worden toegevoegd. Wat niet gevonden wordt, staat onder "Not found on Spotify" in het log.

Er zijn geen extra Python-pakketten nodig.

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
Ga naar **Actions > Nightly KINK sync > Run workflow**. Vink eerst **dry run** aan om te zien wat er zou gebeuren, en draai hem daarna zonder. Je kunt ook een datum invullen om een oudere dag alsnog toe te voegen.

## Lokaal draaien
```bash
export SPOTIFY_CLIENT_ID=... SPOTIFY_CLIENT_SECRET=... SPOTIFY_REFRESH_TOKEN=... SPOTIFY_PLAYLIST_ID=...
python3 kink_sync.py --dry-run            # gisteren, niets wijzigen
python3 kink_sync.py 2026-12-01           # een specifieke dag
```

## Goed om te weten
- De KINK-API is niet officieel. Als KINK hun site aanpast, kan het script stoppen met werken; de Action faalt dan en GitHub stuurt je een mail.
- Andere KINK-zenders (80's, 90's, Distortion) gebruiken een ander `KINK_STREAM`-nummer. Dat is nu niet ingesteld.
