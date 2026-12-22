# MLSBD

Movies, web series and TV series from [mlsbd.co](https://mlsbd.co/) in the Movie Capture JSON format.

**App URL:** `https://raw.githubusercontent.com/app501733661143-netizen/MLSBD/main/movies.json`

## Format

```json
{"id": "800001", "title": "...", "details": "Type: Movie\nLanguage: ...", "img": "...", "link": "...", "date": "21-Dec-2026 11:20:15pm"}
```

- Only items with an online-playable link are kept.
- **Server 1 = Pixeldrain** direct video link (no `<Capture>`), taken from the gdxfiles mirror:
  `pixeldrain.com/u/ID` → `https://pixeldrain.com/api/file/ID?download`,
  `pixeldrain.com/d/ID` → `https://pixeldrain.com/api/filesystem/ID?attach`.
- **Server 2 = multicloudlinks watch page** ending with `<Capture>` (always kept as backup).
- Example: `720p Server 1,,https://pixeldrain.com/...,)720p Server 2,,https://new3.multicloudlinks.com/watch/xxxx<Capture>`
- Pixeldrain links are re-checked every 7 days in small batches; deleted files are dropped and Server 2 stays.
- Several links (qualities / episodes) use the custom-list multi-link format:
  `480p,,https://new3.multicloudlinks.com/watch/xxxx<Capture>,)720p,,https://...<Capture>`
- A single link is just the URL with `<Capture>`.
- IDs are permanent and start at **800001** (`movie_ids.json` maps mlsbd post id → our id).

## Safety

- Items are never deleted; new posts are added and changed posts are updated.
- If mlsbd.co is down, blocked by security, or returns suspicious data, the run stops and the previous `movies.json` stays as it was.

## Schedule

GitHub Actions runs every 3 hours (and manually from the Actions tab).
