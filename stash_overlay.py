#!/usr/bin/env python3
"""Barra horizontal com os itens do baú, embaixo da janela do jogo (macOS, PyObjC).

- Varre a aba marcada (stash.trade.tab_tags) a cada `overlay.scan_seconds`
  segundos (padrão 120, mínimo 30; F10 força uma varredura) usando o mesmo código do stash_pricer.py. Os preços
  ficam em cache (cache_ttl_minutes), então a cada ciclo só a busca pela
  conta é refeita; o limitador respeita os headers de rate limit da GGG.
- Mostra os itens do mais caro para o mais barato: ícone, ex e div.
  Se não couberem na largura, a faixa rola sozinha (o painel não recebe
  clique, para não roubar o foco do jogo).
- Fica colada embaixo da janela do jogo e acompanha se ela mudar de lugar.
  Se não houver espaço embaixo (tela cheia), fica por dentro, na borda de baixo.

Uso:
  ./start.sh stash               # contra a API (o usuário roda)
  ./start.sh offline             # fixtures, sem rede
  ./start.sh stash --offline --snapshot /caminho/print.png   # gera um PNG e sai
"""
import argparse
import hashlib
import json
import os
import queue
import threading
import time
import urllib.parse
import urllib.request

import stash_pricer as sp

HERE = sp.HERE
ICON_DIR = os.path.join(HERE, ".cache", "icons")
ICON_HOSTS = ("web.poecdn.com", "www.pathofexile.com", "pathofexile.com", "pathofexile2.com")

DEFAULTS = {
    "scan_seconds": 60,         # automático; mínimo 30. Preços ficam em cache, então cada ciclo custa ~1–2 buscas
    "rescan_key": {"code": 109, "mods": []},   # F10 (keyCode do macOS); T é atalho de skill no jogo
    "rescan_cooldown": 20,
    # tecla à esquerda do 1 (' no ABNT, ` no US): minimiza os dois. keyCode 50 em teclado ANSI,
    # 10 em teclado ISO (MacBook brasileiro/europeu); por isso os dois.
    "toggle_key": {"code": [50, 10], "mods": []},       # segundos mínimos entre varreduras forçadas
    "height": 146,
    "cell_width": 220,
    "header_width": 210,
    "price_ttl_minutes": 360,
    "minimap": True,             # mini baú ao lado do ícone, com a posição do item pintada
    "tab_size": 12,              # células por lado do baú (12 = aba normal; 24 = quad)    # histórico: preço de cada item vale 6 h antes de reconsultar
    "scroll_speed": 60,          # pixels por segundo
    "scroll_on_hover": True,     # só rola com o mouse em cima da barra (False = rola sempre)
    "max_items": 200,
    "game_window_owners": ["Path of Exile 2", "Path of Exile", "PathOfExile", "PathOfExileClient"],
    "panel_level": 25,
}


# --------------------------------------------------------------------------
# Log no terminal (mesmo estilo do overlay de preço: bloco com número grande)
# --------------------------------------------------------------------------

_c = sp._c
_BIG = {
    "0": ("┏━┓", "┃ ┃", "┗━┛"), "1": ("╺┓ ", " ┃ ", "╺┻╸"), "2": ("╺━┓", "┏━┛", "┗━╸"),
    "3": ("╺━┓", " ━┫", "╺━┛"), "4": ("╻ ╻", "┗━┫", "  ╹"), "5": ("┏━╸", "┗━┓", "╺━┛"),
    "6": ("┏━╸", "┣━┓", "┗━┛"), "7": ("╺━┓", "  ┃", "  ╹"), "8": ("┏━┓", "┣━┫", "┗━┛"),
    "9": ("┏━┓", "┗━┫", "╺━┛"), ".": (" ", " ", "•"), "?": ("╺━┓", " ┏┛", " ╹ "),
}
_RARITY_COLOR = {"Unique": "38;5;208", "Rare": "33", "Magic": "34", "Currency": "37", "Gem": "36"}


def _big_rows(text):
    rows = ["", "", ""]
    for ch in text:
        g = _BIG.get(ch, (" ", " ", " "))
        for i in range(3):
            rows[i] += g[i] + " "
    return rows


def _big_price(ex, div):
    a, b = _big_rows(sp.fmt(ex)), _big_rows(sp.fmt(div) if div is not None else "?")
    return [("raw", "%s %s    %s %s" % (_c("33;1", a[i]), _c("33", "ex " if i == 1 else "   "),
                                       _c("36;1", b[i]), _c("36", "div" if i == 1 else "   ")))
            for i in range(3)]


def log_block(title, lines, kind="ok"):
    color, icon = sp._KINDS[kind]
    print("%s %s %s" % (_c("2", time.strftime("%H:%M:%S")), _c(color, icon), _c("1", title)), flush=True)
    for i, ln in enumerate(lines):
        if isinstance(ln, tuple):
            print("         %s %s" % (_c("2", "│ "), ln[1]), flush=True)
            continue
        print("         %s %s" % (_c("2", "└─" if i == len(lines) - 1 else "├─"), ln), flush=True)


