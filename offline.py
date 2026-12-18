"""Transporte simulado para testar tudo offline, sem tocar na rede.

Serve as fixtures de fixtures/ no lugar das APIs da GGG e imita:
  - o formato de resposta do stash legado e do OAuth;
  - /data/stats e /data/static do trade;
  - search + fetch + exchange com preços de fixtures/trade/prices.json
    (ou preços pseudoaleatórios determinísticos para o que não estiver lá);
  - headers X-Rate-Limit-* e um 429 com Retry-After na 4ª busca, para
    exercitar a fila/limiter.
"""
import hashlib
import json
import os
import time
import urllib.parse


def _h(s):
    return int(hashlib.md5(s.encode()).hexdigest()[:8], 16)


class OfflineTransport:
    def __init__(self, fixtures, cfg):
        self.dir = fixtures
        self.cfg = cfg
        self.searches = {}   # search id -> chave de preço
        self.hits = {}       # bucket -> [timestamps]
        self.n_search = 0
        self.sent_429 = False
        with open(os.path.join(fixtures, "trade", "prices.json"), encoding="utf-8") as f:
            self.prices = json.load(f)

    def _load(self, *parts):
        with open(os.path.join(self.dir, *parts), encoding="utf-8") as f:
            return json.load(f)

    def _rl_headers(self, bucket, mx=5, period=10):
        now = time.time()
        ts = [t for t in self.hits.get(bucket, []) if now - t < period] + [now]
        self.hits[bucket] = ts
        return {"X-Rate-Limit-Policy": "offline-%s" % bucket, "X-Rate-Limit-Rules": "Ip",
                "X-Rate-Limit-Ip": "%d:%d:60" % (mx, period),
                "X-Rate-Limit-Ip-State": "%d:%d:0" % (len(ts), period)}

    def request(self, method, url, body=None, headers=None):
        u = urllib.parse.urlparse(url)
        path = urllib.parse.unquote(u.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        parts = [p for p in path.split("/") if p]

        # ---------- stash legado
        if "get-stash-items" in path:
            idx = int(q.get("tabIndex", 0))
            fn = os.path.join(self.dir, "legacy", "tab_%d.json" % idx)
            if not os.path.exists(fn):
                return 404, {}, None
            data = self._load("legacy", "tab_%d.json" % idx)
            meta = self._load("legacy", "tabs.json")
            out = {"numTabs": len(meta["tabs"]), "items": data["items"]}
            if q.get("tabs") == "1":
                out["tabs"] = meta["tabs"]
            return 200, self._rl_headers("legacy", 30, 60), out

        # ---------- stash OAuth: /stash[/realm]/league[/id[/sub]]
        if parts and parts[0] == "stash":
            rest = parts[1:]
            if self.cfg["stash"]["oauth"].get("realm"):
                rest = rest[1:]
            rest = rest[1:]  # liga
            hdr = self._rl_headers("oauth", 30, 60)
            if not rest:
                return 200, hdr, self._load("oauth", "list.json")
            fn = "stash_%s.json" % "_".join(rest)
            if not os.path.exists(os.path.join(self.dir, "oauth", fn)):
                return 404, hdr, None
            return 200, hdr, self._load("oauth", fn)

        # ---------- trade
        if "data" in parts:
            return 200, {}, self._load("trade", "%s.json" % parts[-1])

        if "search" in parts and method == "POST":
            self.n_search += 1
            if self.n_search == 4 and not self.sent_429:
                self.sent_429 = True
                return 429, {"Retry-After": "1", "X-Rate-Limit-Rules": "Ip",
                             "X-Rate-Limit-Ip": "5:10:60", "X-Rate-Limit-Ip-State": "6:10:1"}, None
            qq = body["query"]
            acct = qq.get("filters", {}).get("trade_filters", {}).get("filters", {}).get("account")
            if acct:  # busca da fonte "trade": anúncios da conta
                ids = [r["id"] for r in self._load("trade", "account_listings.json")["result"]]
                return 200, self._rl_headers("search"), {"id": "acctq", "result": ids, "total": len(ids)}
            key = qq.get("name") or qq.get("type") or "?"
            sid = "off%08x" % _h(json.dumps(qq, sort_keys=True))
            self.searches[sid] = (key, qq)
            offers = self._offers(key, qq)
            ids = ["%s-%d" % (sid, i) for i in range(len(offers))]
            return 200, self._rl_headers("search"), {"id": sid, "result": ids, "total": len(ids) * 3}

        if "fetch" in parts:
            sid = q.get("query")
            if sid == "acctq":
                want = set(parts[-1].split(","))
                res = [r for r in self._load("trade", "account_listings.json")["result"] if r["id"] in want]
                return 200, self._rl_headers("fetch", 12, 4), {"result": res}
            key, qq = self.searches.get(sid, ("?", {}))
            offers = self._offers(key, qq)
            ids = parts[-1].split(",")
            res = []
            for i, _ in enumerate(ids):
                amt, cur = offers[i % len(offers)]
                res.append({"id": ids[i], "listing": {"price": {"type": "~price", "amount": amt, "currency": cur}}})
            return 200, self._rl_headers("fetch", 12, 4), {"result": res}

        if "exchange" in parts and method == "POST":
            want = body["query"]["want"][0]
            unit = self.prices["exchange"].get(want)
            if unit is None:
                return 200, self._rl_headers("exchange"), {"id": "x" + want, "result": {}, "total": 0}
            result = {}
            for i in range(8):
                f = 1 + ((_h(want + str(i)) % 21) - 10) / 100.0  # ±10%
                if unit >= 1:
                    pay, get = round(unit * f, 1), 1
                else:
                    pay, get = 1, round(1 / (unit * f), 1)
                result["%s%d" % (want, i)] = {"listing": {"offers": [{
                    "exchange": {"currency": "exalted", "amount": pay},
                    "item": {"currency": want, "amount": get, "stock": 100}}]}}
            return 200, self._rl_headers("exchange"), {"id": "x" + want, "result": result, "total": 8}

        return 404, {}, None

    def _offers(self, key, qq):
        if key in self.prices["search"]:
            return [tuple(o) for o in self.prices["search"][key]]
        if key in self.prices.get("no_offers", []):
            return []
        # determinístico: 5 ofertas em torno de um valor derivado do nome
        base = 1 + _h(key) % 40
        return [(base + i, "exalted") for i in range(5)]
