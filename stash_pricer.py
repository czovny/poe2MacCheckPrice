#!/usr/bin/env python3
"""Precificador do baú (stash) do PoE2. Protótipo, só stdlib (Python 3.9).

Fluxo:
  1. lê as abas do baú (legacy/POESESSID, OAuth oficial ou arquivos JSON locais);
  2. converte cada item (JSON) numa consulta de trade:
       - único          -> nome + base
       - currency e cia -> bulk exchange (cotação em exalted)
       - raro           -> base + mods (via /data/stats)
       - normal/mágico  -> pulado (pouco valor)
  3. consulta a API de trade numa fila espaçada, respeitando X-Rate-Limit-* e
     Retry-After, com cache em disco (TTL configurável);
  4. imprime uma tabela ordenada por valor e grava CSV + JSON em output/.

Uso:
  ./start.sh scan               # varredura sob demanda (uma vez)
  ./start.sh scan --offline       # tudo contra fixtures/, sem rede
  ./start.sh scan --tabs 0,3         # só essas abas (índice)
  ./start.sh scan --watch 60         # modo contínuo opcional (mínimo 30 min)
"""
import argparse
import csv
import hashlib
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
CONFIG_EXAMPLE = os.path.join(HERE, "config.example.json")
FIXTURES = os.path.join(HERE, "fixtures")

# frameType do JSON de item da GGG
FRAME = {0: "Normal", 1: "Magic", 2: "Rare", 3: "Unique", 4: "Gem", 5: "Currency",
         6: "DivinationCard", 7: "Quest", 8: "Prophecy", 9: "Foil", 10: "SupporterFoil"}


def session_cookie(cfg):
    """POESESSID opcional: topo do config ou stash.legacy. Nunca é impresso."""
    v = cfg.get("poesessid") or cfg["stash"].get("legacy", {}).get("poesessid") or ""
    return {"Cookie": "POESESSID=" + v} if v else {}


def load_config(path=CONFIG_PATH):
    if not os.path.exists(path):
        path = CONFIG_EXAMPLE
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------
# Log colorido (copiado do overlay)
# --------------------------------------------------------------------------

_TTY = sys.stdout.isatty()


def _c(code, text):
    return "\033[%sm%s\033[0m" % (code, text) if _TTY else text


_KINDS = {
    "info": ("36", "•"),
    "item": ("33;1", "⧉"),
    "api": ("34", "→"),
    "ok": ("32;1", "✔"),
    "warn": ("33", "⚠"),
    "err": ("31;1", "✖"),
    "wait": ("35", "⏳"),
}


_LOGFILE = None  # espelho do log em output/last-run.log (sem cores; cookie/token nunca são logados)
DIAG = {}         # diagnóstico da varredura, gravado no JSON de saída


def log(msg, kind="info"):
    color, icon = _KINDS.get(kind, _KINDS["info"])
    ts = _c("2", time.strftime("%H:%M:%S"))
    print("%s %s %s" % (ts, _c(color, icon), msg), flush=True)
    if _LOGFILE:
        _LOGFILE.write("%s %s %s\n" % (time.strftime("%H:%M:%S"), icon, re.sub(r"\033\[[0-9;]*m", "", msg)))
        _LOGFILE.flush()


def fmt(n):
    if n is None:
        return "?"
    return ("%.0f" % n) if n >= 10 else ("%.2f" % n).rstrip("0").rstrip(".")


# --------------------------------------------------------------------------
# Transporte HTTP + rate limit
# --------------------------------------------------------------------------

class RateLimited(Exception):
    pass


class HttpError(Exception):
    def __init__(self, code, url):
        super().__init__("HTTP %s em %s" % (code, url))
        self.code = code


class RateLimiter:
    """Espaçamento mínimo + leitura dos headers X-Rate-Limit-* da GGG.

    Formato dos headers (por política/regra):
      X-Rate-Limit-Policy:  trade-search-request-limit
      X-Rate-Limit-Rules:   Ip,Account
      X-Rate-Limit-Ip:       8:10:60,15:60:120      (máx:janela_s:penalidade_s)
      X-Rate-Limit-Ip-State: 1:10:0,1:60:0          (usados:janela_s:restrição_ativa_s)
    Guardamos o estado por "bucket" (host + 1º segmento do caminho, ex.: search,
    fetch, exchange) e, antes da próxima chamada ao mesmo bucket, esperamos o
    necessário para ficar abaixo do limite com uma margem de segurança.
    """

    def __init__(self, min_interval, safety=1, sleep=time.sleep):
        self.min_interval = min_interval
        self.safety = safety
        self.sleep = sleep
        self.last = {}        # bucket -> timestamp da última chamada
        self.wait_until = {}  # bucket -> timestamp liberado

    def before(self, bucket):
        now = time.time()
        wait = max(self.min_interval - (now - self.last.get(bucket, 0)),
                   self.wait_until.get(bucket, 0) - now, 0)
        if wait > 0.05:
            if wait > 2:
                log("aguardando %.0fs (rate limit de %s)" % (wait, bucket), "wait")
            self.sleep(wait)
        self.last[bucket] = time.time()

    def after(self, bucket, headers):
        rules = (headers.get("X-Rate-Limit-Rules") or "").split(",")
        wait = 0.0
        for rule in [r.strip() for r in rules if r.strip()]:
            limits = _parse_triples(headers.get("X-Rate-Limit-%s" % rule))
            states = _parse_triples(headers.get("X-Rate-Limit-%s-State" % rule))
            for (mx, period, _pen), (used, _p2, active) in zip(limits, states):
                if active > 0:
                    wait = max(wait, active)
                elif used >= mx - self.safety:
                    # perto do teto: espera a janela inteira para zerar
                    wait = max(wait, period)
        if headers.get("Retry-After"):
            try:
                wait = max(wait, float(headers["Retry-After"]))
            except ValueError:
                pass
        if wait:
            self.wait_until[bucket] = max(self.wait_until.get(bucket, 0), time.time() + wait)


