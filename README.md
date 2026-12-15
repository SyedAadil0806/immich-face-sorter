# 🙂 Face Sorter for Immich

**Swipe through the unnamed people in your [Immich](https://immich.app) library – like a dating app, but for tidying up face recognition.**

After importing a big photo library, Immich finds hundreds (often thousands) of "people": your family split into several groups, plus every stranger in the background. Cleaning that up in the web UI means a lot of clicking. Face Sorter turns it into a quick phone-friendly swipe session:

| 👈 Swipe left | 👉 Swipe right | 👆 Swipe up | ↩️ Undo |
|---|---|---|---|
| Don't know them → **hidden** in Immich (kept in a *Rejected* tab, one tap restores them) | Know them → **type a name**, or tap an existing person to **merge** | Not sure → skip, asks again later | Reverses the last action – **even merges** |

<p align="center">
  <img src="docs/1-sort.png" width="200" alt="Sorting card">
  <img src="docs/2-swipe.png" width="200" alt="Swiping right">
  <img src="docs/3-name.png" width="200" alt="Name or merge, with face icons">
  <img src="docs/4-rejected.png" width="200" alt="Rejected people">
</p>

<sub>Screenshots use the built-in demo with cartoon people – no real faces.</sub>

## Features

- **Most-photographed people first**, so the people who matter get sorted first.
- **Name or merge in one step**: as you type, existing people show up with their face icon, so you can tell apart two people with the same name. Tap one to merge.
- **"Most similar faces"**: before you type, the name sheet lists the 3 named people Immich's face recognition ranks closest to this face (`GET /people?closestPersonId=`), so a person Immich split in two is one tap from being merged back. It's a ranking, not a verdict – always check the face.
- **Duplicate-name warning** before creating a second "Sara".
- **Sample strip**: each card shows up to 6 more faces of that person, so you can spot a wrong grouping before you name it.
- **Real undo**, including merges: Face Sorter remembers exactly which faces moved and splits them back out.
- **Rejected tab**: everyone you swiped left, restorable with a tap.
- **"Hide everyone in fewer than 3 / 5 / 10 photos"**: clears background strangers at once, shows how many first, re-checks their photo count right before hiding, and one Undo brings them all back. (Immich itself already leaves out unnamed people with fewer than 3 faces – its *minimum faces* setting – so on a default install the 5 and 10 buttons are the useful ones.)
- **Optional birthday** when naming.
- Works great on a phone (add it to your home screen – it's a PWA), plus arrow keys on desktop.

## Quick start

### Try the demo (no Immich needed)

```bash
git clone https://github.com/SyedAadil0806/immich-face-sorter
cd immich-face-sorter
docker compose -f compose.demo.yaml up
```

Open <http://localhost:8095> and paste any text as the API key. The demo runs a tiny fake Immich with cartoon people; restarting it resets everything.

### Use it with your Immich

1. **Create an API key** in Immich: profile picture → *Account Settings* → *API Keys* → *New API Key*, with these permissions:
   `person.read` `person.create` `person.update` `person.merge` `person.statistics` `face.read` `face.update` `asset.read` `asset.view`
2. Set `IMMICH_URL` in [`compose.yaml`](compose.yaml) and start it:
   ```bash
   mkdir -p data   # create it yourself: a folder Docker creates belongs to root, and the container runs as 1000:1000
   docker compose up -d
   ```
3. Open `http://<your-server>:8095` and paste the key. It's stored on the server only (`data/config.json`, mode 600) – the browser never sees it.
4. The first load counts photos for every person (about a minute for ~1,000 people), then start swiping.

No Docker? It's one Python file with no dependencies:

```bash
HOST=127.0.0.1 IMMICH_URL=http://localhost:2283 DATA_DIR=./data python3 app/server.py
```

## How it works

```
phone browser ──► Face Sorter (Python stdlib, ~430 lines) ──► Immich public API (with your API key)
```

- Uses **only Immich's public API** – no database access, nothing Immich-version-specific beyond the API. Tested with Immich v3.4.
- Immich has no "people sorted by photo count" endpoint, so Face Sorter counts once in the background (8 parallel requests) and caches it for 10 minutes.
- **Hide** = Immich's own "hide person" (`PUT /people`), so nothing is ever deleted.
- **Merge undo**: before merging, the IDs of all the faces being moved are saved. Undo creates a new person and moves exactly those faces back (`PUT /faces/{new person id}` with each face id).
- Face crops in the sample strip are cut out of Immich's preview images with CSS using the face bounding boxes – no image processing on the server.
- The undo history (last 100 actions) and skip list live in `data/`. If a step can't be undone any more (say the person was merged in Immich meanwhile), Undo says so and skips it instead of getting stuck.

### Tests

```bash
python3 -m unittest discover -s tests -v
```

They start `demo/mock_immich.py` and the real server on free ports and run through sorting, merging, undo and the input checks. The mock follows Immich v3.4's API where Face Sorter depends on it (faces come from `GET /faces?id=<asset>`, `PUT /faces/{person id}` moves a face, `GET /people` leaves out unnamed people below the *minimum faces* setting – `MOCK_MIN_FACES`, default 3).

## Security

Face Sorter has **no login of its own**: anyone who can open the page can rename, merge and hide people in your Immich (using your key). So:

- Keep it private – the default compose file only listens on `127.0.0.1` (without Docker, set `HOST=127.0.0.1`; the default `0.0.0.0` is for inside a container).
- POSTs must be `Content-Type: application/json`, so other websites open in your browser can't send actions to it.
- To use it from your phone, put it behind a VPN like Tailscale/WireGuard, or a reverse proxy with authentication. **Don't expose it to the internet.**
- Give the API key only the permissions listed above.

## Ideas / roadmap

- A weekly "N new faces to sort" notification
- "Is this the same person?" mode for merging duplicate named people
- Optional password

## License

[MIT](LICENSE) – not affiliated with the Immich project.
