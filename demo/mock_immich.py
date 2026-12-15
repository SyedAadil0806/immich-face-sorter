#!/usr/bin/env python3
"""A tiny fake Immich server for trying Face Sorter without a real library (and for screenshots).

Serves cartoon people (generated SVGs – no real photos) through the few Immich API endpoints Face Sorter uses.
Any API key is accepted. State lives in memory, so restarting resets the demo.
Mirrors Immich v3.4 where it matters: search results list people without faces, GET /faces?id=<asset> gives the
boxes, PUT /faces/{person id} moves the face in the body, and merges report success per person.

    python3 demo/mock_immich.py            # listens on :2283 (MOCK_DELAY=0.2 slows /statistics, to test loading)
"""
import json, os, random, re, time, urllib.parse, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("PORT", "2283"))
DELAY = float(os.environ.get("MOCK_DELAY", "0"))
OLD_IMMICH = os.environ.get("MOCK_IGNORE_CLOSEST") == "1"   # act like an Immich without closestPersonId
MIN_FACES = int(os.environ.get("MOCK_MIN_FACES", "3"))   # Immich's "minimum faces" preference (default 3)
rnd = random.Random(7)
W, H = 800, 600

SKIN = ["#f1c27d", "#e0ac69", "#c68642", "#8d5524", "#ffdbac", "#d4a373"]
HAIR = ["#2c1b10", "#4a2c17", "#b55239", "#e6be8a", "#1b1b1b", "#7a7a7a", "#5b3a29"]
SHIRT = ["#5c6bc0", "#26a69a", "#ef5350", "#ffa726", "#ab47bc", "#42a5f5", "#8d6e63", "#66bb6a"]
BG = ["#d7e3fc", "#fde2e4", "#e2f0cb", "#fff1c1", "#e8dff5", "#cde7f0"]
NAMED = ["Alex", "Maya", "Omar", "Lina", "Noah", "Zara", "Ben", "Sara", "Sam"]

people, faces, assets = {}, {}, {}      # id -> dict


def new_person(name="", look=None):
    pid = str(uuid.UUID(int=rnd.getrandbits(128)))
    look = look or {"skin": rnd.choice(SKIN), "hair": rnd.choice(HAIR), "shirt": rnd.choice(SHIRT), "style": rnd.randint(0, 3),
                    "glasses": rnd.random() < 0.3}
    people[pid] = {"id": pid, "name": name, "isHidden": False, "isFavorite": False, "birthDate": None, "look": look}
    return pid


def face_svg(look, cx, cy, r):
    """One cartoon head centred at (cx, cy) with radius r."""
    s, hc = look["skin"], look["hair"]
    hair = [f'<ellipse cx="{cx}" cy="{cy - r * .35}" rx="{r * 1.05}" ry="{r * .8}" fill="{hc}"/>',
            f'<path d="M{cx - r * 1.05},{cy} Q{cx},{cy - r * 1.9} {cx + r * 1.05},{cy} L{cx + r * 1.1},{cy + r * .9} L{cx - r * 1.1},{cy + r * .9}Z" fill="{hc}"/>',
            f'<circle cx="{cx}" cy="{cy - r * 1.05}" r="{r * .45}" fill="{hc}"/><ellipse cx="{cx}" cy="{cy - r * .4}" rx="{r}" ry="{r * .7}" fill="{hc}"/>',
            f'<ellipse cx="{cx}" cy="{cy - r * .55}" rx="{r * .95}" ry="{r * .5}" fill="{hc}"/>'][look["style"]]
    g = (f'<circle cx="{cx - r * .35}" cy="{cy - r * .05}" r="{r * .22}" fill="none" stroke="#222" stroke-width="{r * .06}"/>'
         f'<circle cx="{cx + r * .35}" cy="{cy - r * .05}" r="{r * .22}" fill="none" stroke="#222" stroke-width="{r * .06}"/>'
         f'<line x1="{cx - r * .13}" y1="{cy - r * .05}" x2="{cx + r * .13}" y2="{cy - r * .05}" stroke="#222" stroke-width="{r * .06}"/>') if look["glasses"] else ""
    return (f'<ellipse cx="{cx}" cy="{cy + r * 2}" rx="{r * 1.5}" ry="{r * 1.1}" fill="{look["shirt"]}"/>' + hair +
            f'<ellipse cx="{cx}" cy="{cy + r * .05}" rx="{r * .82}" ry="{r * .95}" fill="{s}"/>'
            f'<circle cx="{cx - r * .35}" cy="{cy - r * .05}" r="{r * .09}" fill="#222"/><circle cx="{cx + r * .35}" cy="{cy - r * .05}" r="{r * .09}" fill="#222"/>'
            f'<path d="M{cx - r * .3},{cy + r * .4} Q{cx},{cy + r * .62} {cx + r * .3},{cy + r * .4}" fill="none" stroke="#7a3b2e" stroke-width="{r * .07}" stroke-linecap="round"/>' + g)