def _parse_triples(value):
    out = []
    for part in (value or "").split(","):
        bits = part.strip().split(":")
        if len(bits) == 3:
            try:
                out.append(tuple(int(float(b)) for b in bits))
            except ValueError:
                pass
    return out


class HttpTransport:
    """urllib puro. Segredos (cookie/token) nunca vão para o log."""

    def __init__(self, user_agent, timeout=20):
        self.user_agent = user_agent
        self.timeout = timeout

    def request(self, method, url, body=None, headers=None):
        h = {"User-Agent": self.user_agent, "Accept": "application/json"}
        h.update(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return r.status, dict(r.headers), json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers or {}), None


class Client:
    """Fila sequencial: toda chamada passa pelo limiter, uma de cada vez."""

    def __init__(self, transport, limiter, max_retries=2):
        self.t = transport
        self.limiter = limiter
        self.max_retries = max_retries
        self.calls = 0

    def call(self, method, url, body=None, headers=None):
        parsed = urllib.parse.urlparse(url)
        bucket = _bucket(parsed)
        shown = _shown_path(parsed)
        for attempt in range(self.max_retries + 1):
            self.limiter.before(bucket)
            t0 = time.time()
            status, rh, data = self.t.request(method, url, body, headers)
            self.calls += 1
            self.limiter.after(bucket, rh)
            ms = _c("2", "%dms" % ((time.time() - t0) * 1000))
            if status == 429:
                ra = rh.get("Retry-After", "60")
                log("%s %s %s %s retry-after=%ss" % (method.ljust(4), shown, _c("31", "429"), ms, ra), "api")
                if attempt < self.max_retries:
                    continue  # o limiter já agendou a espera pelo Retry-After
                raise RateLimited(ra)
            color = "32" if 200 <= status < 300 else "31"
            log("%s %s %s %s" % (method.ljust(4), shown, _c(color, str(status)), ms), "api")
            if not (200 <= status < 300):
                raise HttpError(status, shown)
            return data
        raise RateLimited("?")


def _bucket(parsed):
    parts = [p for p in parsed.path.split("/") if p]
    key = parts[0]
    for i, p in enumerate(parts):
        if p in ("search", "fetch", "exchange", "data", "stash", "character-window"):
            key = p
            break
    return "%s/%s" % (parsed.netloc, key)


def _shown_path(parsed):
    path = urllib.parse.unquote(parsed.path)
    m = re.search(r"/fetch/([^/]+)$", path)
    if m:
        path = path[: m.start()] + "/fetch/(%d ids)" % len(m.group(1).split(","))
    q = urllib.parse.parse_qs(parsed.query)
    keep = {k: v[0] for k, v in q.items() if k in ("tabIndex", "league", "realm")}
    return path + (("?" + urllib.parse.urlencode(keep)) if keep else "")


# --------------------------------------------------------------------------
# Cache em disco
# --------------------------------------------------------------------------

class DiskCache:
    def __init__(self, path, ttl_minutes):
        self.path = path
        self.ttl = ttl_minutes * 60
        self.data = {}
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    self.data = json.load(f)
            except (ValueError, OSError):
                self.data = {}

    @staticmethod
    def key(obj):
        return hashlib.sha1(json.dumps(obj, sort_keys=True).encode()).hexdigest()

    def get(self, k, ttl=None):
        e = self.data.get(k)
        ttl = self.ttl if ttl is None else ttl
        if e and time.time() - e["t"] < ttl:
            return e["v"]
        return None

    def put(self, k, v):
        self.data[k] = {"t": time.time(), "v": v}

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)


# --------------------------------------------------------------------------
# Leitura do baú
# --------------------------------------------------------------------------

