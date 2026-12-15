#!/usr/bin/env python3
"""Face Sorter for Immich – swipe through unnamed people.

  👈 left  = don't know them  -> hidden in Immich (see "Rejected", can be restored)
  👉 right = I know them      -> name them, or pick an existing person to merge into
  👆 up    = skip / not sure  -> goes to the back of the queue
  ↩️ undo  = reverses the last action (also merges: the moved faces are remembered)

Only uses Immich's public API with an API key that is stored server-side (data/config.json);
the browser never sees it. Python standard library only.

Env: IMMICH_URL (e.g. http://immich-server:2283), PORT (default 8095), DATA_DIR (default /data),
     HOST (listen address, default 0.0.0.0 for Docker; use 127.0.0.1 when running it directly)
"""
import json, os, re, threading, time, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

IMMICH = os.environ.get("IMMICH_URL", "http://127.0.0.1:2283").rstrip("/")
PORT = int(os.environ.get("PORT", "8095"))
HOST = os.environ.get("HOST", "0.0.0.0")
DATA = os.environ.get("DATA_DIR", "/data")
STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
CONFIG, UNDO, SKIPS = (os.path.join(DATA, f) for f in ("config.json", "undo.json", "skipped.json"))
SMALL = (3, 5, 10)                                # "hide everyone in fewer than N photos" choices
NEEDED = ["person.read", "person.create", "person.update", "person.merge", "person.statistics",
          "face.read", "face.update", "asset.read", "asset.view"]
LOCK = threading.RLock()
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class BadRequest(ValueError):
    pass


class Refused(RuntimeError):
    """Immich answered, but said no (e.g. the person no longer exists): trying again won't help."""


def uid(x):
    """Ids end up in Immich URLs, so only let real UUIDs through."""
    if not isinstance(x, str) or not UUID.fullmatch(x):
        raise BadRequest("invalid id")
    return x


def uids(xs):
    if not isinstance(xs, list) or not xs:
        raise BadRequest("ids must be a non-empty list")
    return [uid(x) for x in xs]


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, data):
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


_key = []                                     # cached so proxied images don't read config.json every time


def key():
    if not _key:
        _key.append(load(CONFIG, {}).get("apiKey"))
    return _key[0]


def set_key(k):
    save(CONFIG, {"apiKey": k})
    _key[:] = [k]


