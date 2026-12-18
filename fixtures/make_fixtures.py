#!/usr/bin/env python3
"""Gera as fixtures de exemplo (itens fictícios, no formato JSON da GGG).

Os mesmos itens saem em três formatos:
  legacy/  resposta de character-window/get-stash-items (uma por aba)
  oauth/   respostas de /stash/<realm>/<liga> e /stash/.../<id>
  file/    arquivos soltos, como se o usuário tivesse salvo do navegador
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def it(x, y, frame, type_line, name="", w=1, h=1, **kw):
    d = {"id": "fx%02d%02d%s" % (x, y, type_line[:4].replace(" ", "")), "x": x, "y": y, "w": w, "h": h,
         "frameType": frame, "name": name, "typeLine": type_line, "baseType": kw.pop("base", type_line),
         "identified": kw.pop("identified", True), "ilvl": kw.pop("ilvl", 80), "icon": ""}
    d.update(kw)
    return d


TAB0 = [  # aba quad "Venda"
    it(0, 0, 3, "Stellar Amulet", "Astramentis", explicitMods=["+90 to [Attributes|all Attributes]"]),
    it(2, 0, 3, "Utility Belt", "Ingenuity", w=2, h=1),
    it(5, 0, 3, "Lamellar Mail", "Morior Invictus", w=2, h=3),
    it(0, 3, 2, "Sapphire Ring", "Doom Loop",
       implicitMods=["+24% to [Resistances|Cold Resistance]"],
       explicitMods=["+38% to [Resistances|Cold Resistance]", "+72 to maximum Life",
                     "+15% to [Resistances|Lightning Resistance]", "+12 to [Dexterity|Dexterity]"]),
    it(1, 3, 2, "Lizardscale Boots", "Storm Stride", w=2, h=2,
       # 1º mod no formato de dicionário visto no PoE2 (chaves description/domain/hash/mods; formato exato não confirmado)
       explicitMods=[{"description": "30% increased Movement Speed", "domain": "item",
                      "hash": "stat_2250533757", "mods": []},
                     "+85 to maximum Life", "+41% to [Resistances|Fire Resistance]"],
       extended={"hashes": {"explicit": [["explicit.stat_2250533757", [0]], ["explicit.stat_3299347043", [1]],
                                         ["explicit.stat_3372524247", [2]]]}}),
    it(3, 3, 2, "Emerald Ring", "", identified=False),
    it(4, 3, 1, "Ruby Ring", "Ruby Ring of the Whelpling", base="Ruby Ring",
       explicitMods=["+22% to [Resistances|Fire Resistance]"]),
    it(5, 3, 0, "Plate Vest", w=2, h=3),
    it(7, 0, 4, "Spark", properties=[{"name": "Level", "values": [["18", 0]]}]),
]

TAB1 = [  # aba de currency (x/y são slots da aba especial, não grade)
    it(0, 0, 5, "Exalted Orb", stackSize=47),
    it(1, 0, 5, "Divine Orb", stackSize=3),
    it(2, 0, 5, "Chaos Orb", stackSize=120),
    it(3, 0, 5, "Orb of Alchemy", stackSize=30),
    it(4, 0, 5, "Regal Orb", stackSize=12),
    it(5, 0, 5, "Greater Essence of Battle", stackSize=4),
    it(6, 0, 5, "Strange Shard", stackSize=9),
]

TAB2 = [  # dentro de uma pasta (OAuth) / aba comum (legado)
    it(0, 0, 2, "Waystone (Tier 15)", "Haunted Expanse", base="Waystone (Tier 15)",
       explicitMods=["Area has patches of Burning Ground", "+25% Monster Elemental Resistances"]),
    it(1, 0, 3, "Spiked Spear", "Daevata's Wind", w=1, h=4),
]

TABS_META = [
    {"n": "Venda", "i": 0, "type": "QuadStash"},
    {"n": "Currency", "i": 1, "type": "CurrencyStash"},
    {"n": "Mapas", "i": 2, "type": "PremiumStash"},
    {"n": "Lixo", "i": 3, "type": "NormalStash", "hidden": True},
]


def dump(path, obj):
    full = os.path.join(HERE, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def main():
    tabs = [TAB0, TAB1, TAB2]
    dump("legacy/tabs.json", {"tabs": TABS_META})
    for i, items in enumerate(tabs):
        dump("legacy/tab_%d.json" % i, {"items": items})

    dump("oauth/list.json", {"stashes": [
        {"id": "a0", "name": "Venda", "type": "QuadStash", "index": 0},
        {"id": "a1", "name": "Currency", "type": "CurrencyStash", "index": 1},
        {"id": "a2", "name": "Pasta", "type": "Folder", "index": 2,
         "children": [{"id": "c1", "name": "Mapas", "type": "PremiumStash"}]},
    ]})
    dump("oauth/stash_a0.json", {"stash": {"id": "a0", "name": "Venda", "type": "QuadStash", "index": 0, "items": TAB0}})
    dump("oauth/stash_a1.json", {"stash": {"id": "a1", "name": "Currency", "type": "CurrencyStash", "index": 1, "items": TAB1}})
    dump("oauth/stash_a2_c1.json", {"stash": {"id": "c1", "name": "Mapas", "type": "PremiumStash", "index": 2, "items": TAB2}})

    # busca do trade pela conta: anúncios de abas públicas (com e sem a marca no nome)
    listings = []

    def add(tab_name, items, price=None):
        for i, item in enumerate(items):
            pr = price(i) if price else None
            listings.append({"id": "acct%03d" % len(listings), "item": item, "listing": {
                "stash": {"name": tab_name, "x": item["x"], "y": item["y"]},
                "account": {"name": "Offline#0000"},
                "price": {"type": "~price", "amount": pr[0], "currency": pr[1]} if pr else None}})

    add("SP-7f3a", TAB0, lambda i: (2, "divine") if i == 0 else None)
    add("SP-7f3a cur", TAB1[1:4])
    add("~price 1 div", TAB2[1:], lambda i: (1, "divine"))
    dump("trade/account_listings.json", {"result": listings})

    dump("file/tab_0.json", {"tabs": TABS_META, "items": TAB0})          # formato legado salvo
    dump("file/tab_1.json", {"stash": {"name": "Currency", "type": "CurrencyStash", "index": 1, "items": TAB1}})
    dump("file/tab_2.json", {"index": 2, "name": "Mapas", "type": "PremiumStash", "items": TAB2})


if __name__ == "__main__":
    main()
    print("fixtures geradas em", HERE)
