# Candid Image Review

Review Made Goods' approved Candid UGC by several tags at once, mark images Keep or Remove
for each site placement (for example `living_room + seating`), and record the photographer.

- **Tag filter:** Must have all (AND), at least one (OR), Exclude (NOT), plus presets for the
  wall-candid sections (Category, Palette, Material) and hints for variant spellings
  (`grey`/`gray`, `living_room`/`living-room`).
- **Shared marks:** Keep/Remove and notes are saved per placement and shared with the team.
  Export the removal list as CSV.
- **Tag QC:** in an image's detail view, flag wrong tags to remove and add missing ones. Changes
  are saved per image and shared with the team, and can be exported as CSV. The app doesn't
  write to Candid; each change clears once Candid's feed shows it.
- **Date range:** posted Between two dates, Before a date or After a date, on the post date Candid
  gives each image (the same date Newest/Oldest sorts by), with Last 30 days, Last 90 days, This
  year, Last year and Over a year old shortcuts.
  It works together with every other filter, and **Clear filter** clears it too.
- **Photographer credit:** read from the caption (📸, Photo by, Photography:, Shot by, …),
  or entered by the team.

## How it works

| Path | What it does |
| --- | --- |
| `index.html` | The whole interface. Images load from Candid's CDN (`?w=` picks the size). |
| `api/catalog.py` | Serves the catalog from the shared feed copy. `?refresh=1` reads Candid now (at most every 5 minutes). |
| `lib/feedcache.py` | Keeps one shared copy of the feed in Redis, read from Candid at most every 15 minutes. Backs off when Candid answers 429. |
| `api/state.py` | Reads and writes the team's marks. Needs the team password. |
| `lib/candid.py` | Fetches and shapes the feed, 2 pages at a time. `python3 lib/candid.py` prints counts. |
| `lib/photographer.py` | Finds the photographer credit in a caption. |
| `lib/store.py` | Keeps marks in Upstash Redis (or `.local-state.json` when run locally). |
| `seed.json` | Marks carried over from the first version of the app, loaded once. |

## How the feed is cached

Candid limits how often it can be read, so the app never reads it per visitor:

- One copy of the catalog is kept in Upstash Redis (gzipped, in chunks) and shared by every
  function. It's served as is for 15 minutes; after that the next request reads Candid again
  while everyone else keeps getting the old copy. Vercel's edge keeps each answer 5 minutes too.
- If Candid answers 429 or fails, the old copy is served and Candid isn't called again until
  its `Retry-After` passes (or a back-off of 2, 4, 8… minutes, up to an hour).
- **Refresh** in the header reads Candid now, at most once every 5 minutes.
- Locally, without the Upstash variables, the copy is kept in memory.

## Vercel setup

1. Import this repo as a Vercel project (no framework, no build command).
2. **Storage → Upstash for Redis**: create a free database and connect it to the project.
   This adds `KV_REST_API_URL` and `KV_REST_API_TOKEN`.
3. **Settings → Environment Variables**: add `TEAM_PASSWORD` (the password the team types in).
4. Redeploy so the new variables take effect.

## Run locally

```bash
python3 dev_server.py
```

Then open http://localhost:3000 and sign in with the password `dev`. Python 3.9+ and no
packages needed.
