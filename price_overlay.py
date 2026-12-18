#!/usr/bin/env python3
"""Overlay de preço para PoE2 no macOS.

Fluxo: você passa o mouse no item e copia (atalho de copiar item do jogo).
O overlay detecta o texto do item na área de transferência, consulta a API
oficial de trade (trade2) e mostra o preço médio em exalted e divine.
Uma cópia = uma consulta (nada roda sozinho em loop contra a API).
"""
import json
import os
import re
import statistics
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
STATS_CACHE = os.path.join(HERE, ".stats_cache.json")
ITEMS_CACHE = os.path.join(HERE, ".items_cache.json")
STATE_PATH = os.path.join(HERE, ".overlay_state.json")  # estado compartilhado com a barra do baú


def read_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_state(**kv):
    st = read_state()
    st.update(kv)
    tmp = STATE_PATH + ".tmp%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f)
    os.replace(tmp, STATE_PATH)


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def save_config_key(key, value):
    with open(CONFIG_PATH, encoding="utf-8") as f:
        c = json.load(f)
    c[key] = value
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)


def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


# --------------------------------------------------------------------------
# Parser do texto do item (cliente em inglês)
# --------------------------------------------------------------------------

SECTION_SEP = "--------"
NUM_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")
RANGE_RE = re.compile(r"\(\d+(?:\.\d+)?-\d+(?:\.\d+)?\)")  # "(45-55)" da cópia avançada
TAG_RE = re.compile(r"\s*\((implicit|rune|enchant|crafted|fractured|desecrated|augmented)\)\s*$")

SKIP_PREFIXES = (
    "Item Class:", "Rarity:", "Requirements:", "Level:", "Str:", "Dex:", "Int:",
    "Item Level:", "Quality:", "Sockets:", "Stack Size:", "Note:", "Corrupted",
    "Unidentified", "Mirrored", "Energy Shield:", "Armour:", "Evasion Rating:",
    "Physical Damage:", "Elemental Damage:", "Fire Damage:", "Cold Damage:",
    "Lightning Damage:", "Chaos Damage:", "Critical Hit Chance:",
    "Attacks per Second:", "Reload Time:", "Block chance:", "Spirit:",
    "Waystone Tier:", "Charm Slots:", "Grants Skill:", "Requires:",
)


def parse_item(text):
    """Converte o texto copiado num dict simples. Devolve None se não for item."""
    text = text.replace("\r\n", "\n").strip()
    if not text.startswith("Item Class:"):
        return None
    sections = [
        [ln.strip() for ln in sec.strip().split("\n") if ln.strip()]
        for sec in text.split(SECTION_SEP)
    ]
    head = sections[0]
    item = {"class": head[0].split(":", 1)[1].strip(), "rarity": "", "name": "", "type": "",
            "ilvl": None, "mods": [], "corrupted": False}
    for ln in head:
        if ln.startswith("Rarity:"):
            item["rarity"] = ln.split(":", 1)[1].strip()
    names = [ln for ln in head if not ln.startswith(("Item Class:", "Rarity:"))]
    if len(names) >= 2:
        item["name"], item["type"] = names[0], names[1]
    elif names:
        item["type"] = names[0]

    for sec in sections[1:]:
        for ln in sec:
            if ln.startswith("Item Level:"):
                item["ilvl"] = int(NUM_RE.search(ln).group())
            elif ln == "Corrupted":
                item["corrupted"] = True

    # Mods: linhas das seções finais que não são propriedades conhecidas
    for sec in sections[1:]:
        for ln in sec:
            if ln.startswith("{") or ln.startswith(SKIP_PREFIXES) or ln.endswith(":"):
                continue
            if ln.startswith('"') or len(ln) > 120:  # flavour text
                continue
            if not NUM_RE.search(ln):
                continue
            kind = "explicit"
            tag = TAG_RE.search(ln)
            if tag:
                kind = tag.group(1)
                ln = ln[: tag.start()]
                if kind == "augmented":
                    continue
            ln = RANGE_RE.sub("", ln).strip()
            nums = [float(n) for n in NUM_RE.findall(ln)]
            template = NUM_RE.sub("#", ln)
            template = template.replace("+#", "#")
            item["mods"].append({"kind": kind, "text": ln, "template": template, "values": nums})
    return item


# --------------------------------------------------------------------------
# API oficial de trade
# --------------------------------------------------------------------------

class RateLimited(Exception):
    pass