def log_top(rows, meta, tags, secs, next_in, top=5):
    priced = [r for r in rows if r.get("total_ex") is not None]
    if not priced:
        log_block("Baú · %s  %s" % (tags, _c("2", "%.1fs" % secs)), [_c("33", "nenhum item precificado")], "warn")
        return
    rate = meta.get("rate")
    tot = sum(r["total_ex"] for r in priced)
    lines = []
    first = priced[0]
    lines.append(_c("2", "#1  ") + _c(_RARITY_COLOR.get(first["rarity"], "37") + ";1", first["name"]) +
                 _c("2", "  ·  %s %s,%s" % (first["tab_name"], first["x"], first["y"])))
    lines.extend(_big_price(first["total_ex"], first.get("total_div")))
    for i, r in enumerate(priced[1:top], 2):
        div = (" · %s div" % sp.fmt(r["total_div"])) if r.get("total_div") is not None else ""
        lines.append("%s %s  %s%s  %s" % (
            _c("2", "#%d" % i), _c(_RARITY_COLOR.get(r["rarity"], "37"), r["name"]),
            _c("33;1", sp.fmt(r["total_ex"]) + " ex"), _c("36", div), _c("2", "%s %s,%s" % (r["tab_name"], r["x"], r["y"]))))
    lines.append("total   %s ex%s" % (_c("33;1", sp.fmt(tot)), (" · %s div" % _c("36;1", sp.fmt(tot / rate))) if rate else ""))
    if rate:
        lines.append("câmbio  1 div ≈ %s ex" % sp.fmt(rate))
    lines.append(_c("2", "%d itens · próxima varredura em %ds · F10 força" % (len(priced), next_in)))
    log_block("Top do baú · %s  %s" % (tags, _c("2", "%.1fs" % secs)), lines, "ok")


STATE_PATH = os.path.join(HERE, ".overlay_state.json")  # estado compartilhado com o painel de preço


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


def save_overlay_setting(config_path, key, value):
    """Grava só overlay.<key> no config.json, preservando todo o resto."""
    path = config_path if os.path.exists(config_path) else None
    if not path:
        return
    with open(path, encoding="utf-8") as f:
        c = json.load(f)
    c.setdefault("overlay", {})[key] = value
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def overlay_cfg(cfg):
    out = dict(DEFAULTS)
    out.update(cfg.get("overlay") or {})
    out["scan_seconds"] = max(30, float(out["scan_seconds"]))
    return out


# --------------------------------------------------------------------------
# Varredura em segundo plano
# --------------------------------------------------------------------------

class Scanner(threading.Thread):
    def __init__(self, cfg, ocfg, offline, on_result):
        super().__init__(daemon=True)
        self.cfg, self.ocfg, self.offline = cfg, ocfg, offline
        self.on_result = on_result
        self.on_start = None
        self.client = sp.make_client(cfg, offline)  # um só cliente: o limitador guarda o estado
        self.cache_dir = os.path.join(HERE, ".cache-offline" if offline else ".cache")
        self.wake = threading.Event()
        self.busy = False
        self.last_start = 0.0

    def force(self):
        """Pede uma varredura agora. Devolve o motivo se não der."""
        if self.busy:
            return "já está varrendo"
        left = self.ocfg["rescan_cooldown"] - (time.time() - self.last_start)
        if left > 0:
            return "aguarde %.0fs" % left
        self.wake.set()
        return None

    def run(self):
        while True:
            t0 = time.time()
            self.busy, self.last_start = True, t0
            if self.on_start:
                self.on_start()
            try:
                cache = sp.DiskCache(os.path.join(self.cache_dir, "prices.json"),
                                     self.ocfg["price_ttl_minutes"])
                rows, meta = sp.scan(self.cfg, self.client, cache, self.cache_dir, offline=self.offline)
                self._save(rows, meta)
                tags = ", ".join((self.cfg["stash"].get("trade") or {}).get("tab_tags") or []) or "abas públicas"
                log_top(rows, meta, tags, time.time() - t0, int(self.ocfg["scan_seconds"]))
                self.on_result(rows, meta, None)
            except SystemExit as e:  # config incompleto
                self.on_result(None, None, str(e))
            except Exception as e:  # noqa: BLE001
                sp.log("varredura falhou: %s" % e, "err")
                self.on_result(None, None, str(e))
            self.busy = False
            wait = max(0, self.ocfg["scan_seconds"] - (time.time() - t0))
            self.wake.wait(wait)
            self.wake.clear()

    def _save(self, rows, meta):
        outdir = os.path.join(HERE, "output-offline" if self.offline else "output")
        os.makedirs(outdir, exist_ok=True)
        with open(os.path.join(outdir, "overlay-latest.json"), "w", encoding="utf-8") as f:
            json.dump({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "divine_in_ex": meta.get("rate"),
                       "items": rows, "diagnostics": dict(sp.DIAG)}, f, ensure_ascii=False, indent=1)