def svg(w, h, body, bg):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            f'<rect width="{w}" height="{h}" fill="{bg}"/>{body}</svg>').encode()


# ---------- build a small fake library ----------
for n in NAMED:
    new_person(n)
for _ in range(26):
    new_person("")
ids = list(people)
weight = {p: (rnd.randint(8, 30) if people[p]["name"] else rnd.choice([1, 1, 2, 2, 3, 4, 6, 9, 14, 20, 28])) for p in ids}
for p in ids:                       # every person gets their own photos …
    for _ in range(weight[p]):
        group = [p] + rnd.sample([q for q in ids[:len(NAMED)] if q != p], rnd.choice([0, 0, 1, 2]))   # friends show up in group photos
        aid = str(uuid.UUID(int=rnd.getrandbits(128)))
        assets[aid] = {"id": aid, "bg": rnd.choice(BG), "faces": []}
        slots = len(group)
        for k, q in enumerate(group):
            r = rnd.randint(55, 85) if slots > 1 else rnd.randint(85, 120)
            cx = int(W * (k + 1) / (slots + 1)) + rnd.randint(-30, 30)
            cy = rnd.randint(int(H * .35), int(H * .5))
            fid = str(uuid.UUID(int=rnd.getrandbits(128)))
            faces[fid] = {"id": fid, "assetId": aid, "person": q, "cx": cx, "cy": cy, "r": r}
            assets[aid]["faces"].append(fid)


people[ids[0]]["isFavorite"] = True     # Alex
# Immich often splits one person into several: make the 3 most photographed strangers look like Maya, Omar and Lina
for dup, orig in zip(sorted((p for p in ids if not people[p]["name"]), key=lambda p: -weight[p])[:3], ids[1:4]):
    people[dup]["look"] = dict(people[orig]["look"])