class TradeAPI:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = cfg["api_base"].rstrip("/")
        self.league = cfg["league"]
        self._last_req = 0.0
        self._lock = threading.Lock()
        self._stats = None
        self._rates = {}  # moeda -> (exalted por unidade, timestamp)

    def _req(self, method, url, body=None):
        with self._lock:
            # espaçamento mínimo entre chamadas para não estourar o rate limit
            wait = 1.2 - (time.time() - self._last_req)
            if wait > 0:
                time.sleep(wait)
            self._last_req = time.time()
        headers = {"User-Agent": self.cfg["user_agent"], "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.cfg.get("poesessid"):
            headers["Cookie"] = "POESESSID=" + self.cfg["poesessid"]
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        path = url.split("?")[0].replace(self.base, "") or "/"
        if path.startswith("/fetch/"):
            path = "/fetch/(%d ids)" % len(path[7:].split(","))
        t0 = time.time()
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode())
            log("%s %s %s %s" % (method.ljust(4), urllib.request.unquote(path), _c("32", str(r.status)),
                                 _c("2", "%dms" % ((time.time() - t0) * 1000))), "api")
            return data
        except urllib.error.HTTPError as e:
            log("%s %s %s %s" % (method.ljust(4), urllib.request.unquote(path), _c("31", str(e.code)),
                                 _c("2", "%dms" % ((time.time() - t0) * 1000))), "api")
            if e.code == 429:
                raise RateLimited(e.headers.get("Retry-After", "60"))
            raise RuntimeError("HTTP %s em %s" % (e.code, url.split("?")[0]))

    def _league_path(self):
        return urllib.request.quote(self.league)

    # --- stats (mapeia texto do mod -> id do filtro); baixa uma vez e guarda em disco
    def stats_index(self):
        if self._stats is not None:
            return self._stats
        if os.path.exists(STATS_CACHE):
            with open(STATS_CACHE, encoding="utf-8") as f:
                raw = json.load(f)
        else:
            raw = self._req("GET", self.base + "/data/stats")
            with open(STATS_CACHE, "w", encoding="utf-8") as f:
                json.dump(raw, f)
        idx = {}
        for group in raw.get("result", []):
            for e in group.get("entries", []):
                key = (e.get("type"), e["text"].replace("+#", "#"))
                idx.setdefault(key, e["id"])
        self._stats = idx
        return idx

    # --- bases conhecidas (/data/items), para tirar prefixo/sufixo do nome de item mágico
    def base_types(self):
        if getattr(self, "_bases", None) is not None:
            return self._bases
        if os.path.exists(ITEMS_CACHE):
            with open(ITEMS_CACHE, encoding="utf-8") as f:
                raw = json.load(f)
        else:
            raw = self._req("GET", self.base + "/data/items")
            with open(ITEMS_CACHE, "w", encoding="utf-8") as f:
                json.dump(raw, f)
        bases = set()
        for group in raw.get("result", []):
            for e in group.get("entries", []):
                if e.get("type") and not e.get("name"):
                    bases.add(e["type"])
        self._bases = bases
        return bases

    def magic_base(self, full):
        """'Challenger's Breach Tablet of the Hand' -> 'Breach Tablet' (a maior base contida no nome)."""
        try:
            bases = self.base_types()
        except Exception as e:  # noqa: BLE001
            log("não consegui baixar a lista de bases: %s" % e, "warn")
            return full
        if full in bases:
            return full
        hits = [b for b in bases if b in full]
        return max(hits, key=len) if hits else full

    # --- cotação moeda -> exalted via bulk exchange (cache por moeda)
    def rate_for(self, cur):
        if cur == "exalted":
            return 1.0
        ttl = self.cfg.get("rate_cache_minutes", 30) * 60
        hit = self._rates.get(cur)
        if hit and time.time() - hit[1] < ttl:
            return hit[0]
        try:
            body = {
                "query": {"status": {"option": "online"}, "have": ["exalted"], "want": [cur]},
                "sort": {"have": "asc"},
                "engine": "new",
            }
            res = self._req("POST", "%s/exchange/poe2/%s" % (self.base, self._league_path()), body)
            ratios = []
            for listing in list(res.get("result", {}).values())[:15]:
                for off in listing.get("listing", {}).get("offers", []):
                    pay, get = off["exchange"]["amount"], off["item"]["amount"]
                    if get:
                        ratios.append(pay / get)
            if ratios:
                rate = statistics.median(ratios)
                self._rates[cur] = (rate, time.time())
                return rate
        except RateLimited:
            raise
        except Exception as e:  # noqa: BLE001
            log("cotação de %s falhou: %s" % (cur, e), "warn")
        if cur == "divine":
            return self.cfg.get("divine_in_exalted_fallback") or None
        return None

    def divine_rate(self):
        return self.rate_for("divine")

    def _sort(self):
        # "recent" = anúncios mais recentes primeiro; "cheapest" = mais baratos primeiro
        if self.cfg.get("price_from", "recent") == "cheapest":
            return {"price": "asc"}
        return {"indexed": "desc"}

    def icon_bytes(self, url):
        if not url:
            return None
        if not hasattr(self, "_icons"):
            self._icons = {}
        if url not in self._icons:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.cfg["user_agent"]})
                with urllib.request.urlopen(req, timeout=10) as r:
                    self._icons[url] = r.read()
            except Exception as e:  # noqa: BLE001
                log("ícone não carregou: %s" % e, "warn")
                self._icons[url] = None
        return self._icons[url]

    def build_query(self, item):
        q = {"status": {"option": self.cfg.get("status", "securable")}, "stats": [{"type": "and", "filters": []}]}
        rarity = item["rarity"]
        if rarity == "Unique" and item["name"]:
            q["name"] = item["name"]
            q["type"] = item["type"]
            return q, "único", []
        if rarity in ("Currency", "Gem", "") or not item["mods"] or rarity == "Normal":
            q["type"] = item["type"]
            return q, "por base", []
        # Rare/Magic: base + mods encontrados no índice de stats
        # (item mágico traz prefixo/sufixo no nome da base; a API só aceita a base pura)
        q["type"] = self.magic_base(item["type"]) if rarity == "Magic" else item["type"]
        idx = self.stats_index()
        pct = self.cfg.get("mod_min_percent", 85) / 100.0
        filters, used = [], []
        for m in item["mods"]:
            sid = idx.get((m["kind"], m["template"]))
            if not sid or not m["values"]:
                continue
            v = sum(m["values"]) / len(m["values"])
            f = {"id": sid, "disabled": False}
            if v > 0:
                f["value"] = {"min": round(v * pct, 1)}
            filters.append(f)
            used.append((m["text"], f.get("value", {}).get("min")))
        if filters:
            need = len(filters) if len(filters) < 3 else len(filters) - 1
            q["stats"] = [{"type": "count", "value": {"min": need}, "filters": filters}]
        return q, "%d mods" % len(filters), used

    def price(self, item):
        query, mode, used = self.build_query(item)
        url = "%s/search/poe2/%s" % (self.base, self._league_path())
        res = self._req("POST", url, {"query": query, "sort": self._sort()})
        # raros: se quase ninguém tem todos os mods, afrouxa (exige menos mods) e busca de novo
        group = query["stats"][0]
        min_total = self.cfg.get("min_results", 10)
        if group.get("type") == "count" and used:
            n = len(used)
            for need in sorted({max(2, n - 2), max(1, n // 2)}, reverse=True):
                if res.get("total", 0) >= min_total or need >= group["value"]["min"]:
                    continue
                group["value"]["min"] = need
                res = self._req("POST", url, {"query": query, "sort": self._sort()})
            mode = "%d de %d mods" % (group["value"]["min"], n)
        ids, total = res.get("result", [])[: self.cfg.get("listings", 10)], res.get("total", 0)
        site = self.base.replace("/api/", "/")
        extra = {"mode": mode, "total": total, "used_mods": used, "offers": [],
                 "url": "%s/search/poe2/%s/%s" % (site, self._league_path(), res.get("id", ""))}
        if not ids:
            return dict(extra, count=0)
        fetched = self._req("GET", "%s/fetch/%s?query=%s" % (self.base, ",".join(ids), res["id"]))
        rate = self.divine_rate()
        values_ex, skipped = [], set()
        for r in fetched.get("result", []):
            if not extra.get("icon"):
                extra["icon"] = ((r or {}).get("item") or {}).get("icon")
            p = (r or {}).get("listing", {}).get("price") or {}
            amt, cur = p.get("amount"), p.get("currency")
            if amt is None:
                continue
            extra["offers"].append((amt, cur, (r or {}).get("listing", {}).get("indexed")))
            cr = self.rate_for(cur) if cur not in skipped else None
            if cr:
                values_ex.append(amt * cr)
            else:
                skipped.add(cur)
        if skipped:
            log("sem cotação para: %s (ofertas ignoradas)" % ", ".join(sorted(skipped)), "warn")
        if not values_ex:
            return dict(extra, count=0)
        vals = sorted(values_ex)
        # com 5+ ofertas, descarta a mais barata (costuma ser isca ou erro de preço)
        core = vals[1:] if len(vals) >= 5 else vals
        med = statistics.median(core)
        low, high = core[len(core) // 4], core[(3 * len(core)) // 4]
        other_rates = {c: self._rates[c][0] for c in {o[1] for o in extra["offers"]}
                       if c not in ("exalted", "divine") and c in self._rates}
        return {
            **extra, "count": len(values_ex), "rate": rate,
            "median_ex": med, "min_ex": vals[0], "low_ex": low, "high_ex": high,
            "median_div": (med / rate) if rate else None, "other_rates": other_rates,
        }


import sys

_TTY = sys.stdout.isatty()
LOG_PATH = os.path.join(HERE, "overlay.log")
_ANSI = re.compile(r"\033\[[0-9;]*m")


class _Tee:
    """Escreve no terminal (com cores) e em overlay.log (sem cores)."""

    def __init__(self, stream, fh):
        self.stream, self.fh = stream, fh

    def write(self, data):
        self.stream.write(data)
        self.fh.write(_ANSI.sub("", data))
        return len(data)

    def flush(self):
        self.stream.flush()
        self.fh.flush()

    def isatty(self):
        return self.stream.isatty()


def start_file_log():
    fh = open(LOG_PATH, "a", encoding="utf-8", buffering=1)
    fh.write("\n===== início %s =====\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
    sys.stdout = _Tee(sys.stdout, fh)
    sys.stderr = _Tee(sys.stderr, fh)


def _c(code, text):
    return "\033[%sm%s\033[0m" % (code, text) if _TTY else text


_KINDS = {
    "info": ("36", "•"),
    "item": ("33;1", "⧉"),
    "api": ("34", "→"),
    "ok": ("32;1", "✔"),
    "warn": ("33", "⚠"),
    "err": ("31;1", "✖"),
}


def log(msg, kind="info"):
    color, icon = _KINDS.get(kind, _KINDS["info"])
    ts = _c("2", time.strftime("%H:%M:%S"))
    print("%s %s %s" % (ts, _c(color, icon), msg), flush=True)


def log_block(title, lines, kind="ok"):
    color, icon = _KINDS[kind]
    ts = _c("2", time.strftime("%H:%M:%S"))
    print("%s %s %s" % (ts, _c(color, icon), _c("1", title)), flush=True)
    for i, ln in enumerate(lines):
        if isinstance(ln, tuple):  # linha "crua" (número grande), sem ramo
            print("         %s %s" % (_c("2", "│ "), ln[1]), flush=True)
            continue
        branch = "└─" if i == len(lines) - 1 else "├─"
        print("         %s %s" % (_c("2", branch), ln), flush=True)


# fonte de 3 linhas para os números grandes do preço
_BIG = {
    "0": ("┏━┓", "┃ ┃", "┗━┛"), "1": ("╺┓ ", " ┃ ", "╺┻╸"), "2": ("╺━┓", "┏━┛", "┗━╸"),
    "3": ("╺━┓", " ━┫", "╺━┛"), "4": ("╻ ╻", "┗━┫", "  ╹"), "5": ("┏━╸", "┗━┓", "╺━┛"),
    "6": ("┏━╸", "┣━┓", "┗━┛"), "7": ("╺━┓", "  ┃", "  ╹"), "8": ("┏━┓", "┣━┫", "┗━┛"),
    "9": ("┏━┓", "┗━┫", "╺━┛"), ".": (" ", " ", "•"), "?": ("╺━┓", " ┏┛", " ╹ "),
}


def big_rows(text):
    rows = ["", "", ""]
    for ch in text:
        glyph = _BIG.get(ch, (" ", " ", " "))
        for i in range(3):
            rows[i] += glyph[i] + " "
    return rows


def big_price(ex, div):
    """Três linhas: valor em ex (amarelo) e em div (ciano), em fonte grande."""
    a, b = big_rows(fmt(ex)), big_rows(fmt(div))
    out = []
    for i in range(3):
        la = "ex " if i == 1 else "   "
        lb = "div" if i == 1 else "   "
        out.append(("raw", "%s %s    %s %s" % (_c("33;1", a[i]), _c("33", la),
                                               _c("36;1", b[i]), _c("36", lb))))
    return out


_RARITY_COLOR = {"Unique": "38;5;208", "Rare": "33", "Magic": "34", "Currency": "37", "Gem": "36"}

CUR_SHORT = {"exalted": "ex", "divine": "div", "chaos": "c"}


def log_result(item, r, secs):
    color = _RARITY_COLOR.get(item["rarity"], "37")
    title = _c(color + ";1", item["name"] or item["type"])
    if item["name"]:
        title += _c("2", "  ·  ") + item["type"]
    info = [item["rarity"] or "?", item["class"]]
    if item.get("ilvl"):
        info.append("ilvl %d" % item["ilvl"])
    if item.get("corrupted"):
        info.append(_c("31", "corrompido"))
    lines = [_c("2", "  ·  ".join(info))]
    if r.get("count"):
        lines.append(_c("2", "preço médio"))
        lines.extend(big_price(r["median_ex"], r["median_div"]))
        lines.append("faixa   %s–%s ex  (mínimo %s ex)" % (fmt(r.get("low_ex")), fmt(r.get("high_ex")), fmt(r["min_ex"])))
        for c, v in sorted(r.get("other_rates", {}).items()):
            lines.append("câmbio  1 %s ≈ %s ex" % (CUR_SHORT.get(c, c), fmt(v)))
        offers = ", ".join("%s %s" % (fmt(o[0]), CUR_SHORT.get(o[1], o[1])) for o in r["offers"])
        lines.append("ofertas " + _c("2", offers))
        lines.append("base    %d de %d ofertas · %s" % (r["count"], r["total"], r["mode"]))
        if r["count"] < 5:
            lines.append(_c("33", "atenção poucas ofertas, preço pouco confiável"))
        lines.append("câmbio  1 div ≈ %s ex" % fmt(r.get("rate")))
    else:
        lines.append(_c("33", "sem ofertas") + " (%s, total %s)" % (r["mode"], r.get("total", 0)))
    for txt, mn in r.get("used_mods", []):
        lines.append("mod     %s %s" % (txt, _c("2", "(mín %s)" % fmt(mn)) if mn else ""))
    log_block("%s  %s" % (title, _c("2", "%.1fs" % secs)), lines, "ok" if r.get("count") else "warn")


def banner(cfg):
    line = _c("2", "─" * 52)
    print(line)
    print("  " + _c("33;1", "PoE2 Price Overlay") + _c("2", "  ·  Ctrl+C para sair"))
    print(line)
    rows = [
        ("Liga", cfg["league"]),
        ("API", cfg["api_base"]),
        ("Status", cfg.get("status", "securable")),
        ("Ofertas", str(cfg.get("listings", 10))),
        ("Login", _c("32", "configurado") if cfg.get("poesessid") else _c("33", "sem POESESSID")),
    ]
    for k, v in rows:
        print("  %s %s" % (_c("2", k.ljust(8)), v))
    print(line, flush=True)


def game_window_bounds(owners):
    """(x, y, w, h) da janela do jogo em coordenadas do CoreGraphics (origem no topo)."""
    from Quartz import (CGWindowListCopyWindowInfo, kCGNullWindowID,
                        kCGWindowListExcludeDesktopElements, kCGWindowListOptionOnScreenOnly)
    infos = CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID) or []
    best, low = None, [o.lower() for o in owners]
    for w in infos:
        owner = str(w.get("kCGWindowOwnerName") or "").lower()
        if w.get("kCGWindowLayer", 0) != 0 or not any(o in owner for o in low):
            continue
        b = w.get("kCGWindowBounds") or {}
        area = b.get("Width", 0) * b.get("Height", 0)
        if area > 200 * 200 and (best is None or area > best[4]):
            best = (b["X"], b["Y"], b["Width"], b["Height"], area)
    return best[:4] if best else None


def hide_deadline(cfg):
    """Quando o painel some sozinho; 0 = só fecha no ✕ ou na próxima consulta."""
    secs = cfg.get("overlay_seconds") or 0
    return time.time() + secs if secs > 0 else 0


def ago(indexed):
    """'2026-12-18T10:00:00Z' -> 'há 2h'"""
    if not indexed:
        return ""
    from datetime import datetime, timezone
    try:
        t = datetime.strptime(indexed[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    sec = (datetime.now(timezone.utc) - t).total_seconds()
    if sec < 3600:
        return "há %d min" % max(1, sec // 60)
    if sec < 86400:
        return "há %dh" % (sec // 3600)
    return "há %dd" % (sec // 86400)


def recent_offers(offers, n=5):
    """As n ofertas cadastradas mais recentemente."""
    return sorted(offers, key=lambda o: o[2] or "", reverse=True)[:n]


def fmt(n):
    if n is None:
        return "?"
    return ("%.0f" % n) if n >= 10 else ("%.2f" % n).rstrip("0").rstrip(".")


def format_result(item, r):
    title = item["name"] or item["type"]
    if r.get("count", 0) == 0:
        return "%s\nSem ofertas (%s, total %s)" % (title, r["mode"], r.get("total", 0))
    lines = [
        title,
        "Médio: %s ex  ·  %s div" % (fmt(r["median_ex"]), fmt(r["median_div"])),
        "Mínimo: %s ex" % fmt(r["min_ex"]),
        "%d de %d ofertas · %s" % (r["count"], r["total"], r["mode"]),
    ]
    if r.get("rate"):
        lines.append("1 div ≈ %s ex" % fmt(r["rate"]))
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Overlay (Cocoa / PyObjC)
# --------------------------------------------------------------------------

def run_app():
    import warnings
    import objc
    warnings.filterwarnings("ignore", category=objc.ObjCPointerWarning)
    from AppKit import (
        NSApplication, NSApplicationActivationPolicyAccessory, NSBackingStoreBuffered,
        NSColor, NSFont, NSMakeRect, NSMenu, NSMenuItem, NSPanel, NSPasteboard,
        NSPasteboardTypeString, NSScreen, NSStatusBar, NSTextField,
        NSVariableStatusItemLength, NSWindowStyleMaskBorderless,
        NSWindowStyleMaskNonactivatingPanel,
    )
    from Foundation import NSObject, NSTimer
    from PyObjCTools import AppHelper

    start_file_log()
    cfg = load_config()
    api = TradeAPI(cfg)
    W, H = 330, 470          # H é só a altura máxima; o painel encolhe para caber o conteúdo
    MIN_W = 250              # largura mínima quando estreita para caber fora da janela do jogo
    ICON_W, ICON_H = 70, 80
    from AppKit import (NSAttributedString, NSBox, NSData, NSFontAttributeName,
                        NSForegroundColorAttributeName, NSImage, NSImageView,
                        NSMutableAttributedString, NSTextAlignmentCenter)

    def rgb(r, g, b, a=1.0):
        return NSColor.colorWithCalibratedRed_green_blue_alpha_(r / 255.0, g / 255.0, b / 255.0, a)

    RARITY_RGB = {"Unique": (175, 96, 37), "Rare": (255, 255, 119), "Magic": (136, 136, 255),
                  "Normal": (200, 200, 200), "Currency": (170, 158, 130), "Gem": (27, 162, 155)}
    GOLD = rgb(163, 141, 109)
    EX_COLOR, DIV_COLOR, DIM = rgb(240, 200, 90), rgb(120, 200, 230), rgb(127, 127, 127)

    def font(name, size, bold=False):
        f = NSFont.fontWithName_size_(name, size)
        if f is None:
            f = NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size)
        return f

    from AppKit import NSMutableParagraphStyle, NSParagraphStyleAttributeName
    _center = NSMutableParagraphStyle.alloc().init()
    _center.setAlignment_(NSTextAlignmentCenter)

    def attr(parts):
        """parts = [(texto, tamanho, cor, negrito)] -> NSAttributedString centralizado"""
        out = NSMutableAttributedString.alloc().init()
        for text, size, color, bold in parts:
            f = NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size)
            out.appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(
                text, {NSFontAttributeName: f, NSForegroundColorAttributeName: color,
                       NSParagraphStyleAttributeName: _center}))
        return out

    def label(x, y, w, h):
        t = NSTextField.alloc().initWithFrame_(NSMakeRect(x, y, w, h))
        t.setEditable_(False)
        t.setBordered_(False)
        t.setDrawsBackground_(False)
        t.setSelectable_(False)
        return t

    class Controller(NSObject):
        def init(self):
            self = objc.super(Controller, self).init()
            self.pb = NSPasteboard.generalPasteboard()
            self.change = self.pb.changeCount()
            self.busy = False
            self.hide_at = 0
            self._build_panel()
            self._build_menu()
            self._setup_mouse()
            self._setup_close_click()
            self._setup_toggle_key()
            self._mini = bool(read_state().get("minimized"))
            self._state_mtime = 0
            NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                0.1, self, "tick:", None, True)
            return self

        @objc.python_method
        def _build_panel(self):
            rect = NSMakeRect(0, 0, W, H)
            p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                rect, NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
                NSBackingStoreBuffered, False)
            # nível da janela: 25 = status (padrão); 1000 = protetor de tela (mais alto)
            p.setLevel_(int(cfg.get("panel_level", 25)))
            # canJoinAllSpaces | stationary | fullScreenAuxiliary
            p.setCollectionBehavior_(1 | 16 | 256)
            p.setIgnoresMouseEvents_(True)
            p.setHidesOnDeactivate_(False)  # NSPanel some quando o app não está ativo
            p.setFloatingPanel_(True)
            p.setOpaque_(False)
            p.setHasShadow_(True)
            p.setBackgroundColor_(NSColor.clearColor())
            cv = p.contentView()
            cv.setWantsLayer_(True)
            layer = cv.layer()
            layer.setBackgroundColor_(rgb(8, 6, 5, 0.94).CGColor())
            layer.setBorderColor_(GOLD.CGColor())
            layer.setBorderWidth_(1.5)
            layer.setCornerRadius_(6)

            # cabeçalho no estilo da tooltip do jogo: nome + base centralizados
            self.title = label(10, H - 34, W - 20, 24)
            self.title.setAlignment_(NSTextAlignmentCenter)
            self.title.setFont_(font("Georgia-Bold", 17, True))
            self.subtitle = label(10, H - 54, W - 20, 20)
            self.subtitle.setAlignment_(NSTextAlignmentCenter)
            self.subtitle.setFont_(font("Georgia", 14))
            sep = NSBox.alloc().initWithFrame_(NSMakeRect(14, H - 62, W - 28, 1))
            sep.setBoxType_(4)  # NSBoxCustom
            sep.setBorderColor_(GOLD)
            sep.setFillColor_(GOLD)
            sep.setBorderWidth_(0)

            # ícone do item à esquerda, preço à direita
            # ícone centralizado logo abaixo do título; textos centralizados embaixo dele
            icon_y = H - 70 - ICON_H
            self.icon = NSImageView.alloc().initWithFrame_(NSMakeRect((W - ICON_W) / 2, icon_y, ICON_W, ICON_H))
            self.icon.setImageScaling_(3)  # proporcional, sem esticar
            self.body = label(12, 8, W - 24, icon_y - 14)
            from AppKit import NSButton
            self.close_btn = NSButton.alloc().initWithFrame_(NSMakeRect(W - 30, H - 30, 24, 24))
            self.close_btn.setBordered_(False)
            self.close_btn.setAttributedTitle_(attr([("✕", 15, GOLD, True)]))
            self.close_btn.setEnabled_(True)
            self.sep = sep
            for v in (self.title, self.subtitle, sep, self.icon, self.body, self.close_btn):
                cv.addSubview_(v)
            self.panel = p
            self._h = H
            self._w = W
            self._has_icon = False

        @objc.python_method
        def _fit(self, has_icon):
            """Encolhe o painel para a altura do conteúdo, mantendo o topo no lugar."""
            w = self._w
            bh = self.body.cell().cellSizeForBounds_(NSMakeRect(0, 0, w - 24, 5000)).height
            icon_h = ICON_H + 8 if has_icon else 0
            h = int(min(H, max(120, 66 + icon_h + bh + 14)))
            self._h = h
            f = self.panel.frame()
            top = f.origin.y + f.size.height
            self.panel.setFrame_display_(NSMakeRect(f.origin.x, top - h, w, h), True)
            self.title.setFrame_(NSMakeRect(10, h - 34, w - 20, 24))
            self.subtitle.setFrame_(NSMakeRect(10, h - 54, w - 20, 20))
            self.sep.setFrame_(NSMakeRect(14, h - 62, w - 28, 1))
            icon_y = h - 66 - ICON_H
            self.icon.setFrame_(NSMakeRect((w - ICON_W) / 2, icon_y, ICON_W, ICON_H))
            self.icon.setHidden_(not has_icon)
            body_top = (icon_y - 6) if has_icon else (h - 68)
            self.body.setFrame_(NSMakeRect(12, 8, w - 24, body_top - 8))
            self.close_btn.setFrameOrigin_((w - 30, h - 30))

        @objc.python_method
        def _render(self, title, subtitle, rarity, body, icon_bytes=None):
            c = rgb(*RARITY_RGB.get(rarity, (200, 200, 200)))
            self.title.setStringValue_(title or "")
            self.title.setTextColor_(c)
            self.subtitle.setStringValue_(subtitle or "")
            self.subtitle.setTextColor_(c)
            self.body.setAttributedStringValue_(body)
            img = None
            if icon_bytes:
                img = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(icon_bytes, len(icon_bytes)))
            self.icon.setImage_(img)
            self._has_icon = img is not None
            self._fit(self._has_icon)
            self._place()
            self.panel.orderFrontRegardless()
            self.hide_at = hide_deadline(cfg)

        @objc.python_method
        def _render_result(self, item, r, icon_bytes):
            parts = []
            if r.get("count"):
                base = "mais baratas" if cfg.get("price_from", "recent") == "cheapest" else "mais recentes"
                parts += [("preço médio · %d ofertas %s\n" % (r["count"], base), 11, DIM, False),
                          (fmt(r["median_ex"]), 40, EX_COLOR, True), (" ex\n", 18, EX_COLOR, False),
                          (fmt(r["median_div"]), 32, DIV_COLOR, True), (" div\n", 16, DIV_COLOR, False),
                          ("faixa %s–%s ex  ·  %d/%d ofertas\n" % (fmt(r.get("low_ex")), fmt(r.get("high_ex")), r["count"], r["total"]),
                           11, DIM, False)]
                rates = ["1 div ≈ %s ex" % fmt(r["rate"])] if r.get("rate") else []
                rates += ["1 %s ≈ %s ex" % (CUR_SHORT.get(c, c), fmt(v))
                          for c, v in sorted(r.get("other_rates", {}).items())]
                if rates:
                    parts.append(("  ·  ".join(rates), 11, DIM, False))
                if r["count"] < 5:
                    parts.append(("\n⚠ poucas ofertas: preço pouco confiável", 11, rgb(230, 120, 60), True))
                rec = recent_offers(r.get("offers", []))
                if rec:
                    parts.append(("\n\núltimas ofertas cadastradas\n", 11, DIM, False))
                    for amt, cur, idx in rec:
                        c = EX_COLOR if cur == "exalted" else DIV_COLOR if cur == "divine" else rgb(200, 200, 200)
                        parts.append(("%s %s" % (fmt(amt), CUR_SHORT.get(cur, cur)), 13, c, True))
                        parts.append(("   %s\n" % ago(idx), 11, DIM, False))
            else:
                parts += [("sem ofertas com preço\n", 15, EX_COLOR, True),
                          ("%s anúncios no total · %s" % (r.get("total", 0), r["mode"]), 11, DIM, False)]
            self._render(item["name"] or item["type"], item["type"] if item["name"] else item["class"],
                         item["rarity"], attr(parts), icon_bytes)

        @objc.python_method
        def _build_menu(self):
            self.status = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
            self.status.button().setTitle_("PoE2 $")
            menu = NSMenu.alloc().init()
            menu.addItemWithTitle_action_keyEquivalent_("Mostrar último resultado", "showLast:", "")
            menu.addItemWithTitle_action_keyEquivalent_("Voltar a seguir a janela do jogo", "resetPosition:", "")
            menu.addItem_(NSMenuItem.separatorItem())
            menu.addItemWithTitle_action_keyEquivalent_("Sair", "terminate:", "q")
            for it in menu.itemArray():
                if it.action() in ("showLast:", "resetPosition:"):
                    it.setTarget_(self)
            self.status.setMenu_(menu)

        @objc.python_method
        def _place(self):
            pos = cfg.get("panel_pos")
            if pos:  # posição escolhida arrastando o painel (guarda o topo: a altura varia)
                top = pos[1] if len(pos) > 2 else pos[1] + 470  # formato antigo guardava a base
                self.panel.setFrameOrigin_((pos[0], top - self._h))
                return
            # padrão: colado à direita da janela do jogo, alinhado ao topo dela
            if cfg.get("follow_game", True):
                b = game_window_bounds([cfg.get("game_app", "Path of Exile")])
                if b:
                    self._game_bounds = b
                    gx, gy, gw, gh = b
                    main_h = NSScreen.screens()[0].frame().size.height
                    top = main_h - gy  # CoreGraphics (topo) -> Cocoa (base)
                    off = cfg.get("panel_offset")
                    if off:  # posição escolhida arrastando, relativa ao canto superior direito do jogo
                        self.panel.setFrameOrigin_((gx + gw + off[0], top + off[1] - self._h))
                        return
                    x = gx + gw + 8
                    # só fica do lado de fora se couber na MESMA tela do jogo; senão (jogo em
                    # tela cheia ou encostado na borda), fica por dentro, no canto superior direito
                    cx, cy = gx + gw / 2, main_h - (gy + gh / 2)
                    gs = next((sc.frame() for sc in NSScreen.screens()
                               if sc.frame().origin.x <= cx <= sc.frame().origin.x + sc.frame().size.width
                               and sc.frame().origin.y <= cy <= sc.frame().origin.y + sc.frame().size.height), None)
                    room = (gs.origin.x + gs.size.width - x) if gs else 0
                    # jogo em janela com pouco espaço à direita: estreita o painel (até MIN_W) para ficar fora
                    want_w = int(max(MIN_W, min(W, room)))
                    if want_w != self._w:
                        self._w = want_w
                        self._fit(self._has_icon)
                    fits = bool(gs) and room >= MIN_W and top - self._h >= gs.origin.y
                    if not fits:
                        if self._w != W:
                            self._w = W
                            self._fit(self._has_icon)
                        x = gx + gw - W - 12
                        top -= 12
                    self.panel.setFrameOrigin_((x, top - self._h))
                    return
            # sem janela do jogo: canto superior direito da tela onde está o mouse
            from AppKit import NSEvent
            mouse = NSEvent.mouseLocation()
            screen = NSScreen.mainScreen()
            for sc in NSScreen.screens():
                f = sc.frame()
                if (f.origin.x <= mouse.x <= f.origin.x + f.size.width
                        and f.origin.y <= mouse.y <= f.origin.y + f.size.height):
                    screen = sc
                    break
            f = screen.frame()
            self.panel.setFrameOrigin_((f.origin.x + f.size.width - W - 20,
                                        f.origin.y + f.size.height - self._h - 40))

        def show_(self, text):
            """Mensagem simples (consultando, erro): 1ª linha no título, resto no corpo."""
            lines = text.split("\n")
            title = lines[0] if len(lines) > 1 else ""
            body = "\n".join(lines[1:]) if len(lines) > 1 else text
            self._render(title, "", getattr(self, "_rarity", ""), attr([(body, 14, EX_COLOR, False)]))
            if cfg.get("notify") and not text.endswith("Consultando…"):
                self._notify(text)

        @objc.python_method
        def _notify(self, text):
            import subprocess
            lines = text.split("\n")
            esc = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')
            script = 'display notification "%s" with title "%s"' % (
                esc(" · ".join(lines[1:3])), esc(lines[0]))
            subprocess.Popen(["osascript", "-e", script])

        def resetPosition_(self, _):
            cfg["panel_pos"] = cfg["panel_offset"] = None
            save_config_key("panel_pos", None)
            save_config_key("panel_offset", None)
            self._place()
            log("painel voltou a seguir a janela do jogo", "ok")

        def closePanel_(self, _):
            self.panel.orderOut_(None)
            self.panel.setIgnoresMouseEvents_(True)
            self.hide_at = 0

        @objc.python_method
        def _setup_close_click(self):
            """O painel nunca recebe clique (o jogo não perde o foco). Um monitor global
            observa o mouse: clique no ✕ fecha; clicar e arrastar no título move o painel."""
            from AppKit import (NSEvent, NSEventMaskLeftMouseDown, NSEventMaskLeftMouseDragged,
                                NSEventMaskLeftMouseUp)
            self._drag = None

            def handler(event):
                try:
                    t = event.type()
                    m = NSEvent.mouseLocation()
                    if t == 1:  # LeftMouseDown
                        if not self.panel.isVisible():
                            return
                        f = self.panel.frame()
                        top = f.origin.y + H
                        inside_x = f.origin.x <= m.x <= f.origin.x + f.size.width
                        if inside_x and m.x >= f.origin.x + f.size.width - 36 and top - 36 <= m.y <= top:
                            self.closePanel_(None)
                        elif inside_x and top - 64 <= m.y <= top:  # faixa do título
                            self._drag = (m.x, m.y, f.origin.x, f.origin.y)
                            self.hide_at = hide_deadline(cfg)
                    elif t == 6 and self._drag:  # LeftMouseDragged
                        mx, my, ox, oy = self._drag
                        self.panel.setFrameOrigin_((ox + m.x - mx, oy + m.y - my))
                    elif t == 2 and self._drag:  # LeftMouseUp
                        self._drag = None
                        fr = self.panel.frame()
                        b = game_window_bounds([cfg.get("game_app", "Path of Exile")]) \
                            if cfg.get("follow_game", True) else None
                        if b:  # guarda a posição RELATIVA ao canto superior direito do jogo: continua seguindo
                            gx, gy, gw, gh = b
                            main_h = NSScreen.screens()[0].frame().size.height
                            off = [round(fr.origin.x - (gx + gw)), round(fr.origin.y + fr.size.height - (main_h - gy))]
                            cfg["panel_offset"], cfg["panel_pos"] = off, None
                            save_config_key("panel_offset", off)
                            save_config_key("panel_pos", None)
                        else:
                            new = [round(fr.origin.x), round(fr.origin.y + fr.size.height), "top"]
                            cfg["panel_pos"] = new
                            save_config_key("panel_pos", new)
                except Exception:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()

            mask = NSEventMaskLeftMouseDown | NSEventMaskLeftMouseDragged | NSEventMaskLeftMouseUp
            self._close_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, handler)

        def showLast_(self, _):
            self._place()
            self.panel.orderFrontRegardless()
            self.hide_at = hide_deadline(cfg)

        @objc.python_method
        def _setup_mouse(self):
            """Gatilho (botão do mouse ou tecla) -> simula o atalho de copiar item no jogo.

            Com "debug_input": true, mostra no terminal tudo o que chega do mouse e do
            teclado, para descobrir o que o botão realmente envia.
            """
            from AppKit import (NSEvent, NSEventMaskKeyDown, NSEventMaskOtherMouseDown,
                                NSEventMaskSystemDefined)
            from ApplicationServices import AXIsProcessTrustedWithOptions
            btn = cfg.get("mouse_button")
            key = cfg.get("trigger_key")  # ex.: {"code": 105, "mods": []}  (105 = F13)
            debug = cfg.get("debug_input", False)
            if btn is None and not key and not debug:
                return
            if not AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True}):
                log("dê permissão de Acessibilidade ao app do terminal em Ajustes do Sistema "
                    "→ Privacidade e Segurança → Acessibilidade, e reinicie o overlay", "warn")
            self._last_click = 0.0
            MODS = {"cmd": 1 << 20, "alt": 1 << 19, "ctrl": 1 << 18, "shift": 1 << 17}

            def mods_of(flags):
                return [m for m, bit in MODS.items() if flags & bit]

            def fire():
                # só dispara com o jogo em primeiro plano (Cmd+Z em outro app continua sendo "desfazer")
                from AppKit import NSWorkspace
                front = NSWorkspace.sharedWorkspace().frontmostApplication()
                name = (front.localizedName() or "") if front else ""
                want = cfg.get("game_app", "Path of Exile")
                if want and want.lower() not in name.lower():
                    log(_c("2", "gatilho ignorado: app em primeiro plano é \"%s\", não o jogo" % name))
                    return
                if time.time() - self._last_click < 0.8:  # evita disparo duplo
                    return
                self._last_click = time.time()
                self._send_copy()

            def handler(event):
                try:
                    t = event.type()
                    if t == 25:  # OtherMouseDown
                        n = event.buttonNumber()
                        if n == btn:
                            return fire()
                        if debug:
                            log("🖱  botão do mouse %d  → para usar: \"mouse_button\": %d" % (n, n), "info")
                    elif t == 10:  # KeyDown
                        code, mods = event.keyCode(), mods_of(event.modifierFlags())
                        if code == 8 and "cmd" in mods:  # o nosso próprio Cmd+C
                            return
                        if key and code == key.get("code") and sorted(mods) == sorted(key.get("mods", [])):
                            return fire()
                        if debug:
                            log("⌨  tecla code=%d mods=%s  → para usar: \"trigger_key\": {\"code\": %d, \"mods\": %s}"
                                % (code, mods, code, json.dumps(mods)), "info")
                    elif t == 14 and event.subtype() == 8 and debug:  # tecla de mídia
                        d = event.data1()
                        if ((d & 0xFF00) >> 8) == 0xA:
                            names = {0: "volume +", 1: "volume −", 7: "mudo", 16: "play/pause"}
                            log("🔊 tecla de mídia: %s  → não dá para usar; troque o botão no app do mouse"
                                % names.get((d & 0xFFFF0000) >> 16, "?"), "warn")
                except Exception:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()

            mask = NSEventMaskOtherMouseDown | NSEventMaskKeyDown | NSEventMaskSystemDefined
            self._mouse_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, handler)
            if btn is not None:
                log("botão do mouse %d copia o item sob o cursor" % btn, "ok")
            if key:
                log("tecla code=%s %s copia o item sob o cursor" % (key.get("code"), key.get("mods", [])), "ok")
            if debug:
                log("modo diagnóstico ligado: aperte o botão do mouse para ver o que ele envia", "warn")

        @objc.python_method
        def _send_copy(self):
            # espera o botão/tecla do gatilho ser solto antes de mandar o atalho
            delay = cfg.get("copy_delay_ms", 150) / 1000.0
            AppHelper.callLater(delay, self._post_copy)

        @objc.python_method
        def _post_copy(self):
            from Quartz import (CGEventCreateKeyboardEvent, CGEventPost, CGEventSetFlags,
                                kCGEventFlagMaskAlternate, kCGEventFlagMaskCommand,
                                kCGEventFlagMaskControl, kCGHIDEventTap, kCGSessionEventTap)
            mod_keys = {"cmd": (55, kCGEventFlagMaskCommand), "ctrl": (59, kCGEventFlagMaskControl),
                        "alt": (58, kCGEventFlagMaskAlternate)}
            mods = [mod_keys[m] for m in cfg.get("copy_modifiers", ["cmd"])]
            flags = 0
            for _, f in mods:
                flags |= f
            tap = kCGSessionEventTap if cfg.get("copy_tap", "hid") == "session" else kCGHIDEventTap

            def post(code, down, fl):
                ev = CGEventCreateKeyboardEvent(None, code, down)
                CGEventSetFlags(ev, fl)
                CGEventPost(tap, ev)

            # sequência completa, como um teclado de verdade: Cmd ↓, C ↓, C ↑, Cmd ↑
            for code, _ in mods:
                post(code, True, flags)
            post(8, True, flags)   # 8 = tecla C
            post(8, False, flags)
            for code, _ in mods:
                post(code, False, 0)
            log(_c("2", "atalho de copiar enviado ao jogo"))
            self._expect_item_until = time.time() + 1.5

        @objc.python_method
        def _setup_toggle_key(self):
            """Tecla que minimiza/abre os dois overlays (padrão: a tecla à esquerda do 1).

            Se a barra do baú estiver rodando, ela cuida da tecla e grava o estado; aqui só
            seguimos o arquivo. Sem a barra, este painel alterna sozinho.
            """
            from AppKit import NSEvent, NSEventMaskKeyDown
            tk = cfg.get("toggle_key", {"code": [50, 10], "mods": []})  # tecla à esquerda do 1 (ANSI 50 / ISO 10)
            if not tk:
                return
            MODS = {"cmd": 1 << 20, "alt": 1 << 19, "ctrl": 1 << 18, "shift": 1 << 17}

            def handler(event):
                try:
                    mods = [m for m, b in MODS.items() if event.modifierFlags() & b]
                    codes = tk.get("code") if isinstance(tk.get("code"), list) else [tk.get("code")]
                    if event.keyCode() in codes and sorted(mods) == sorted(tk.get("mods", [])):
                        if not pid_alive(read_state().get("bar_pid")):
                            write_state(minimized=not self._mini)
                except Exception:  # noqa: BLE001
                    pass
            self._toggle_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(NSEventMaskKeyDown, handler)

        @objc.python_method
        def _sync_state(self):
            try:
                m = os.path.getmtime(STATE_PATH)
            except OSError:
                return
            if m == self._state_mtime:
                return
            self._state_mtime = m
            mini = bool(read_state().get("minimized"))
            if mini == self._mini:
                return
            self._mini = mini
            if mini:
                self._was_visible = bool(self.panel.isVisible())
                self.panel.orderOut_(None)
            elif getattr(self, "_was_visible", False):
                self._place()
                self.panel.orderFrontRegardless()

        def tick_(self, _):
            try:
                self._sync_state()
                self._tick()
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()

        @objc.python_method
        def _tick(self):
            exp = getattr(self, "_expect_item_until", 0)
            if exp and time.time() > exp:
                self._expect_item_until = 0
                log("o jogo não copiou o item (nada novo na área de transferência). "
                    "Mouse em cima do item? Tente \"copy_tap\": \"session\" no config.json", "warn")
            if (self.panel.isVisible() and not cfg.get("panel_pos") and cfg.get("follow_game", True)
                    and time.time() - getattr(self, "_last_follow", 0) > 1.0):
                self._last_follow = time.time()
                if game_window_bounds([cfg.get("game_app", "Path of Exile")]) != getattr(self, "_game_bounds", None):
                    self._place()
            if self.hide_at and time.time() > self.hide_at:
                self.panel.orderOut_(None)
                self.hide_at = 0
            cc = self.pb.changeCount()
            if cc == self.change:
                return
            self.change = cc
            text = self.pb.stringForType_(NSPasteboardTypeString) or ""
            item = parse_item(text)
            if not item:
                return
            title = item["name"] + " · " + item["type"] if item["name"] else item["type"]
            log("%s %s" % (_c("1", title), _c("2", "(%s, %d mods)" % (item["rarity"] or "?", len(item["mods"])))), "item")
            self._expect_item_until = 0
            # limpa a área de transferência para que copiar o MESMO item de novo
            # também seja detectado
            self.pb.clearContents()
            self.change = self.pb.changeCount()
            if self.busy:
                log("consulta anterior ainda em andamento", "warn")
                self.show_("Aguarde a consulta anterior…")
                return
            self.busy = True
            self._rarity = item["rarity"]
            self.show_("%s\nConsultando…" % (item["name"] or item["type"]))
            threading.Thread(target=self._worker, args=(item,), daemon=True).start()

        @objc.python_method
        def _worker(self, item):
            t0 = time.time()
            r = icon = None
            try:
                r = api.price(item)
                msg = format_result(item, r)
                log_result(item, r, time.time() - t0)
                icon = api.icon_bytes(r.get("icon"))
            except RateLimited as e:
                msg = "Rate limit da API.\nTente de novo em ~%ss." % e.args[0]
                log("rate limit, aguarde ~%ss" % e.args[0], "warn")
            except Exception as e:  # noqa: BLE001
                msg = "Erro: %s" % e
                log(str(e), "err")
            AppHelper.callAfter(self._done, (item, r, icon, msg))

        @objc.python_method
        def _done(self, payload):
            item, r, icon, msg = payload
            self.busy = False
            if r is None:
                self.show_(msg)
                return
            self._render_result(item, r, icon)
            if cfg.get("notify"):
                self._notify(msg)

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    ctrl = Controller.alloc().init()  # noqa: F841 (mantém referência viva)

    if "--demo" in sys.argv:  # mostra um resultado fictício, sem rede
        def demo():
            item = {"name": "Edge of Confluence", "type": "Arced Blade", "class": "Two Hand Swords",
                    "rarity": "Unique", "mods": [], "ilvl": 65, "corrupted": False}
            r = {"mode": "único", "total": 58, "count": 10, "rate": 152, "median_ex": 186.5,
                 "min_ex": 140, "low_ex": 150, "high_ex": 210, "median_div": 1.23, "used_mods": [], "url": "",
                 "offers": [(140, "exalted", "2026-12-18T09:00:00Z"), (1, "divine", "2026-12-18T20:40:00Z"),
                            (160, "exalted", "2026-12-17T10:00:00Z"), (1.2, "divine", "2026-12-18T18:00:00Z"),
                            (300, "chaos", "2026-12-18T21:10:00Z"), (200, "exalted", "2026-12-15T10:00:00Z")]}
            icon = None
            if "--icon" in sys.argv:
                with open(sys.argv[sys.argv.index("--icon") + 1], "rb") as f:
                    icon = f.read()
            ctrl._render_result(item, r, icon)
            if "--png" in sys.argv:  # salva um print do painel e sai
                from AppKit import NSBitmapImageFileTypePNG
                v = ctrl.panel.contentView()
                rep = v.bitmapImageRepForCachingDisplayInRect_(v.bounds())
                v.cacheDisplayInRect_toBitmapImageRep_(v.bounds(), rep)
                rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(
                    sys.argv[sys.argv.index("--png") + 1], True)
                os._exit(0)
        AppHelper.callLater(0.5, demo)
    import signal
    signal.signal(signal.SIGINT, lambda *_: (print("\nencerrando…", flush=True), os._exit(0)))
    banner(cfg)
    log("pronto, copie um item no jogo · arraste o painel pelo título para mudar de lugar", "ok")
    AppHelper.runEventLoop()


if __name__ == "__main__":
    run_app()