# --------------------------------------------------------------------------
# Ícones (baixados uma vez e guardados em .cache/icons)
# --------------------------------------------------------------------------

class IconLoader(threading.Thread):
    def __init__(self, user_agent, on_ready, enabled=True):
        super().__init__(daemon=True)
        self.ua, self.on_ready, self.enabled = user_agent, on_ready, enabled
        self.q = queue.Queue()
        self.seen = set()

    @staticmethod
    def path_for(url):
        return os.path.join(ICON_DIR, hashlib.sha1(url.encode()).hexdigest() + ".png")

    def want(self, url):
        if not url or url in self.seen:
            return
        self.seen.add(url)
        if os.path.exists(self.path_for(url)):
            self.on_ready(url, self.path_for(url))
        elif self.enabled and urllib.parse.urlparse(url).hostname in ICON_HOSTS:
            self.q.put(url)

    def run(self):
        os.makedirs(ICON_DIR, exist_ok=True)
        while True:
            url = self.q.get()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.ua})
                with urllib.request.urlopen(req, timeout=15) as r:
                    data = r.read()
                p = self.path_for(url)
                with open(p, "wb") as f:
                    f.write(data)
                self.on_ready(url, p)
            except Exception as e:  # noqa: BLE001
                sp.log("ícone não baixado: %s" % e, "warn")
            time.sleep(0.3)  # sem pressa: não compete com a API de trade


# --------------------------------------------------------------------------
# Posição da janela do jogo
# --------------------------------------------------------------------------

def game_window_bounds(owners):
    """(x, y, w, h) em coordenadas do CoreGraphics (origem no topo-esquerda da tela principal)."""
    from Quartz import (CGWindowListCopyWindowInfo, kCGNullWindowID,
                        kCGWindowListExcludeDesktopElements, kCGWindowListOptionOnScreenOnly)
    infos = CGWindowListCopyWindowInfo(
        kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, kCGNullWindowID) or []
    best = None
    low = [o.lower() for o in owners]
    for w in infos:
        owner = str(w.get("kCGWindowOwnerName") or "").lower()
        if w.get("kCGWindowLayer", 0) != 0 or not any(o in owner for o in low):
            continue
        b = w.get("kCGWindowBounds") or {}
        area = b.get("Width", 0) * b.get("Height", 0)
        if area > 200 * 200 and (best is None or area > best[4]):
            best = (b["X"], b["Y"], b["Width"], b["Height"], area)
    return best[:4] if best else None


# --------------------------------------------------------------------------
# App Cocoa
# --------------------------------------------------------------------------