class StashSource:
    """Devolve lista de abas: {"index", "name", "type", "items": [...]}."""

    def __init__(self, cfg, client, offline=False):
        self.cfg = cfg
        self.client = client
        self.s = cfg["stash"]
        self.offline = offline  # nos testes offline as credenciais não são exigidas

    def tabs(self, only=None):
        src = self.s["source"]
        if src == "legacy":
            return self._legacy(only)
        if src == "oauth":
            return self._oauth(only)
        if src == "file":
            return self._files(only)
        if src == "trade":
            return self._trade(only)
        raise SystemExit("stash.source desconhecido: %r (use trade, legacy, oauth ou file)" % src)

    # --- legado: character-window/get-stash-items + cookie POESESSID
    def _legacy(self, only):
        lg = self.s["legacy"]
        if not session_cookie(self.cfg) and not self.offline:
            raise SystemExit("preencha stash.legacy.poesessid no config.json (veja o README)")
        if not lg.get("account_name") and not self.offline:
            raise SystemExit("preencha stash.legacy.account_name no config.json (ex.: Nome#1234)")
        hdr = session_cookie(self.cfg)

        def url(idx, with_tabs):
            q = {"accountName": lg["account_name"], "league": self.cfg["league"],
                 "tabs": 1 if with_tabs else 0, "tabIndex": idx}
            if lg.get("realm"):
                q["realm"] = lg["realm"]
            return lg["base_url"].rstrip("/") + lg["path"] + "?" + urllib.parse.urlencode(q)

        first = self.client.call("GET", url(0, True), headers=hdr) or {}
        meta = first.get("tabs") or [{"i": i, "n": "aba %d" % i, "type": "?"}
                                     for i in range(first.get("numTabs", 1))]
        out = []
        for t in meta:
            i = t.get("i", 0)
            if t.get("hidden") or (only is not None and i not in only):
                continue
            data = first if i == 0 else (self.client.call("GET", url(i, False), headers=hdr) or {})
            out.append({"index": i, "name": t.get("n", "aba %d" % i), "type": t.get("type", "?"),
                        "items": data.get("items", [])})
        return out

    # --- OAuth oficial: api.pathofexile.com/stash/<realm>/<league>[/<id>[/<sub>]]
    def _oauth(self, only):
        oa = self.s["oauth"]
        if not oa.get("access_token") and not self.offline:
            raise SystemExit("preencha stash.oauth.access_token no config.json (veja o README)")
        hdr = {"Authorization": "Bearer " + oa.get("access_token", "")}
        base = oa["base_url"].rstrip("/") + "/stash"
        if oa.get("realm"):
            base += "/" + urllib.parse.quote(oa["realm"])
        base += "/" + urllib.parse.quote(self.cfg["league"])
        listing = self.client.call("GET", base, headers=hdr) or {}
        out = []
        for st in listing.get("stashes", []):
            idx = st.get("index", 0)
            if only is not None and idx not in only:
                continue
            ids = [(st["id"], None)]
            if st.get("children"):  # pastas: busca cada sub-aba
                ids = [(st["id"], ch["id"]) for ch in st["children"]]
            for sid, sub in ids:
                u = base + "/" + sid + ("/" + sub if sub else "")
                data = (self.client.call("GET", u, headers=hdr) or {}).get("stash", {})
                name = st.get("name", "")
                if sub:
                    name += " / " + data.get("name", sub)
                out.append({"index": idx, "name": name, "type": data.get("type", st.get("type", "?")),
                            "items": data.get("items", [])})
        return out

    # --- abas públicas indexadas no site de trade, filtradas pela conta e pela marca no nome da aba
    def _trade(self, only):
        tr = self.s["trade"]
        acct = tr.get("account_name") or self.s.get("legacy", {}).get("account_name")
        if not acct:
            raise SystemExit("preencha stash.trade.account_name no config.json (ex.: Nome#1234)")
        tags = [t.lower() for t in tr.get("tab_tags", []) if t.strip()]
        base = self.cfg["api_base"].rstrip("/")
        lp = urllib.parse.quote(self.cfg["league"])
        hdr = session_cookie(self.cfg)
        tf = {"account": {"input": acct}}
        pf = tr.get("price_filter") or {}
        if pf.get("min") is not None or pf.get("max") is not None:
            # estreita a busca (o trade devolve no máximo 100 ids): ex. todos os itens da aba a 50 div
            tf["price"] = {k: pf[k] for k in ("min", "max") if pf.get(k) is not None}
            if pf.get("currency"):
                tf["price"]["option"] = pf["currency"]
            log("filtro de preço na busca: %s" % json.dumps(tf["price"]))
        body = {"query": {"status": {"option": tr.get("status", "any")},
                          "filters": {"trade_filters": {"filters": tf}}},
                "sort": {"indexed": "desc"}}
        res = self.client.call("POST", "%s/search/poe2/%s" % (base, lp), body, headers=hdr) or {}
        ids, total = res.get("result", []), res.get("total", 0)
        log("busca pela conta: %d anúncio(s) no índice, %d retornado(s)" % (total, len(ids)))
        DIAG.update(account_total=total, account_ids=len(ids))
        if total > len(ids):
            log("o trade devolve no máximo %d ids por busca; itens além disso ficam de fora" % len(ids), "warn")
        ids = ids[: tr.get("max_results", 100)]
        by_tab, others = {}, {}
        for i in range(0, len(ids), 10):  # o fetch aceita até 10 ids por chamada
            chunk = ids[i:i + 10]
            got = self.client.call("GET", "%s/fetch/%s?query=%s" % (base, ",".join(chunk), res["id"]),
                                   headers=hdr) or {}
            for r in got.get("result", []):
                if not r:
                    continue
                lst = r.get("listing", {})
                st = lst.get("stash") or {}
                tname = st.get("name", "?")
                if tags and not any(t in tname.lower() for t in tags):
                    others[tname] = others.get(tname, 0) + 1
                    continue
                item = dict(r.get("item", {}))
                item["x"], item["y"] = st.get("x"), st.get("y")
                price = lst.get("price") or {}
                if price.get("amount") is not None:
                    item["_my_price"] = "%s %s" % (fmt(price["amount"]), price.get("currency", ""))
                by_tab.setdefault(tname, []).append(item)
        DIAG.update(tabs_with_tag={k: len(v) for k, v in by_tab.items()}, tabs_without_tag=others)
        if others:
            log("ignorados por não terem a marca no nome da aba: %s" % ", ".join(
                "%s (%d)" % kv for kv in sorted(others.items())), "info")
        if tags and not by_tab:
            log("nenhum item em aba com a marca %s; confira o nome da aba e se ela é pública" %
                ", ".join(tr["tab_tags"]), "warn")
        out = []
        for i, (name, items) in enumerate(sorted(by_tab.items())):
            if only is not None and i not in only:
                continue
            out.append({"index": i, "name": name, "type": "pública", "items": items})
        return out

    # --- arquivos locais (respostas salvas manualmente, ou fixtures)
    def _files(self, only):
        folder = self.s["file"]["folder"]
        if not os.path.isabs(folder):
            folder = os.path.join(HERE, folder)
        out = []
        for fn in sorted(os.listdir(folder)):
            if not fn.endswith(".json"):
                continue
            with open(os.path.join(folder, fn), encoding="utf-8") as f:
                data = json.load(f)
            out.extend(_tabs_from_any(data, fn))
        if only is not None:
            out = [t for t in out if t["index"] in only]
        return out


