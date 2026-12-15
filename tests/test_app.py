"""End-to-end tests: the real server.py against demo/mock_immich.py, both started as subprocesses.

    python3 -m unittest discover -s tests -v

Standard library only, like the app. The mock follows Immich v3.4's API where Face Sorter depends on it.
"""
import json, os, socket, subprocess, sys, tempfile, time, unittest, urllib.error, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOTAL = 14          # unnamed people the demo lists: 26, minus those under Immich's default "minimum faces" of 3


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class App:
    """One mock Immich + one Face Sorter with a fresh data dir."""

    def __init__(self, mock_delay=0, **mock_env):
        self.data = tempfile.TemporaryDirectory()
        self.mock_port = mp = free_port()
        self.port = free_port()
        env = dict(os.environ, PORT=str(mp), MOCK_DELAY=str(mock_delay), **mock_env)
        self.mock = subprocess.Popen([sys.executable, "-I", os.path.join(ROOT, "demo", "mock_immich.py")], env=env,
                                     stdout=subprocess.DEVNULL)
        env = dict(os.environ, IMMICH_URL=f"http://127.0.0.1:{mp}", PORT=str(self.port), HOST="127.0.0.1",
                   DATA_DIR=self.data.name)
        self.app = subprocess.Popen([sys.executable, "-I", os.path.join(ROOT, "app", "server.py")], env=env,
                                    stdout=subprocess.DEVNULL)
        try:
            self.wait(lambda: self.get("/health"))
            self.wait(lambda: urllib.request.urlopen(f"http://127.0.0.1:{mp}/api/people", timeout=2))
        except BaseException:                     # don't leave the other process running if one didn't start
            self.close()
            raise

    @staticmethod
    def wait(fn, timeout=20):
        end = time.time() + timeout
        while True:
            try:
                r = fn()
                if r:
                    return r
            except (OSError, urllib.error.URLError):
                pass
            if time.time() > end:
                raise TimeoutError("not ready")
            time.sleep(0.1)

    def req(self, path, body=None, ctype="application/json"):
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        r = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, method="GET" if data is None else "POST",
                                   headers={"Content-Type": ctype} if data is not None else {})
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                raw = resp.read()
                return resp.status, json.loads(raw) if resp.headers.get_content_type() == "application/json" else raw
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def get(self, path):
        return self.req(path)[1]

    def post(self, path, body=None):
        code, j = self.req(path, {} if body is None else body)
        assert code == 200, (path, code, j)
        return j

    def immich(self, path):
        """Ask the mock directly, to check what really changed in "Immich"."""
        with urllib.request.urlopen(f"http://127.0.0.1:{self.mock_port}/api{path}", timeout=10) as r:
            return json.loads(r.read())

    def immich_put(self, path, body):
        return self._immich(path, body, "PUT")

    def immich_post(self, path, body):
        return self._immich(path, body, "POST")

    def _immich(self, path, body, method):
        r = urllib.request.Request(f"http://127.0.0.1:{self.mock_port}/api{path}", data=json.dumps(body).encode(),
                                   method=method, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=10) as resp:
            return json.loads(resp.read())

    def everyone_unnamed(self):
        """All unnamed, unhidden people with their counts (the queue only shows 5)."""
        return [p for p in self.immich("/people")["people"] if not p["name"] and not p["isHidden"]
                and (p.update(count=self.immich(f"/people/{p['id']}/statistics")["assets"]) or True)]

    def setup(self):
        self.post("/api/setup", {"apiKey": "test"})
        return self.wait(lambda: (lambda q: q if not q.get("loading") else None)(self.get("/api/queue")))

    def person(self, pid):
        for path in ("/api/named", "/api/rejected"):
            for p in self.get(path):
                if p["id"] == pid:
                    return p
        q = self.get("/api/queue")
        return next((p for p in q["next"] if p["id"] == pid), None)

    def close(self):
        for p in (self.app, self.mock):
            if p.poll() is None:
                p.terminate()
                p.wait(10)
        self.data.cleanup()