def run_app(args):
    import objc
    from AppKit import (
        NSApplication, NSApplicationActivationPolicyAccessory, NSBackingStoreBuffered,
        NSBitmapImageFileTypePNG, NSColor, NSFont, NSImage, NSImageScaleProportionallyUpOrDown,
        NSImageView, NSLineBreakByTruncatingTail, NSTextAlignmentCenter, NSMakeRect, NSMenu, NSPanel, NSScreen,
        NSStatusBar, NSTextField, NSVariableStatusItemLength, NSView,
        NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel,
    )
    from Foundation import NSObject, NSTimer
    from PyObjCTools import AppHelper

    cfg = sp.load_config(args.config)
    if args.offline:
        sp.apply_offline(cfg)
    ocfg = overlay_cfg(cfg)
    if args.interval:
        ocfg["scan_seconds"] = max(30, args.interval)
    H, CW, HW = ocfg["height"], ocfg["cell_width"], ocfg["header_width"]
    MH, MW = 36, 280  # barra minimizada

    GOLD = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.98, 0.80, 0.38, 1)
    BLUE = NSColor.colorWithCalibratedRed_green_blue_alpha_(0.45, 0.78, 1.0, 1)
    DIM = NSColor.colorWithCalibratedWhite_alpha_(0.62, 1)
    TEXT = NSColor.colorWithCalibratedWhite_alpha_(0.92, 1)
    RARITY = {"Unique": (0.93, 0.55, 0.20), "Rare": (0.95, 0.90, 0.45), "Magic": (0.55, 0.60, 1.0),
              "Currency": (0.80, 0.75, 0.62), "Gem": (0.35, 0.80, 0.75)}

    def label(text, size, color, bold=False, frame=None):
        t = NSTextField.alloc().initWithFrame_(frame or NSMakeRect(0, 0, 10, 10))
        t.setStringValue_(text)
        t.setEditable_(False)
        t.setSelectable_(False)
        t.setBordered_(False)
        t.setDrawsBackground_(False)
        t.setTextColor_(color)
        t.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
        t.cell().setLineBreakMode_(NSLineBreakByTruncatingTail)
        return t

    def box(frame, rgba, radius=0, border=None):
        v = NSView.alloc().initWithFrame_(frame)
        v.setWantsLayer_(True)
        v.layer().setBackgroundColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(*rgba).CGColor())
        if radius:
            v.layer().setCornerRadius_(radius)
        if border:
            v.layer().setBorderWidth_(1)
            v.layer().setBorderColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(*border).CGColor())
        return v

    def _rgba(r, g, b, a=1.0):
        return NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, a)

    _MINI = {}

    def minimap_image(S, n, x, y, w, h):
        """Desenha o mini baú (n×n casas) com o item em dourado e a linha/coluna dele realçadas."""
        key = (S, n, x, y, w, h)
        if key in _MINI:
            return _MINI[key]
        from AppKit import NSBezierPath, NSImage
        img = NSImage.alloc().initWithSize_((S, S))
        img.lockFocus()
        _rgba(0.05, 0.05, 0.06, 0.96).setFill()
        NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(0, 0, S, S), 3, 3).fill()
        pad = 2.0
        cs = (S - 2 * pad) / float(n)
        gap = 0.7 if n <= 12 else 0.35
        has = isinstance(x, int) and isinstance(y, int)
        for row in range(n):
            for col in range(n):
                inband = has and (x <= col < x + w or y <= row < y + h)
                (_rgba(0.30, 0.26, 0.17) if inband else _rgba(0.17, 0.17, 0.20)).setFill()
                # y do jogo cresce para baixo; no Cocoa, para cima
                NSBezierPath.fillRect_(NSMakeRect(pad + col * cs + gap / 2, S - pad - (row + 1) * cs + gap / 2,
                                                  cs - gap, cs - gap))
        if has:
            rect = NSMakeRect(pad + x * cs, S - pad - (y + h) * cs, w * cs, h * cs)
            _rgba(0.99, 0.78, 0.30).setFill()
            NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 1.5, 1.5).fill()
            _rgba(1, 0.95, 0.75).setStroke()
            b = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 1.5, 1.5)
            b.setLineWidth_(1.0)
            b.stroke()
        _rgba(0.70, 0.56, 0.30, 0.9).setStroke()
        b = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(0.5, 0.5, S - 1, S - 1), 3, 3)
        b.setLineWidth_(1.0)
        b.stroke()
        img.unlockFocus()
        _MINI[key] = img
        return img

    def minimap(frame, r, n):
        v = NSImageView.alloc().initWithFrame_(frame)
        v.setImage_(minimap_image(frame.size.width, n, r.get("x"), r.get("y"), r.get("w") or 1, r.get("h") or 1))
        return v

    def clip_view(frame):
        v = NSView.alloc().initWithFrame_(frame)
        v.setWantsLayer_(True)
        v.layer().setMasksToBounds_(True)
        if v.respondsToSelector_("setClipsToBounds:"):
            v.setClipsToBounds_(True)
        return v

    class Controller(NSObject):
        def init(self):
            self = objc.super(Controller, self).init()
            self.rows, self.rate, self.status = [], None, "lendo o baú…"
            self.updated = None
            self.offset = 0.0
            self.strip_w = 0.0
            self.icons = {}       # url -> NSImage
            self.views = {}       # url -> [NSImageView]
            self.last_place = 0
            self.snap_done = False
            self.pinned = (cfg.get("overlay") or {}).get("panel_pos")  # posição escolhida pelo usuário
            self.drag = None
            self.sdrag = None     # arrasto da faixa (rolagem manual)
            self.manual = False
            st = read_state()
            self.mini = bool(st["minimized"]) if "minimized" in st else bool((cfg.get("overlay") or {}).get("minimized"))
            write_state(bar_pid=os.getpid(), minimized=self.mini)
            self._state_mtime = 0
            self.closed = False
            self._build()
            self._setup_mouse()
            self.loader = IconLoader(cfg["user_agent"], self._icon_ready, enabled=not args.offline)
            self.loader.start()
            self._restore()
            self.scanner = Scanner(cfg, ocfg, args.offline, self._scan_result)
            self.scanner.on_start = lambda: AppHelper.callAfter(self._scanning)
            self.scanner.start()
            self._setup_keys()
            NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
                1 / 30.0, self, "tick:", None, True)
            return self

        @objc.python_method
        def _build(self):
            p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(0, 0, 900, H), NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
                NSBackingStoreBuffered, False)
            p.setLevel_(ocfg["panel_level"])
            p.setCollectionBehavior_(1 | 16 | 256)  # todas as áreas, estacionário, auxiliar de tela cheia
            p.setIgnoresMouseEvents_(True)
            p.setHidesOnDeactivate_(False)
            p.setFloatingPanel_(True)
            p.setOpaque_(False)
            p.setHasShadow_(True)
            p.setBackgroundColor_(NSColor.clearColor())
            root = p.contentView()
            root.setWantsLayer_(True)
            root.layer().setBackgroundColor_(NSColor.colorWithCalibratedWhite_alpha_(0.06, 0.90).CGColor())
            root.layer().setCornerRadius_(8)
            root.layer().setBorderWidth_(1)
            root.layer().setBorderColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.55, 0.45, 0.25, 0.8).CGColor())
            self.panel, self.root = p, root
            self.h_title = label("Baú", 15, GOLD, True, NSMakeRect(12, H - 30, HW - 16, 20))
            self.h_total = label("", 15, TEXT, True, NSMakeRect(12, H - 56, HW - 16, 20))
            self.h_info = label("", 11, DIM, False, NSMakeRect(12, 10, HW - 16, 16))
            for v in (self.h_title, self.h_total, self.h_info):
                root.addSubview_(v)
            sep = self.sep = NSView.alloc().initWithFrame_(NSMakeRect(HW, 8, 1, H - 16))
            sep.setWantsLayer_(True)
            sep.layer().setBackgroundColor_(NSColor.colorWithCalibratedWhite_alpha_(1, 0.15).CGColor())
            root.addSubview_(sep)
            self.close_lbl = label("✕", 13, DIM, False, NSMakeRect(0, H - 22, 18, 18))
            root.addSubview_(self.close_lbl)
            self.min_lbl = label("–", 16, DIM, True, NSMakeRect(0, H - 24, 20, 20))  # minimizar / abrir
            self.min_lbl.setAlignment_(NSTextAlignmentCenter)
            root.addSubview_(self.min_lbl)
            self.clip = clip_view(NSMakeRect(HW + 6, 0, 600, H))
            root.addSubview_(self.clip)
            self.strip = NSView.alloc().initWithFrame_(NSMakeRect(0, 0, 10, H))
            self.clip.addSubview_(self.strip)
            self._place(force=True)
            p.orderFrontRegardless()

        # ---------------- dados
        @objc.python_method
        @objc.python_method
        def _restore(self):
            """Mostra na hora os itens da última varredura salva, enquanto a nova roda."""
            path = os.path.join(HERE, "output-offline" if args.offline else "output", "overlay-latest.json")
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
            except (OSError, ValueError):
                return
            rows = [r for r in d.get("items") or [] if r.get("total_ex") is not None]
            if not rows:
                return
            self.rows = rows[: ocfg["max_items"]]
            self.rate = d.get("divine_in_ex")
            at = str(d.get("at") or "")
            self.updated = (at[11:16] + " (última sessão)") if len(at) >= 16 else "última sessão"
            self._rebuild()
            self._header()
            sp.log("mostrando %d item(ns) salvos da última varredura (%s)" % (len(self.rows), at), "info")

        def _scan_result(self, rows, meta, err):
            AppHelper.callAfter(self._apply, rows, meta, err)

        @objc.python_method
        def _apply(self, rows, meta, err):
            if err:
                self.status = "erro: " + err[:60]
            else:
                self.rows = [r for r in rows if r.get("total_ex") is not None][: ocfg["max_items"]]
                self.unpriced = len(rows) - len(self.rows)
                self.rate = meta.get("rate")
                self.updated = time.strftime("%H:%M")
                self.status = None
                self._rebuild()
            self._header()
            if args.snapshot and not self.snap_done and not err:
                self.snap_done = True
                AppHelper.callLater(1.0, self._snapshot)

        @objc.python_method
        def _scanning(self):
            self.status = "atualizando…"
            self._header()

        @objc.python_method
        def _setup_keys(self):
            from AppKit import NSEvent
            key = ocfg.get("rescan_key") or {}
            if not key.get("code") and key.get("code") != 0:
                return
            try:
                from ApplicationServices import AXIsProcessTrustedWithOptions
                if not AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True}):
                    sp.log("para a tecla de varredura funcionar, dê permissão de Acessibilidade ao app "
                           "do terminal (Ajustes → Privacidade e Segurança → Acessibilidade) e reabra", "warn")
            except ImportError:
                pass
            want = sorted(key.get("mods") or [])
            flags = {"shift": 1 << 17, "ctrl": 1 << 18, "alt": 1 << 19, "cmd": 1 << 20}

            tk = ocfg.get("toggle_key") or {}

            def handler(event):
                try:
                    if event.isARepeat():
                        return
                    mods = sorted(k for k, f in flags.items() if event.modifierFlags() & f)
                    codes = tk.get("code") if isinstance(tk.get("code"), list) else [tk.get("code")]
                    if tk and event.keyCode() in codes and mods == sorted(tk.get("mods") or []):
                        AppHelper.callAfter(self._toggle_mini)
                        return
                    if event.keyCode() != key["code"] or mods != want:
                        return
                    AppHelper.callAfter(self._force)
                except Exception:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()

            self._key_monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(1 << 10, handler)
            sp.log("tecla de varredura: keyCode %d %s" % (key["code"], "+".join(want) or ""), "info")

        @objc.python_method
        def _force(self):
            why = self.scanner.force()
            if why:
                sp.log("varredura forçada ignorada: %s" % why, "info")
            else:
                sp.log("varredura forçada pela tecla", "ok")

        @objc.python_method
        def _header(self):
            tags = ", ".join((cfg["stash"].get("trade") or {}).get("tab_tags") or []) or "abas públicas"
            if getattr(self, "mini", False):
                tot = sum(r["total_ex"] for r in self.rows)
                div = (" · %s div" % sp.fmt(tot / self.rate)) if (self.rows and self.rate) else ""
                self.h_title.setStringValue_("Baú · %s ex%s" % (sp.fmt(tot), div) if self.rows else "Baú · %s" % tags)
                return
            self.h_title.setStringValue_("Baú · %s" % tags)
            tot = sum(r["total_ex"] for r in self.rows)
            if self.rows:
                div = (" · %s div" % sp.fmt(tot / self.rate)) if self.rate else ""
                self.h_total.setStringValue_("%s ex%s" % (sp.fmt(tot), div))
            else:
                self.h_total.setStringValue_("—")
            if self.status:
                info = self.status
            else:
                info = "%d itens · %s · a cada %ds" % (len(self.rows), self.updated, ocfg["scan_seconds"])
            self.h_info.setStringValue_(info)

        @objc.python_method
        def _cell(self, r, x, rank):
            v = NSView.alloc().initWithFrame_(NSMakeRect(x, 0, CW, H))
            if rank <= 3:
                bg = NSView.alloc().initWithFrame_(NSMakeRect(1, 4, CW - 4, H - 8))
                bg.setWantsLayer_(True)
                bg.layer().setCornerRadius_(6)
                bg.layer().setBackgroundColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.98, 0.80, 0.38, 0.10).CGColor())
                v.addSubview_(bg)
            # layout centralizado: ícone em cima, ex / div / nome embaixo
            IS = max(36, H - 72)  # tamanho do ícone
            iy = H - 6 - IS
            ix = (CW - IS) / 2
            if ocfg["minimap"]:
                n = int(ocfg["tab_size"])
                if (r.get("x") or 0) + (r.get("w") or 1) > n or (r.get("y") or 0) + (r.get("h") or 1) > n:
                    n = 24  # aba quad
                ms = IS
                ix = CW / 2 - IS - 5
                v.addSubview_(minimap(NSMakeRect(CW / 2 + 5, iy, ms, ms), r, n))
            img = NSImageView.alloc().initWithFrame_(NSMakeRect(ix, iy, IS, IS))
            img.setImageScaling_(NSImageScaleProportionallyUpOrDown)
            url = r.get("icon") or ""
            if url in self.icons:
                img.setImage_(self.icons[url])
            else:
                rc = RARITY.get(r.get("rarity"), (0.7, 0.7, 0.7))
                ph = label((r["name"] or "?")[:1], 30, NSColor.colorWithCalibratedRed_green_blue_alpha_(rc[0], rc[1], rc[2], 0.9),
                           True, NSMakeRect(ix, iy + (IS - 40) / 2, IS, 40))
                ph.setAlignment_(NSTextAlignmentCenter)
                v.addSubview_(ph)
                self.views.setdefault(url, []).append((img, ph))
                self.loader.want(url)
            v.addSubview_(img)
            ex = label("%s ex" % sp.fmt(r["total_ex"]), 18, GOLD, True, NSMakeRect(4, 40, CW - 8, 24))
            td = r.get("total_div")
            dv = label("%s div" % ("?" if td is None else "<0.01" if 0 < td < 0.01 else sp.fmt(td)),
                       13, BLUE, True, NSMakeRect(4, 23, CW - 8, 18))
            stack = (" ×%d" % r["stack"]) if r.get("stack", 1) > 1 else ""
            if r.get("mode", "").startswith(("bulk", "único")) is False and (r.get("offers") or 0) < 3:
                stack += "  ⚠ %d oferta%s" % (r.get("offers") or 0, "" if r.get("offers") == 1 else "s")
            nm = label(r["name"].split(" · ")[0] + stack, 11, DIM, False, NSMakeRect(4, 6, CW - 8, 15))
            for t in (ex, dv, nm):
                t.setAlignment_(NSTextAlignmentCenter)
            rk = label("#%d" % rank, 12, GOLD if rank <= 3 else DIM, rank <= 3, NSMakeRect(8, H - 22, 34, 16))
            for t in (ex, dv, nm, rk):
                v.addSubview_(t)
            return v

        @objc.python_method
        def _rebuild(self):
            for s in list(self.strip.subviews()):
                s.removeFromSuperview()
            self.views = {}
            n = len(self.rows)
            self.strip_w = n * CW
            # se não couber, duplica a lista para a rolagem dar a volta sem emenda
            copies = 2 if self.strip_w > self.clip.frame().size.width else 1
            for c in range(copies):
                for i, r in enumerate(self.rows):
                    self.strip.addSubview_(self._cell(r, c * self.strip_w + i * CW, i + 1))
            self.strip.setFrame_(NSMakeRect(-self.offset if copies == 2 else 0, 0, max(10, copies * self.strip_w), H))
            if copies == 1:
                self.offset = 0.0

        @objc.python_method
        def _icon_ready(self, url, path):
            AppHelper.callAfter(self._set_icon, url, path)

        @objc.python_method
        def _set_icon(self, url, path):
            im = NSImage.alloc().initWithContentsOfFile_(path)
            if im is None:
                return
            self.icons[url] = im
            for img, ph in self.views.pop(url, []):
                img.setImage_(im)
                ph.removeFromSuperview()

        # ---------------- posição e rolagem
        @objc.python_method
        def _place(self, force=False):
            screens = NSScreen.screens()
            primary_h = screens[0].frame().size.height
            b = None if self.pinned else game_window_bounds(ocfg["game_window_owners"])
            if self.pinned:
                pp = self.pinned
                rect = NSMakeRect(pp["x"], pp["y"], pp.get("w") or self.panel.frame().size.width, H)
            elif b:
                gx, gy, gw, gh = b
                bottom = primary_h - (gy + gh)  # base da janela do jogo, em coordenadas Cocoa
                scr = next((s for s in screens if s.frame().origin.x <= gx + gw / 2 <= s.frame().origin.x + s.frame().size.width
                            and s.frame().origin.y <= bottom + 1 <= s.frame().origin.y + s.frame().size.height), screens[0])
                vis = scr.visibleFrame()
                y = bottom - H - 4
                if y < vis.origin.y:
                    if bottom - H >= vis.origin.y - 24:
                        # quase cabe (jogo em janela grande): encosta na base da tela,
                        # cobrindo no máximo alguns pixels da borda do jogo
                        y = vis.origin.y
                    else:  # sem espaço embaixo (tela cheia): por dentro, na borda de baixo do jogo
                        y = bottom + 4
                rect = NSMakeRect(gx, y, gw, H)
            else:
                vis = NSScreen.mainScreen().visibleFrame()
                rect = NSMakeRect(vis.origin.x + 20, vis.origin.y + 10, vis.size.width - 40, H)
            if self.mini:  # minimizada: uma pílula fina com o total
                rect = NSMakeRect(rect.origin.x, rect.origin.y, MW, MH)
            cur = self.panel.frame()
            if force or abs(cur.origin.x - rect.origin.x) > 1 or abs(cur.origin.y - rect.origin.y) > 1 \
                    or abs(cur.size.width - rect.size.width) > 1:
                self.panel.setFrame_display_(rect, True)
                W, mini = rect.size.width, bool(self.mini)
                self.clip.setFrame_(NSMakeRect(HW + 6, 0, max(0, W - HW - 52), H))
                for v in (self.clip, self.sep, self.h_total, self.h_info):
                    v.setHidden_(mini)
                top = (MH - 20) / 2 if mini else H - 22
                self.h_title.setFrame_(NSMakeRect(12, (MH - 20) / 2, W - 70, 20) if mini
                                       else NSMakeRect(12, H - 30, HW - 16, 20))
                self.close_lbl.setFrameOrigin_((W - 22, top))
                self.min_lbl.setFrameOrigin_((W - 46, top - 2))
                self.min_lbl.setStringValue_("+" if mini else "–")
                self._header()
                if self.rows:
                    self._rebuild()

        def tick_(self, _):
            try:
                self._sync_state()
                now = time.time()
                if now - self.last_place > 1.0 and not self.drag and not self.closed:
                    self.last_place = now
                    self._place()
                hover = self._should_scroll()
                if self.strip_w > self.clip.frame().size.width and hover and not self.mini:
                    if not self.manual:  # depois de arrastar, fica parada até o mouse sair
                        self._set_offset(self.offset + ocfg["scroll_speed"] / 30.0)
                elif ocfg["scroll_on_hover"] and not hover and not self.sdrag:
                    # mouse saiu da barra: volta para o começo (#1 à esquerda)
                    self.manual = False
                    if self.offset:
                        self._set_offset(0.0)
            except Exception:  # noqa: BLE001
                import traceback
                traceback.print_exc()

        @objc.python_method
        def _set_offset(self, off):
            self.offset = (off % self.strip_w) if self.strip_w else 0.0
            f = self.strip.frame()
            self.strip.setFrameOrigin_((-self.offset, f.origin.y))

        @objc.python_method
        def _should_scroll(self):
            if not ocfg["scroll_on_hover"]:
                return True
            from AppKit import NSEvent, NSPointInRect
            return bool(self.panel.isVisible() and NSPointInRect(NSEvent.mouseLocation(), self.panel.frame()))

        @objc.python_method
        def _setup_mouse(self):
            from AppKit import NSEvent
            mask = (1 << 1) | (1 << 2) | (1 << 6)  # LeftMouseDown, LeftMouseUp, LeftMouseDragged

            def handler(event):
                try:
                    self._mouse(event.type())
                except Exception:  # noqa: BLE001
                    import traceback
                    traceback.print_exc()

            self._monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(mask, handler)

        @objc.python_method
        def _mouse(self, etype):
            from AppKit import NSEvent
            if self.closed or not self.panel.isVisible():
                return
            m, f = NSEvent.mouseLocation(), self.panel.frame()
            lx, ly = m.x - f.origin.x, m.y - f.origin.y
            if etype == 1:  # down
                fh = f.size.height
                if f.size.width - 26 <= lx <= f.size.width and fh - 28 <= ly <= fh:
                    self._close()
                elif f.size.width - 52 <= lx < f.size.width - 26 and fh - 28 <= ly <= fh:
                    self._toggle_mini()
                elif 0 <= lx <= HW and 0 <= ly <= H:
                    self.drag = (m.x - f.origin.x, m.y - f.origin.y)
                elif not self.mini and HW < lx <= f.size.width - 50 and 0 <= ly <= H \
                        and self.strip_w > self.clip.frame().size.width:
                    self.sdrag = (m.x, self.offset)  # arrastar a faixa
                    self.manual = True
            elif etype == 6 and self.sdrag:  # rolando a faixa com o mouse
                self._set_offset(self.sdrag[1] - (m.x - self.sdrag[0]))
            elif etype == 2 and self.sdrag:
                self.sdrag = None
            elif etype == 6 and self.drag:  # arrastando
                self.panel.setFrameOrigin_((m.x - self.drag[0], m.y - self.drag[1]))
            elif etype == 2 and self.drag:  # soltou
                self.drag = None
                f = self.panel.frame()
                w = (self.pinned or {}).get("w") if self.mini else round(f.size.width)
                self.pinned = {"x": round(f.origin.x), "y": round(f.origin.y), "w": w}
                save_overlay_setting(args.config, "panel_pos", self.pinned)

        @objc.python_method
        def _toggle_mini(self):
            write_state(minimized=not self.mini)  # o painel de preço segue o mesmo arquivo
            self._apply_mini(not self.mini)

        @objc.python_method
        def _apply_mini(self, mini):
            if mini == self.mini:
                return
            self.mini = mini
            self.manual = False
            self._set_offset(0.0)
            save_overlay_setting(args.config, "minimized", self.mini)
            self._place(force=True)

        @objc.python_method
        def _sync_state(self):
            try:
                m = os.path.getmtime(STATE_PATH)
            except OSError:
                return
            if m != self._state_mtime:
                self._state_mtime = m
                self._apply_mini(bool(read_state().get("minimized")))

        @objc.python_method
        def _close(self):
            self.closed = True
            self.panel.orderOut_(None)
            sp.log("barra fechada · reabra pelo menu \"Baú $\" → Mostrar barra", "info")

        def showBar_(self, _):
            self.closed = False
            self._place(force=True)
            self.panel.orderFrontRegardless()

        def resetPos_(self, _):
            self.pinned = None
            save_overlay_setting(args.config, "panel_pos", None)
            self.showBar_(None)

        # ---------------- print para teste
        @objc.python_method
        def _snapshot(self):
            v = self.root
            rep = v.bitmapImageRepForCachingDisplayInRect_(v.bounds())
            v.cacheDisplayInRect_toBitmapImageRep_(v.bounds(), rep)
            data = rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, None)
            data.writeToFile_atomically_(args.snapshot, True)
            sp.log("print salvo em %s" % args.snapshot, "ok")
            os._exit(0)

        def rescan_(self, _):
            self._force()

    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    ctrl = Controller.alloc().init()
    status = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
    status.button().setTitle_("Baú $")
    menu = NSMenu.alloc().init()
    for title, sel in (("Mostrar barra", "showBar:"), ("Varrer agora", "rescan:"),
                       ("Voltar a barra para baixo do jogo", "resetPos:")):
        menu.addItemWithTitle_action_keyEquivalent_(title, sel, "").setTarget_(ctrl)
    menu.addItemWithTitle_action_keyEquivalent_("Sair", "terminate:", "q")
    status.setMenu_(menu)
    import signal
    signal.signal(signal.SIGINT, lambda *_: (print("\nencerrando…", flush=True), os._exit(0)))
    sp.log("barra do baú aberta · varredura a cada %ds%s" % (
        ocfg["scan_seconds"], " · OFFLINE (fixtures)" if args.offline else ""), "ok")
    AppHelper.runEventLoop()
    return ctrl, status


def main():
    ap = argparse.ArgumentParser(description="Barra com os itens do baú embaixo da janela do PoE2.")
    ap.add_argument("--offline", action="store_true", help="fixtures e API simulada, sem rede")
    ap.add_argument("--config", default=sp.CONFIG_PATH)
    ap.add_argument("--interval", type=float, help="segundos entre varreduras (mínimo 30)")
    ap.add_argument("--snapshot", help="salva um PNG da barra depois da 1ª varredura e sai (para teste)")
    run_app(ap.parse_args())


if __name__ == "__main__":
    main()