def _tabs_from_any(data, fn):
    """Aceita resposta legada ({tabs, items}), OAuth ({stash: {...}}) ou {index,name,items}."""
    if "stash" in data:
        st = data["stash"]
        return [{"index": st.get("index", 0), "name": st.get("name", fn), "type": st.get("type", "?"),
                 "items": st.get("items", [])}]
    if "items" in data and "tabs" in data:
        # a resposta legada traz os itens só da aba pedida; o índice vem do nome do arquivo
        m = re.search(r"(\d+)", fn)
        idx = int(m.group(1)) if m else 0
        meta = next((t for t in data["tabs"] if t.get("i") == idx), {})
        return [{"index": idx, "name": meta.get("n", fn), "type": meta.get("type", "?"),
                 "items": data["items"]}]
    return [{"index": data.get("index", 0), "name": data.get("name", fn), "type": data.get("type", "?"),
             "items": data.get("items", [])}]


# --------------------------------------------------------------------------
# JSON do item -> dict normalizado
# --------------------------------------------------------------------------

NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
# PoE2 marca termos com links: "[Resistances|Fire Resistance]" ou "[Spirit]"
LINK_RE = re.compile(r"\[([^\]|]+)\|([^\]]+)\]|\[([^\]]+)\]")
MOD_LISTS = (("explicitMods", "explicit"), ("implicitMods", "implicit"), ("runeMods", "rune"),
             ("enchantMods", "enchant"), ("craftedMods", "crafted"), ("fracturedMods", "fractured"),
             ("desecratedMods", "desecrated"))


_ODD_MODS = set()
STAT_ID_RE = re.compile(r"^(?:[a-z]+\.)?stat_\d+$")


def clean_mod(text):
    """Aceita texto; se vier dict/lista (formatos vistos fora do padrão), extrai o texto."""
    if isinstance(text, dict):
        _ODD_MODS.add("dict:" + ",".join(sorted(text.keys())))
        text = text.get("text") or text.get("description") or text.get("name") or ""
    elif isinstance(text, (list, tuple)):
        _ODD_MODS.add("list")
        text = " ".join(str(t) for t in text if isinstance(t, (str, int, float)))
    elif not isinstance(text, str):
        _ODD_MODS.add(type(text).__name__)
        text = str(text) if text is not None else ""
    return LINK_RE.sub(lambda m: m.group(2) or m.group(3), text).strip()


def normalize(raw, tab):
    rarity = raw.get("rarity") or FRAME.get(raw.get("frameType"), "")
    name = clean_mod(raw.get("name") or "")
    base = raw.get("baseType") or raw.get("typeLine") or ""
    mods = []
    # o fetch do trade traz extended.hashes: {"explicit": [["explicit.stat_123", [0]], …]} na ordem dos mods
    hashes = (raw.get("extended") or {}).get("hashes") or {}
    for key, kind in MOD_LISTS:
        hlist = hashes.get(kind) or []
        for i, txt in enumerate(raw.get(key) or []):
            sid = None
            if isinstance(txt, dict):
                h = str(txt.get("hash") or "")
                if STAT_ID_RE.match(h):
                    sid = h if "." in h else "%s.%s" % (kind, h)
                if "odd_mod_example" not in DIAG:
                    DIAG["odd_mod_example"] = {k: (v if isinstance(v, (str, int, float)) else type(v).__name__)
                                               for k, v in txt.items()}
            if sid is None and i < len(hlist) and hlist[i] and isinstance(hlist[i][0], str):
                sid = hlist[i][0]
            t = clean_mod(txt)
            nums = [float(n) for n in NUM_RE.findall(t)]
            if not nums:
                continue
            tpl = NUM_RE.sub("#", t).replace("+#", "#")
            mods.append({"kind": kind, "text": t, "template": tpl, "values": nums, "stat_id": sid})
    return {
        "tab": tab["index"], "tab_name": tab["name"], "tab_type": tab["type"],
        "x": raw.get("x"), "y": raw.get("y"), "w": raw.get("w", 1), "h": raw.get("h", 1),
        "rarity": rarity, "name": name, "type": base, "type_line": raw.get("typeLine") or base,
        "ilvl": raw.get("ilvl"), "identified": raw.get("identified", True),
        "corrupted": bool(raw.get("corrupted")), "stack": raw.get("stackSize") or 1,
        "mods": mods, "icon": raw.get("icon", ""), "my_price": raw.get("_my_price", ""),
    }