def embedding(p):
    """Stand-in for a face embedding: the cartoon look, plus a little per-person noise (as two photos of the same
    person never give identical embeddings)."""
    lk, noise = p["look"], uuid.UUID(p["id"]).int
    rgb = lambda h: [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    return rgb(lk["skin"]) + rgb(lk["hair"]) + rgb(lk["shirt"]) + [lk["style"] / 3, float(lk["glasses"])] + \
        [((noise >> (8 * i)) & 0xFF) / 255 * 0.05 for i in range(4)]


def distance(a, b):
    return sum((x - y) ** 2 for x, y in zip(embedding(a), embedding(b))) ** 0.5


def face_box(f):
    r = f["r"]
    return {"id": f["id"], "imageWidth": W, "imageHeight": H, "boundingBoxX1": int(f["cx"] - r * 1.1), "boundingBoxY1": int(f["cy"] - r * 1.3),
            "boundingBoxX2": int(f["cx"] + r * 1.1), "boundingBoxY2": int(f["cy"] + r * 1.2)}


def pub(p):
    return {k: v for k, v in p.items() if k != "look"}


def face_count(pid):
    return sum(1 for f in faces.values() if f["person"] == pid)


def listed(p):
    """GET /people leaves out unnamed people with fewer faces than the user's minimum (person.repository.ts)."""
    return p["name"] or face_count(p["id"]) >= MIN_FACES


def count(pid):
    return len({f["assetId"] for f in faces.values() if f["person"] == pid})


class Handler(BaseHTTPRequestHandler):
    def send(self, code, data, ctype="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else {}

    def route(self, method):
        path = self.path.split("?")[0]
        m = re.fullmatch(r"/api/people/([\w-]+)(/\w+)?", path)
        if method == "GET" and path == "/api/people":
            # same filters and order as person.repository.ts getAllForUser (v3.4.1)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).items()}
            flag = lambda k: None if k not in q else q[k] == "true"
            ps = [p for p in people.values() if listed(p)
                  and (flag("isFavorite") is None or p["isFavorite"] == flag("isFavorite"))
                  and (flag("isHidden") is None or p["isHidden"] == flag("isHidden"))]
            hidden = sum(p["isHidden"] for p in ps)
            if not flag("withHidden") and flag("isHidden") is None:
                ps = [p for p in ps if not p["isHidden"]]
            close = None if OLD_IMMICH else people.get(q.get("closestPersonId", ""))
            ps.sort(key=lambda p: (p["isHidden"], not p["isFavorite"], distance(p, close) if close else 0,
                                   p["name"] == "", -face_count(p["id"]), p["name"]))
            size, page = int(q.get("size", 500)), int(q.get("page", 1))
            chunk = ps[(page - 1) * size: page * size]
            return self.send(200, {"people": [pub(p) for p in chunk], "total": len(ps), "hidden": hidden,
                                   "hasNextPage": page * size < len(ps)})
        if method == "POST" and path == "/api/people":
            pid = new_person(self.body().get("name", ""))
            return self.send(201, pub(people[pid]))
        if method == "PUT" and path == "/api/people":
            res = []
            for x in self.body()["people"]:
                if x["id"] in people:
                    people[x["id"]]["isHidden"] = x.get("isHidden", people[x["id"]]["isHidden"])
                res.append({"id": x["id"], "success": x["id"] in people} | ({} if x["id"] in people else {"error": "unknown"}))
            return self.send(200, res)
        if m:
            pid, sub = m.group(1), m.group(2)
            if pid not in people:
                return self.send(404, {"message": "not found"})
            p = people[pid]
            if method == "GET" and not sub:
                return self.send(200, pub(p))
            if method == "GET" and sub == "/statistics":
                time.sleep(DELAY)
                return self.send(200, {"assets": count(pid)})
            if method == "GET" and sub == "/thumbnail":
                return self.send(200, svg(250, 250, face_svg(p["look"], 125, 112, 55), "#e8eaf0"), "image/svg+xml")
            if method == "PUT" and not sub:
                b = self.body()
                for k in ("name", "birthDate", "isHidden"):
                    if k in b:
                        p[k] = b[k]
                return self.send(200, pub(p))
            if method == "POST" and sub == "/merge":
                res = [{"id": pid, "success": True}]
                for src in self.body()["ids"]:
                    if src not in people or src == pid:
                        res.append({"id": src, "success": False, "error": "not_found"})
                        continue
                    for f in faces.values():
                        if f["person"] == src:
                            f["person"] = pid
                    people.pop(src, None)
                    res.append({"id": src, "success": True})
                return self.send(200, res)
        if method == "GET" and path == "/api/faces":
            aid = (urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("id") or [""])[0]
            if aid not in assets:
                return self.send(400, {"message": "Not found or no asset.read access"})
            return self.send(200, [{**face_box(faces[fid]), "person": pub(people[faces[fid]["person"]]) if faces[fid]["person"] in people else None}
                                   for fid in assets[aid]["faces"]])
        m = re.fullmatch(r"/api/faces/([\w-]+)", path)
        if method == "PUT" and m and m.group(1) in people:     # path = target person, body = face
            fid = self.body()["id"]
            if fid not in faces:
                return self.send(400, {"message": "Face not found"})
            faces[fid]["person"] = m.group(1)
            return self.send(200, pub(people[m.group(1)]))
        m = re.fullmatch(r"/api/assets/([\w-]+)/thumbnail", path)
        if method == "GET" and m and m.group(1) in assets:
            a = assets[m.group(1)]
            body = "".join(face_svg(people.get(faces[fid]["person"], {"look": people[ids[0]]["look"]})["look"],
                                    faces[fid]["cx"], faces[fid]["cy"], faces[fid]["r"]) for fid in a["faces"])
            return self.send(200, svg(W, H, body, a["bg"]), "image/svg+xml")
        if method == "POST" and path == "/api/search/metadata":
            b = self.body()
            want = set(b.get("personIds") or [])
            hits = [a for a in assets.values() if not want or want <= {faces[f]["person"] for f in a["faces"]}]
            size, page = int(b.get("size", 250)), int(b.get("page", 1))
            chunk = hits[(page - 1) * size: page * size]
            items = []
            for a in chunk:
                byp = {}
                for fid in a["faces"]:
                    byp.setdefault(faces[fid]["person"], []).append(face_box(faces[fid]))
                items.append({"id": a["id"], "people": [pub(people[q]) for q in byp if q in people] if b.get("withPeople") else []})
            return self.send(200, {"assets": {"items": items, "total": len(hits), "nextPage": str(page + 1) if page * size < len(hits) else None}})
        self.send(404, {"message": f"mock: {method} {path} not implemented"})

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_PUT(self):
        self.route("PUT")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"Fake Immich with {len(people)} cartoon people and {len(assets)} photos on :{PORT} (any API key works)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