def api(method, path, body=None, k=None, raw=False, timeout=60):
    req = urllib.request.Request(IMMICH + "/api" + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"x-api-key": k or key() or "", "Accept": "application/json",
                                          **({"Content-Type": "application/json"} if body is not None else {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
        if raw:
            return data, r.headers.get("Content-Type", "image/jpeg")
        return json.loads(data) if data else None


# ---------- people cache (Immich has no "people sorted by photo count", so we count once and keep it) ----------
class People:
    def __init__(self):
        self.people, self.counts, self.loaded, self.loading, self.error = {}, {}, 0, False, None
        self.touched = set()                      # changed by an action while a refresh was running

    def refresh(self, force=False):
        with LOCK:
            if self.loading or (not force and time.time() - self.loaded < 600):
                return
            self.loading, self.touched = True, set()
        try:
            people, page = {}, 1
            while True:
                r = api("GET", f"/people?withHidden=true&size=500&page={page}")
                for p in r["people"]:
                    people[p["id"]] = p
                if not r.get("hasNextPage"):
                    break
                page += 1
            todo = [i for i in people if i not in self.counts or force]

            def stat(i):
                try:
                    return i, api("GET", f"/people/{i}/statistics")["assets"]
                except Exception:
                    return i, None                # not cached, so the next refresh tries again
            with ThreadPoolExecutor(8) as ex:
                counts = {i: n for i, n in ex.map(stat, todo) if n is not None}
            with LOCK:
                for i in self.touched:            # keep what actions did meanwhile instead of the older snapshot
                    if i in self.people:
                        people[i] = self.people[i]
                    else:
                        people.pop(i, None)
                self.counts.update(counts)
                self.people, self.loaded, self.error = people, time.time(), None
        except Exception as e:
            self.error = f"Could not load people from Immich: {e}"[:300]
            print(self.error, flush=True)
        finally:
            self.loading = False

    def set_hidden(self, ids, hidden):
        with LOCK:
            for i in ids:
                if i in self.people:
                    self.people[i]["isHidden"] = hidden
                self.touched.add(i)

    def forget(self, i):
        with LOCK:
            self.people.pop(i, None); self.counts.pop(i, None); self.touched.add(i)

    def recount(self, *ids):
        """Re-read people after a change. Best effort: the change itself already happened in Immich."""
        for i in ids:
            try:
                n, p = api("GET", f"/people/{i}/statistics")["assets"], api("GET", f"/people/{i}")
                with LOCK:
                    self.counts[i], self.people[i] = n, p
                    self.touched.add(i)
            except urllib.error.HTTPError as e:
                if e.code in (400, 404):          # merged away / gone
                    self.forget(i)
            except Exception as e:
                print(f"recount {i}: {e}", flush=True)

    def count_now(self, ids):
        """Fresh photo counts (the cache only counts people it hasn't seen before). Missing = couldn't ask."""
        def stat(i):
            try:
                return i, api("GET", f"/people/{i}/statistics")["assets"]
            except Exception:
                return i, None
        with ThreadPoolExecutor(8) as ex:
            got = {i: n for i, n in ex.map(stat, ids) if n is not None}
        with LOCK:
            self.counts.update(got)
        return got

    def slim(self, p):
        return {"id": p["id"], "name": p["name"], "hidden": p["isHidden"], "count": self.counts.get(p["id"], 0)}


PEOPLE = People()


def queue(min_count=1):
    skipped = load(SKIPS, [])
    with LOCK:
        unnamed = [p for p in PEOPLE.people.values() if not p["name"] and not p["isHidden"] and PEOPLE.counts.get(p["id"], 0) >= min_count]
    rank = {i: n for n, i in enumerate(skipped)}
    unnamed.sort(key=lambda p: (p["id"] in rank, rank.get(p["id"], 0), -PEOPLE.counts.get(p["id"], 0)))
    return unnamed


def faces_of(person_id, limit):
    """Faces (with boxes) of one person in up to `limit` photos, newest first – used for the sample strip and to undo merges.

    Immich v3 search results list the people in a photo but not their faces, so the search only finds the photos;
    the face ids and boxes come from GET /faces?id=<asset id>."""
    assets, page = [], 1
    while len(assets) < limit:
        a = api("POST", "/search/metadata", {"personIds": [person_id], "size": min(250, max(limit, 6)), "page": page})["assets"]
        assets += [x["id"] for x in a["items"]]
        if not a.get("nextPage"):
            break
        page = int(a["nextPage"])

    def boxes(asset_id):
        return [{"faceId": f["id"], "assetId": asset_id, "w": f["imageWidth"], "h": f["imageHeight"],
                 "x1": f["boundingBoxX1"], "y1": f["boundingBoxY1"], "x2": f["boundingBoxX2"], "y2": f["boundingBoxY2"]}
                for f in api("GET", f"/faces?id={asset_id}") if (f.get("person") or {}).get("id") == person_id]
    with ThreadPoolExecutor(8) as ex:
        return [f for fs in ex.map(boxes, assets[:limit]) for f in fs]


def similar(pid, want=3, pages=3):
    """Named people whose face looks most like this one, best first ("looks similar" in the name sheet).

    GET /people?closestPersonId= sorts by face-embedding distance, but only after hidden-ness and favourites, and
    it returns no distance. So: ask for non-favourites only, keep the named ones, and trust the order only if the
    person itself comes first (distance 0). An Immich that ignores the parameter fails that check, so we show
    nothing rather than random people labelled "looks similar"."""
    named, first, page = [], None, 1
    while page <= pages and len(named) < want:
        r = api("GET", f"/people?closestPersonId={pid}&isFavorite=false&size=100&page={page}")
        for p in r["people"]:
            first = first or p["id"]
            if p["name"] and p["id"] != pid:
                named.append(p["id"])
        if not r.get("hasNextPage"):
            break
        page += 1
    if first != pid:
        return []
    with LOCK:
        return [PEOPLE.slim(PEOPLE.people[i]) for i in named[:want] if i in PEOPLE.people]


def push_undo(entry):
    with LOCK:
        u = load(UNDO, [])
        u.append({**entry, "at": time.time()})
        save(UNDO, u[-100:])


# ---------- actions ----------
def act_hide(ids, hidden=True, log=True):
    """Hide/unhide in chunks; returns the ids Immich actually changed (it answers 200 with success per person)."""
    done = []
    for n in range(0, len(ids), 200):
        res = api("PUT", "/people", {"people": [{"id": i, "isHidden": hidden} for i in ids[n:n + 200]]}) or []
        done += [r["id"] for r in res if r.get("success")]
    if not done:
        raise Refused(f"Immich did not {'hide' if hidden else 'unhide'} anyone")
    PEOPLE.set_hidden(done, hidden)
    if log:
        push_undo({"type": "hide" if hidden else "unhide", "ids": done})
    return done


def act_name(pid, name, birth=None):
    old = PEOPLE.people.get(pid, {})
    body = {"name": name}
    if birth:
        body["birthDate"] = birth
    api("PUT", f"/people/{pid}", body)
    push_undo({"type": "name", "id": pid, "oldName": old.get("name", ""), "oldBirth": old.get("birthDate")})
    PEOPLE.recount(pid)


def act_merge(src, target):
    faces = [f["faceId"] for f in faces_of(src, 100000)]          # remember exactly which faces move
    srcp = PEOPLE.people.get(src, {})
    res = api("POST", f"/people/{target}/merge", {"ids": [src]}) or []
    r = next((x for x in res if x.get("id") == src), {})
    if not r.get("success"):                                      # Immich answers 200 even when a merge fails
        raise RuntimeError(f"Immich could not merge these people ({r.get('error') or 'no result'})")
    push_undo({"type": "merge", "src": src, "target": target, "faces": faces, "srcName": srcp.get("name", ""),
               "srcCount": PEOPLE.counts.get(src, 0)})
    PEOPLE.forget(src)
    PEOPLE.recount(target)


def undo():
    with LOCK:
        u = load(UNDO, [])
        if not u:
            return {"undone": None}
        e = u.pop()
        save(UNDO, u)
    try:
        return undo_entry(e)
    except Exception as x:
        if permanent(x):                                         # can never work (e.g. person gone): drop the step,
            return {"undone": None, "dropped": e["type"], "error": str(x)[:200]}   # or it blocks every older one
        with LOCK:                                               # Immich unreachable / timeout: keep it for a retry
            u = load(UNDO, [])
            u.append(e)
            save(UNDO, u[-100:])
        raise


def permanent(x):
    if isinstance(x, (Refused, BadRequest)):
        return True
    return isinstance(x, urllib.error.HTTPError) and x.code in (400, 404, 409, 410, 422)


def undo_entry(e):
    t = e["type"]
    if t in ("hide", "unhide"):                                  # (counts don't change, so no recount)
        done = act_hide(e["ids"], hidden=(t == "unhide"), log=False)
        return {"undone": t, "ids": done, "failed": len(e["ids"]) - len(done)}
    if t == "name":
        api("PUT", f"/people/{e['id']}", {"name": e["oldName"], "birthDate": e.get("oldBirth")})   # also restores an old birthday
        PEOPLE.recount(e["id"])
        return {"undone": "name", "ids": [e["id"]]}
    if t == "merge":                                             # split the merged faces back into a new person
        new = api("POST", "/people", {"name": e.get("srcName", "")})
        def move(fid):                                           # PUT /faces/{person id} {"id": face id}
            try:
                api("PUT", f"/faces/{new['id']}", {"id": fid})
                return True
            except Exception:
                return False
        with ThreadPoolExecutor(6) as ex:
            moved = sum(ex.map(move, e["faces"]))
        PEOPLE.recount(new["id"], e["target"])
        return {"undone": "merge", "ids": [new["id"]], "failed": len(e["faces"]) - moved}
    return {"undone": None}


# ---------- HTTP ----------
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"                 # keep-alive: a card loads ~8 images, saves a handshake for each
    timeout = 60                                  # ... and idle connections don't hold a thread forever

    def handle(self):
        try:
            super().handle()
        except ConnectionError:                   # browser dropped an idle keep-alive connection: nothing to log
            pass

    def send(self, code, data, ctype="application/json", cache=None):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache or "no-store")
            if code >= 400:                       # the request body may be unread: don't reuse the connection
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):   # the browser went away (e.g. swiped past an image)
            self.close_connection = True

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 <= n <= 1 << 20:
            raise BadRequest("bad Content-Length")
        try:
            b = json.loads(self.rfile.read(n) or b"{}") if n else {}
        except ValueError:
            raise BadRequest("invalid JSON") from None
        if not isinstance(b, dict):
            raise BadRequest("expected a JSON object")
        return b

    def static(self, name, ctype):
        with open(os.path.join(STATIC, name), "rb") as f:
            self.send(200, f.read(), ctype, "no-cache")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html"):
                return self.static("index.html", "text/html; charset=utf-8")
            if u.path == "/manifest.webmanifest":
                return self.static("manifest.webmanifest", "application/manifest+json")
            if u.path == "/icon.svg":
                return self.static("icon.svg", "image/svg+xml")
            if u.path == "/health":
                return self.send(200, {"ok": True})
            if u.path == "/api/status":
                if not key():
                    return self.send(200, {"setup": True, "needed": NEEDED})
                threading.Thread(target=PEOPLE.refresh, daemon=True).start()
                return self.send(200, {"setup": False, "loading": not PEOPLE.loaded, "undo": len(load(UNDO, []))})
            if not key():
                return self.send(401, {"error": "setup needed"})
            if u.path == "/api/queue":
                if not PEOPLE.loaded:                     # first count still running (or failed): the page polls
                    threading.Thread(target=PEOPLE.refresh, daemon=True).start()
                    return self.send(200, {"loading": True, "error": PEOPLE.error, "undo": len(load(UNDO, []))})
                mn = int((qs.get("min") or ["1"])[0])
                q = queue(mn)
                with LOCK:
                    named = sum(1 for p in PEOPLE.people.values() if p["name"] and not p["isHidden"])
                    hidden = sum(1 for p in PEOPLE.people.values() if p["isHidden"])
                small = {n: sum(1 for p in q if PEOPLE.counts.get(p["id"], 0) < n) for n in SMALL}
                return self.send(200, {"total": len(q), "named": named, "hidden": hidden, "small": small[3], "smallBy": small,
                                       "undo": len(load(UNDO, [])), "next": [PEOPLE.slim(p) for p in q[:5]]})
            if u.path == "/api/named":
                with LOCK:
                    ps = [PEOPLE.slim(p) for p in PEOPLE.people.values() if p["name"]]
                return self.send(200, sorted(ps, key=lambda p: (p["name"].lower(), -p["count"])))
            if u.path == "/api/rejected":
                with LOCK:
                    ps = [PEOPLE.slim(p) for p in PEOPLE.people.values() if p["isHidden"]]
                return self.send(200, sorted(ps, key=lambda p: -p["count"]))
            if u.path.startswith("/api/similar/"):
                try:
                    return self.send(200, similar(uid(u.path[len("/api/similar/"):])))
                except BadRequest:
                    raise
                except Exception as e:                    # optional extra: never break naming over it
                    print(f"similar: {e}", flush=True)
                    return self.send(200, [])
            if u.path.startswith("/api/faces/"):
                return self.send(200, faces_of(uid(u.path[len("/api/faces/"):]), 6))
            if u.path.startswith("/img/person/"):
                data, ct = api("GET", f"/people/{uid(u.path[len('/img/person/'):])}/thumbnail", raw=True)
                return self.send(200, data, ct, "private, max-age=600")
            if u.path.startswith("/img/asset/"):
                data, ct = api("GET", f"/assets/{uid(u.path[len('/img/asset/'):])}/thumbnail?size=preview", raw=True)
                return self.send(200, data, ct, "private, max-age=86400")
            self.send(404, {"error": "not found"})
        except BadRequest as e:
            self.send(400, {"error": str(e)})
        except urllib.error.HTTPError as e:
            self.send(502, {"error": f"Immich said {e.code}: {e.read()[:200].decode(errors='replace')}"})
        except Exception as e:
            self.send(500, {"error": str(e)[:300]})

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        # No login, so at least stop other websites from posting here: a cross-site request can't send
        # Content-Type: application/json without a CORS preflight, which this server never approves.
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            return self.send(415, {"error": "expected Content-Type: application/json"})
        try:
            b = self.body()
            if u.path == "/api/setup":
                k = (b.get("apiKey") or "").strip()
                if not k:
                    raise BadRequest("Paste an API key first")
                try:
                    api("GET", "/people?size=1", k=k)
                    api("POST", "/search/metadata", {"size": 1}, k=k)
                except urllib.error.HTTPError as e:
                    return self.send(400, {"error": f"Immich refused this key ({e.code}). Give it these permissions: " + ", ".join(NEEDED)})
                set_key(k)
                threading.Thread(target=PEOPLE.refresh, args=(True,), daemon=True).start()
                return self.send(200, {"ok": True})
            if not key():
                return self.send(401, {"error": "setup needed"})
            if u.path == "/api/hide":
                act_hide(uids(b.get("ids")), True)
            elif u.path == "/api/unhide":
                act_hide(uids(b.get("ids")), False)
            elif u.path == "/api/name":
                name = str(b.get("name") or "").strip()[:80]
                birth = b.get("birthDate") or None
                if not name:
                    raise BadRequest("name is empty")
                if birth is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(birth)):
                    raise BadRequest("birthDate must be YYYY-MM-DD")
                act_name(uid(b.get("id")), name, birth)
            elif u.path == "/api/merge":
                src, target = uid(b.get("id")), uid(b.get("target"))
                if src == target:
                    raise BadRequest("can't merge a person into themselves")
                act_merge(src, target)
            elif u.path == "/api/skip":
                i = uid(b.get("id"))
                with LOCK:
                    s = [x for x in load(SKIPS, []) if x != i] + [i]
                    save(SKIPS, s[-2000:])
            elif u.path == "/api/hide-small":
                below = b.get("below", 3)
                if below not in SMALL:
                    raise BadRequest(f"below must be one of {SMALL}")
                cand = [p["id"] for p in queue(1) if PEOPLE.counts.get(p["id"], 0) < below]
                fresh = PEOPLE.count_now(cand)            # someone may have more photos by now: don't hide them
                ids = [i for i in cand if fresh.get(i, below) < below]
                if not ids:                               # nothing to hide: don't add an empty undo step
                    return self.send(200, {"ok": True, "hidden": 0})
                return self.send(200, {"ok": True, "hidden": len(act_hide(ids, True))})
            elif u.path == "/api/undo":
                return self.send(200, undo())
            elif u.path == "/api/refresh":
                PEOPLE.refresh(force=True)
                if PEOPLE.error:
                    return self.send(502, {"error": PEOPLE.error})
            else:
                return self.send(404, {"error": "not found"})
            self.send(200, {"ok": True})
        except BadRequest as e:
            self.send(400, {"error": str(e)})
        except urllib.error.HTTPError as e:
            self.send(502, {"error": f"Immich said {e.code}: {e.read()[:200].decode(errors='replace')}"})
        except Exception as e:
            self.send(500, {"error": str(e)[:300]})

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    os.makedirs(DATA, exist_ok=True)
    print(f"Face Sorter on {HOST}:{PORT} -> {IMMICH}", flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