def skip_reason(item, cfg):
    sk = cfg["skip"]
    r = item["rarity"]
    if r in sk.get("rarities", []):
        return "raridade %s" % r
    only = sk.get("only_rarities") or []
    if only and r not in only:
        return "só %s" % "/".join(only)
    if item["type"] in sk.get("bases", []):
        return "base na lista de ignorados"
    if r == "Rare" and not item["identified"] and sk.get("unidentified_rares", True):
        return "raro não identificado"
    if r in ("Quest",):
        return "item de missão"
    return None


# --------------------------------------------------------------------------
# API de trade (lógica copiada/adaptada do poe2-price-overlay)
# --------------------------------------------------------------------------

class TradeAPI:
    def __init__(self, cfg, client, cache, cache_dir):
        self.cfg = cfg
        self.client = client
        self.cache = cache
        self.cache_dir = cache_dir
        self.base = cfg["api_base"].rstrip("/")
        self.site = self.base.replace("/api/", "/")
        self.league = cfg["league"]
        self._stats = None
        self._static = None
        self._rate = None
        self.hdr = session_cookie(cfg)

    def _lp(self):
        return urllib.parse.quote(self.league)

    # --- dados estáticos (baixa uma vez e guarda em disco)
    def _data(self, name):
        path = os.path.join(self.cache_dir, "%s.json" % name)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        raw = self.client.call("GET", "%s/data/%s" % (self.base, name), headers=self.hdr)
        os.makedirs(self.cache_dir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(raw, f)
        return raw

    def stats_index(self):
        if self._stats is None:
            idx = {}
            for group in self._data("stats").get("result", []):
                for e in group.get("entries", []):
                    key = (e.get("type"), e["text"].replace("+#", "#"))
                    idx.setdefault(key, e["id"])
            self._stats = idx
        return self._stats

    def static_index(self):
        """Nome do item ('Exalted Orb') -> id de troca ('exalted')."""
        if self._static is None:
            idx = {}
            for group in self._data("static").get("result", []):
                for e in group.get("entries", []):
                    if e.get("text") and e.get("id"):
                        idx.setdefault(e["text"], e["id"])
            self._static = idx
        return self._static

    # --- bulk exchange: quantos exalted custa 1 unidade de `want`
    def exchange_price(self, want):
        if want == "exalted":
            return {"unit_ex": 1.0, "count": 0, "total": 0, "url": ""}
        ck = DiskCache.key(["exchange", self.league, want])
        hit = self.cache.get(ck)
        if hit is not None:
            return dict(hit, cached=True)
        body = {"query": {"status": {"option": "online"}, "have": ["exalted"], "want": [want]},
                "sort": {"have": "asc"}, "engine": "new"}
        res = self.client.call("POST", "%s/exchange/poe2/%s" % (self.base, self._lp()), body, headers=self.hdr) or {}
        ratios = []
        n = self.cfg.get("listings", 10)
        for listing in list((res.get("result") or {}).values())[:n]:
            for off in listing.get("listing", {}).get("offers", []):
                pay, get = off["exchange"]["amount"], off["item"]["amount"]
                if get:
                    ratios.append(pay / get)
        out = {"unit_ex": statistics.median(ratios) if ratios else None, "count": len(ratios),
               "total": res.get("total", len(res.get("result") or {})),
               "url": "%s/exchange/poe2/%s/%s" % (self.site, self._lp(), res.get("id", ""))}
        self.cache.put(ck, out)
        return out

    def currency_in_ex(self, cur, rate=None):
        """Valor de 1 unidade de `cur` (id do trade: chaos, alch, regal…) em exalted."""
        if cur == "exalted":
            return 1.0
        if cur == "divine":
            return rate or self.divine_rate()
        if cur in self.cfg.get("ignore_price_currencies", []):
            return None
        try:
            return self.exchange_price(cur).get("unit_ex")
        except RateLimited:
            raise
        except Exception:  # noqa: BLE001
            return None

    def divine_rate(self):
        if self._rate is None:
            r = self.exchange_price("divine")
            self._rate = r["unit_ex"] or self.cfg.get("divine_in_exalted_fallback") or None
        return self._rate

    # --- item -> query
    def build_query(self, item, relax=0):
        q = {"status": {"option": self.cfg.get("status", "securable")},
             "stats": [{"type": "and", "filters": []}]}
        rarity = item["rarity"]
        if rarity == "Unique" and item["name"]:
            q["name"] = item["name"]
            q["type"] = item["type"]
            return q, "único", []
        if rarity == "Gem" or not item["mods"]:
            q["type"] = item["type"]
            return q, "por base", []
        q["type"] = item["type"]
        idx = self.stats_index()
        pct = self.cfg.get("mod_min_percent", 85) / 100.0
        filters, used = [], []
        for m in item["mods"]:
            sid = m.get("stat_id") or idx.get((m["kind"], m["template"]))
            if not sid or not m["values"]:
                continue
            v = sum(m["values"]) / len(m["values"])
            f = {"id": sid, "disabled": False}
            if v > 0:
                f["value"] = {"min": round(v * pct, 1)}
            filters.append(f)
            used.append(m["text"])
        if filters:
            need = len(filters) if len(filters) < 3 else len(filters) - 1
            need = max(1, need - relax)
            q["stats"] = [{"type": "count", "value": {"min": need}, "filters": filters}]
            return q, "%d de %d mods" % (need, len(filters)), used
        return q, "0 mods", used

    def search_price(self, item):
        query, mode, used = self.build_query(item)
        ck = DiskCache.key(["search-v2", self.league, query])  # v2: afrouxa raros e descarta a isca
        hit = self.cache.get(ck)
        if hit is not None:
            return dict(hit, cached=True)
        # raros: se vierem poucos anúncios, afrouxa (exige 1 mod a menos), no máximo `max_relax` vezes
        min_results = self.cfg.get("min_results", 10)
        relax = 0
        while True:
            body = {"query": query, "sort": {"price": "asc"}}
            res = self.client.call("POST", "%s/search/poe2/%s" % (self.base, self._lp()), body,
                                   headers=self.hdr) or {}
            total = res.get("total", 0)
            n_filters = len(((query.get("stats") or [{}])[0]).get("filters", []))
            if total >= min_results or relax >= self.cfg.get("max_relax", 2) or n_filters < 3:
                break
            nq, nmode, nused = self.build_query(item, relax + 1)
            if nq == query:
                break
            relax += 1
            log("só %d anúncio(s) com %s; afrouxando para %s" % (total, mode, nmode), "info")
            query, mode, used = nq, nmode, nused
        ids = res.get("result", [])[: self.cfg.get("listings", 10)]
        out = {"mode": mode, "total": total, "used_mods": used, "count": 0, "unit_ex": None,
               "url": "%s/search/poe2/%s/%s" % (self.site, self._lp(), res.get("id", ""))}
        if ids:
            fetched = self.client.call("GET", "%s/fetch/%s?query=%s" % (self.base, ",".join(ids), res["id"]),
                                       headers=self.hdr) or {}
            rate = self.divine_rate()
            vals = []
            for r in fetched.get("result", []):
                p = (r or {}).get("listing", {}).get("price") or {}
                amt, cur = p.get("amount"), p.get("currency")
                if amt is None or not cur:
                    continue
                unit = self.currency_in_ex(cur, rate)
                if unit:
                    vals.append(amt * unit)
            if vals:
                vals.sort()
                core = vals[1:] if len(vals) >= 5 else vals  # a mais barata pode ser isca
                out.update(count=len(vals), unit_ex=statistics.median(core), min_ex=min(vals),
                           max_ex=max(vals))
        self.cache.put(ck, out)
        return out

    # --- decide a estratégia
    def price(self, item):
        is_bulk = item["rarity"] in ("Currency", "DivinationCard") or (
            item["stack"] > 1 and item["rarity"] not in ("Unique", "Rare"))
        if is_bulk:
            ex_id = self.static_index().get(item["type_line"]) or self.static_index().get(item["type"])
            if ex_id:
                r = self.exchange_price(ex_id)
                return dict(r, mode="bulk:%s" % ex_id)
            # sem id de troca conhecido: tenta a busca comum por base
        return self.search_price(item)


# --------------------------------------------------------------------------
# Varredura
# --------------------------------------------------------------------------

def scan(cfg, client, cache, cache_dir, only_tabs=None, max_queries=None, offline=False):
    src = StashSource(cfg, client, offline)
    tabs = src.tabs(only_tabs)
    log("%d aba(s) lida(s), %d item(ns)" % (len(tabs), sum(len(t["items"]) for t in tabs)), "ok")
    api = TradeAPI(cfg, client, cache, cache_dir)
    rows, skipped, errors = [], 0, 0
    queue = []
    reasons = {}
    skipped_items = []
    for tab in tabs:
        for raw in tab["items"]:
            try:
                it = normalize(raw, tab)
            except Exception as e:  # noqa: BLE001
                errors += 1
                log("item ilegível em %s %s,%s: %s (chaves: %s)" % (
                    tab["name"], raw.get("x"), raw.get("y"), e, ",".join(sorted(raw.keys()))), "err")
                continue
            why = skip_reason(it, cfg)
            if why:
                skipped += 1
                reasons[why] = reasons.get(why, 0) + 1
                skipped_items.append("%s %s,%s %s (%s)" % (it["tab_name"], it["x"], it["y"],
                                                            it["name"] or it["type_line"], why))
                log("pulado: %s (%s) em %s %s,%s" % (it["name"] or it["type_line"], why, it["tab_name"],
                                                     it["x"], it["y"]))
                continue
            queue.append(it)
    max_queries = max_queries or cfg.get("max_items_per_scan") or len(queue)
    if len(queue) > max_queries:
        log("fila com %d itens, limitando a %d (max_items_per_scan)" % (len(queue), max_queries), "warn")
        queue = queue[:max_queries]
    DIAG.update(skipped_reasons=reasons, skipped_items=skipped_items, queued=len(queue))
    if _ODD_MODS:
        log("mods em formato inesperado (convertidos): %s" % ", ".join(sorted(_ODD_MODS)), "warn")
        DIAG["odd_mod_formats"] = sorted(_ODD_MODS)
    log("fila: %d item(ns) para precificar, %d pulado(s) por baixo valor" % (len(queue), skipped))
    rate = None
    for n, it in enumerate(queue, 1):
        label = it["name"] + " · " + it["type"] if it["name"] else it["type_line"]
        try:
            r = api.price(it)
            rate = rate or api.divine_rate()
        except RateLimited as e:
            log("rate limit persistente (retry-after %ss); parando a varredura aqui" % e.args[0], "err")
            break
        except Exception as e:  # noqa: BLE001
            errors += 1
            log("%s: %s" % (label, e), "err")
            continue
        unit = r.get("unit_ex")
        total = unit * it["stack"] if unit is not None else None
        log("[%d/%d] %s %s %s" % (n, len(queue), _c("1", label),
                                  _c("33", fmt(total) + " ex") if total is not None else _c("2", "sem ofertas"),
                                  _c("2", "(cache)") if r.get("cached") else ""), "item")
        rows.append({
            "tab": it["tab"], "tab_name": it["tab_name"], "x": it["x"], "y": it["y"],
            "w": it.get("w", 1), "h": it.get("h", 1),
            "name": label, "rarity": it["rarity"], "stack": it["stack"],
            "unit_ex": unit, "total_ex": total, "total_div": (total / rate) if (total is not None and rate) else None,
            "offers": r.get("count", 0), "listed": r.get("total", 0), "mode": r.get("mode", ""),
            "my_price": it["my_price"], "icon": it["icon"],
            "url": r.get("url", ""),
        })
        if n % 10 == 0:
            cache.save()
    cache.save()
    rows.sort(key=lambda r: (r["total_ex"] is None, -(r["total_ex"] or 0)))
    return rows, {"skipped": skipped, "errors": errors, "rate": rate, "calls": client.calls}


# --------------------------------------------------------------------------
# Saída
# --------------------------------------------------------------------------

def _w(s):
    """Largura aproximada sem os códigos ANSI."""
    return len(re.sub(r"\033\[[0-9;]*m", "", s))


def _pad(s, n, right=False):
    sp = " " * max(0, n - _w(s))
    return sp + s if right else s + sp


def _cut(s, n):
    return s if len(s) <= n else s[: n - 1] + "…"


_RARITY_COLOR = {"Unique": "38;5;208", "Rare": "33", "Magic": "34", "Currency": "37", "Gem": "36"}


def print_table(rows, meta, top=None):
    shown = rows[:top] if top else rows
    hdr = ["Aba", "Pos", "Item", "Qtd", "ex", "div", "Ofertas", "Busca"]
    data = []
    for r in shown:
        pos = "%s,%s" % (r["x"], r["y"]) if r["x"] is not None else "-"
        name = _c(_RARITY_COLOR.get(r["rarity"], "37"), _cut(r["name"], 42))
        data.append([_cut("%d %s" % (r["tab"], r["tab_name"]), 18), pos, name, str(r["stack"]),
                     fmt(r["total_ex"]) if r["total_ex"] is not None else _c("2", "-"),
                     ("<0.01" if 0 < r["total_div"] < 0.01 else fmt(r["total_div"]))
                     if r["total_div"] is not None else _c("2", "-"),
                     "%d/%d" % (r["offers"], r["listed"]), _c("4;34", r["url"]) if r["url"] else ""])
    widths = [max([_w(h)] + [_w(row[i]) for row in data]) for i, h in enumerate(hdr)]
    right = {3, 4, 5, 6}
    line = _c("2", "─" * (sum(widths[:-1]) + 2 * (len(widths) - 1) + 10))
    print(line)
    print("  ".join(_c("1", _pad(h, widths[i], i in right)) for i, h in enumerate(hdr)))
    print(line)
    for row in data:
        print("  ".join(_pad(c, widths[i], i in right) for i, c in enumerate(row)))
    print(line)
    tot = sum(r["total_ex"] or 0 for r in rows)
    rate = meta.get("rate")
    print("  %s %s ex%s  ·  %d itens precificados, %d pulados, %d erros, %d chamadas HTTP" % (
        _c("1", "Total estimado:"), _c("33;1", fmt(tot)),
        ("  ·  %s div  (1 div ≈ %s ex)" % (_c("36;1", fmt(tot / rate)), fmt(rate))) if rate else "",
        len(rows), meta["skipped"], meta["errors"], meta["calls"]))
    if top and len(rows) > top:
        print(_c("2", "  (mostrando %d de %d; veja o CSV/JSON para todos)" % (top, len(rows))))
    print(line, flush=True)


def write_outputs(rows, meta, outdir, stamp):
    os.makedirs(outdir, exist_ok=True)
    base = os.path.join(outdir, "stash-%s" % stamp)
    cols = ["tab", "tab_name", "x", "y", "name", "rarity", "stack", "unit_ex", "total_ex", "total_div",
            "offers", "listed", "mode", "my_price", "url"]
    with open(base + ".csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in cols})
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump({"generated_at": stamp, "divine_in_ex": meta.get("rate"), "diagnostics": DIAG,
                   "items": rows}, f,
                  ensure_ascii=False, indent=2)
    return base + ".csv", base + ".json"


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def banner(cfg, offline):
    line = _c("2", "─" * 56)
    print(line)
    print("  " + _c("33;1", "PoE2 Stash Pricer") + _c("2", "  ·  protótipo") +
          (_c("35", "  ·  OFFLINE (fixtures)") if offline else ""))
    print(line)
    s = cfg["stash"]
    login = {"legacy": bool(session_cookie(cfg)), "oauth": bool(s["oauth"].get("access_token")),
             "file": True, "trade": bool(s.get("trade", {}).get("account_name"))}.get(s["source"], False)
    for k, v in [("Liga", cfg["league"]), ("Trade", cfg["api_base"]), ("Baú", s["source"]),
                 ("Login", _c("32", "configurado") if login else _c("33", "não configurado")),
                 ("Cache", "%d min" % cfg.get("cache_ttl_minutes", 60))]:
        print("  %s %s" % (_c("2", k.ljust(8)), v))
    print(line, flush=True)


def apply_offline(cfg):
    """Nunca usa credenciais reais nem dumps reais no modo offline."""
    cfg["poesessid"] = ""
    cfg["stash"]["legacy"].update(poesessid="", account_name="Offline#0000")
    cfg["stash"].setdefault("trade", {}).update(account_name="Offline#0000",
                                                tab_tags=["SP-7f3a"])  # marca das fixtures
    cfg["stash"]["oauth"]["access_token"] = ""
    cfg["stash"]["file"]["folder"] = os.path.join(FIXTURES, "file")


def make_client(cfg, offline):
    if offline:
        from offline import OfflineTransport  # só usado nos testes offline
        transport = OfflineTransport(FIXTURES, cfg)
        limiter = RateLimiter(0.0, sleep=lambda s: time.sleep(min(s, 0.5)))
    else:
        transport = HttpTransport(cfg["user_agent"])
        limiter = RateLimiter(cfg.get("min_request_interval_seconds", 2.0))
    return Client(transport, limiter, cfg.get("max_retries", 2))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Precifica os itens do baú do PoE2.")
    ap.add_argument("--offline", action="store_true", help="usa fixtures/ e uma API de trade simulada")
    ap.add_argument("--config", default=CONFIG_PATH)
    ap.add_argument("--source", choices=["trade", "legacy", "oauth", "file"], help="sobrescreve stash.source")
    ap.add_argument("--tabs", help="índices das abas, ex.: 0,2,5")
    ap.add_argument("--max", type=int, help="máximo de itens precificados nesta varredura")
    ap.add_argument("--top", type=int, default=40, help="linhas na tabela do terminal (0 = todas)")
    ap.add_argument("--watch", type=float, metavar="MIN",
                    help="modo contínuo opcional: repete a cada MIN minutos (mínimo 30)")
    ap.add_argument("--no-cache", action="store_true", help="ignora o cache de preços nesta rodada")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.source:
        cfg["stash"]["source"] = args.source
    if args.offline:
        apply_offline(cfg)
    only = None
    if args.tabs:
        only = {int(x) for x in args.tabs.split(",") if x.strip()}

    cache_dir = os.path.join(HERE, ".cache-offline" if args.offline else ".cache")
    global _LOGFILE
    logdir = os.path.join(HERE, "output-offline" if args.offline else "output")
    os.makedirs(logdir, exist_ok=True)
    _LOGFILE = open(os.path.join(logdir, "last-run.log"), "w", encoding="utf-8")
    banner(cfg, args.offline)
    client = make_client(cfg, args.offline)

    while True:
        ttl = 0 if args.no_cache else cfg.get("cache_ttl_minutes", 60)
        cache = DiskCache(os.path.join(cache_dir, "prices.json"), ttl)
        t0 = time.time()
        rows, meta = scan(cfg, client, cache, cache_dir, only, args.max, args.offline)
        print_table(rows, meta, args.top or None)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        outdir = os.path.join(HERE, "output-offline" if args.offline else "output")
        c, j = write_outputs(rows, meta, outdir, stamp)
        log("varredura em %.1fs · %s · %s" % (time.time() - t0, os.path.relpath(c, HERE),
                                              os.path.relpath(j, HERE)), "ok")
        if not args.watch:
            break
        mins = max(30.0, args.watch)
        log("modo contínuo: próxima varredura em %.0f min (Ctrl+C para sair)" % mins, "wait")
        try:
            time.sleep(mins * 60)
        except KeyboardInterrupt:
            print("\nencerrando…")
            break


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nencerrando…")
