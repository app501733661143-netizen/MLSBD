# MLSBD

Movies, web series and TV series from [mlsbd.co](https://mlsbd.co/) in the Movie Capture JSON format.

**App URL:** `https://raw.githubusercontent.com/app501733661143-netizen/MLSBD/main/movies.json`

## Format

```json
{"id": "800001", "title": "...", "details": "Type: Movie\nLanguage: ...", "img": "...", "link": "...", "date": "21-Dec-2026 11:20:15pm"}
```

- Only items with an online-playable link are kept (multicloudlinks watch pages).
- Every link ends with `<Capture>`.
- Several links (qualities / episodes) use the custom-list multi-link format:
  `480p,,https://new3.multicloudlinks.com/watch/xxxx<Capture>,)720p,,https://...<Capture>`
- A single link is just the URL with `<Capture>`.
- IDs are permanent and start at **800001** (`movie_ids.json` maps mlsbd post id → our id).

## Safety

- Items are never deleted; new posts are added and changed posts are updated.
- If mlsbd.co is down, blocked by security, or returns suspicious data, the run stops and the previous `movies.json` stays as it was.

## Schedule

GitHub Actions runs every 3 hours (and manually from the Actions tab).