class FaceSorterTest(unittest.TestCase):
    def setUp(self):
        self.a = App()
        self.addCleanup(self.a.close)
        self.q = self.a.setup()

    def test_queue_sorted_by_photo_count(self):
        counts = [p["count"] for p in self.q["next"]]
        self.assertEqual(self.q["total"], TOTAL)
        self.assertEqual(counts, sorted(counts, reverse=True))

    def test_sample_faces_have_boxes(self):
        pid = self.q["next"][0]["id"]
        fs = self.a.get(f"/api/faces/{pid}")
        self.assertEqual(len(fs), 6)
        for f in fs:
            self.assertLess(f["x1"], f["x2"]); self.assertLess(f["y1"], f["y2"])
            self.assertEqual((f["w"], f["h"]), (800, 600))

    def test_hide_and_undo(self):
        pid = self.q["next"][0]["id"]
        self.a.post("/api/hide", {"ids": [pid]})
        self.assertTrue(self.a.person(pid)["hidden"])
        self.assertEqual(self.a.get("/api/queue")["total"], TOTAL - 1)
        self.assertEqual(self.a.post("/api/undo")["undone"], "hide")
        self.assertFalse(self.a.person(pid)["hidden"])
        self.assertEqual(self.a.get("/api/queue")["total"], TOTAL)

    def test_name_and_undo_restores_birthday(self):
        pid = self.q["next"][0]["id"]
        self.a.post("/api/name", {"id": pid, "name": "Kim", "birthDate": "1990-05-01"})
        self.a.post("/api/name", {"id": pid, "name": "Kimberly", "birthDate": "1991-06-02"})
        self.assertEqual(self.a.immich(f"/people/{pid}")["birthDate"], "1991-06-02")
        self.a.post("/api/undo")
        p = self.a.immich(f"/people/{pid}")
        self.assertEqual((p["name"], p["birthDate"]), ("Kim", "1990-05-01"))
        self.a.post("/api/undo")
        p = self.a.immich(f"/people/{pid}")
        self.assertEqual((p["name"], p["birthDate"]), ("", None))
        self.assertEqual(self.a.get("/api/queue")["total"], TOTAL)

    def test_merge_and_undo_moves_the_faces_back(self):
        src = self.q["next"][0]
        target = max(self.a.get("/api/named"), key=lambda p: p["count"])
        self.a.post("/api/merge", {"id": src["id"], "target": target["id"]})
        merged = self.a.person(target["id"])["count"]
        self.assertGreater(merged, target["count"])
        self.assertEqual(self.a.get("/api/queue")["total"], TOTAL - 1)

        r = self.a.post("/api/undo")
        self.assertEqual((r["undone"], r["failed"]), ("merge", 0))
        self.assertEqual(self.a.person(target["id"])["count"], target["count"])
        back = self.a.person(r["ids"][0])
        self.assertEqual(back["count"], src["count"])
        self.assertEqual(self.a.get("/api/queue")["total"], TOTAL)

    def test_refused_hide_is_not_cached_or_undoable(self):
        code, _ = self.a.req("/api/hide", {"ids": ["00000000-0000-4000-8000-000000000000"]})
        self.assertEqual(code, 500)
        self.assertEqual(self.a.get("/api/queue")["undo"], 0)

    def test_merge_into_self_is_refused(self):
        pid = self.q["next"][0]["id"]
        code, j = self.a.req("/api/merge", {"id": pid, "target": pid})
        self.assertEqual(code, 400)
        self.assertEqual(self.a.get("/api/queue")["undo"], 0)

    def test_skip_goes_to_the_back(self):
        first = self.q["next"][0]["id"]
        self.a.post("/api/skip", {"id": first})
        self.assertNotEqual(self.a.get("/api/queue")["next"][0]["id"], first)

    def test_default_immich_lists_nobody_under_3_photos(self):
        self.assertEqual(self.q["smallBy"], {"3": 0, "5": 3, "10": 5})
        self.assertEqual(self.a.post("/api/hide-small", {"below": 3})["hidden"], 0)
        self.assertEqual(self.a.get("/api/queue")["undo"], 0)

    def test_hide_small_is_one_undo_step_and_noop_adds_none(self):
        r = self.a.post("/api/hide-small", {"below": 5})
        self.assertEqual(r["hidden"], self.q["smallBy"]["5"])
        self.assertEqual(self.a.get("/api/queue")["undo"], 1)
        self.assertEqual(self.a.post("/api/hide-small", {"below": 5})["hidden"], 0)
        self.assertEqual(self.a.get("/api/queue")["undo"], 1)
        self.a.post("/api/undo")
        self.assertEqual(self.a.get("/api/queue")["total"], TOTAL)

    def test_hide_small_rechecks_counts(self):
        """Counts are cached; someone who got more photos since must not be hidden as a stranger."""
        victim = min(self.a.everyone_unnamed(), key=lambda p: p["count"])
        self.assertLess(victim["count"], 5)
        target = max(self.a.get("/api/named"), key=lambda p: p["count"])
        for f in self.a.get(f"/api/faces/{target['id']}"):            # 6 more faces, moved behind Face Sorter's back
            self.a.immich_put(f"/faces/{victim['id']}", {"id": f["faceId"]})
        r = self.a.post("/api/hide-small", {"below": 5})
        self.assertEqual(r["hidden"], self.q["smallBy"]["5"] - 1)
        self.assertFalse(self.a.immich(f"/people/{victim['id']}")["isHidden"])

    def test_undo_skips_a_step_that_can_never_work(self):
        a, b = self.q["next"][0]["id"], self.q["next"][1]["id"]
        self.a.post("/api/hide", {"ids": [a]})
        self.a.post("/api/hide", {"ids": [b]})
        target = self.a.get("/api/named")[0]["id"]
        self.a.immich_post(f"/people/{target}/merge", {"ids": [b]})   # b is merged away in Immich itself
        r = self.a.post("/api/undo")
        self.assertEqual((r["undone"], r["dropped"]), (None, "hide"))
        self.assertEqual(self.a.post("/api/undo")["undone"], "hide")  # the older step still works
        self.assertFalse(self.a.person(a)["hidden"])
        self.assertEqual(self.a.post("/api/undo")["undone"], None)

    def test_undo_keeps_the_step_when_immich_is_unreachable(self):
        self.a.post("/api/hide", {"ids": [self.q["next"][0]["id"]]})
        self.a.mock.terminate(); self.a.mock.wait(10)
        code, _ = self.a.req("/api/undo", {})
        self.assertGreaterEqual(code, 500)
        self.assertEqual(self.a.get("/api/queue")["undo"], 1)

    def test_looks_similar_finds_the_duplicate(self):
        # the demo's 3 most photographed strangers are Maya, Omar and Lina split off by face recognition
        names = [self.a.get(f"/api/similar/{p['id']}")[0]["name"] for p in self.q["next"][:3]]
        self.assertEqual(sorted(names), ["Lina", "Maya", "Omar"])
        for p in self.q["next"][:5]:
            sim = self.a.get(f"/api/similar/{p['id']}")
            self.assertTrue(sim and all(s["name"] for s in sim))
            self.assertNotIn("Alex", [s["name"] for s in sim])           # favourites are ranked apart: left out
        self.assertEqual(self.a.req("/api/similar/not-an-id")[0], 400)

    def test_bad_threshold(self):
        self.assertEqual(self.a.req("/api/hide-small", {"below": 1000})[0], 400)

    def test_cross_site_post_refused(self):
        for ctype in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
            code, _ = self.a.req("/api/hide-small", b'{"below": 3}', ctype)
            self.assertEqual(code, 415, ctype)
        self.assertEqual(self.a.get("/api/queue")["hidden"], 0)

    def test_invalid_input(self):
        pid = self.q["next"][0]["id"]
        for path, body in [("/api/skip", {"id": "../../server-info"}), ("/api/hide", {"ids": "x"}), ("/api/hide", {"ids": []}),
                           ("/api/name", {"id": pid, "name": "  "}), ("/api/name", {"id": pid, "name": "A", "birthDate": "soon"}),
                           ("/api/setup", {"apiKey": ""}), ("/api/undo", b"not json"), ("/api/undo", b"[1]")]:
            self.assertEqual(self.a.req(path, body)[0], 400, (path, body))
        self.assertEqual(self.a.req("/img/person/..%2F..%2Fserver-info")[0], 400)
        self.assertEqual(self.a.req(f"/img/person/{pid}")[0], 200)


class OldImmichTest(unittest.TestCase):
    def test_no_similar_suggestions_when_closest_person_is_ignored(self):
        a = App(MOCK_IGNORE_CLOSEST="1")
        self.addCleanup(a.close)
        q = a.setup()
        self.assertEqual(a.get(f"/api/similar/{q['next'][0]['id']}"), [])


class FirstLoadTest(unittest.TestCase):
    def test_queue_reports_loading_instead_of_empty(self):
        a = App(mock_delay=0.3)                   # ~35 people / 8 threads * 0.3 s: the first count takes > 1 s
        self.addCleanup(a.close)
        a.post("/api/setup", {"apiKey": "test"})
        q = a.get("/api/queue")
        self.assertTrue(q.get("loading"), q)      # used to be {"total": 0, "next": []} -> "All sorted 🎉"
        q = a.wait(lambda: (lambda q: q if not q.get("loading") else None)(a.get("/api/queue")))
        self.assertEqual(q["total"], TOTAL)


if __name__ == "__main__":
    unittest.main()
