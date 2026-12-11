"""What can we cook tonight? Recipes matched against the kitchen and the table.

For every recipe, each ingredient gets one status:

  have      it's in the kitchen (or it's a staple like salt)
  swap      someone can't have it, or you're out of it, but a SAFE swap is in the kitchen
  buy       you'd need to buy it (or buy its safe swap)
  skip      optional, and either missing or unsafe, so just leave it out
  blocked   someone can't have it and there's no safe swap -> the dish is off

Swaps are relationships in the graph, (:Ingredient)-[:SWAP_FOR]->(:Ingredient),
and are only offered when the replacement is safe for EVERYONE at the table and
fits the dish (a flax egg works in baking, not in an omelette).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from . import db, safety

RECIPE_ITEMS = """
MATCH (r:Recipe)-[u:USES]->(i:Ingredient)
WHERE r.minutes <= $max_minutes
RETURN r.id AS recipe, i.id AS ingredient, i.name AS name, i.emoji AS emoji, u.qty AS qty,
       u.optional AS optional, coalesce(i.staple, false) AS staple,
       COLLECT {
         MATCH (i)-[s:SWAP_FOR]->(alt:Ingredient)
         WHERE NOT alt.id IN $blocked
           AND (size(coalesce(s.only_in, [])) = 0 OR any(t IN s.only_in WHERE t IN r.tags))
         RETURN {id: alt.id, name: alt.name, emoji: alt.emoji, note: s.note,
                 have: alt.id IN $pantry OR coalesce(alt.staple, false)}
       } AS swaps
"""

RECIPES = """
MATCH (r:Recipe) WHERE r.minutes <= $max_minutes
RETURN r.id AS id, r.name AS name, r.emoji AS emoji, r.cuisine AS cuisine, r.minutes AS minutes,
       r.serves AS serves, r.tags AS tags
"""

KITCHEN = """
MATCH (:Kitchen {id: 'home'})-[s:STOCKS]->(i:Ingredient)
RETURN i.id AS id, coalesce(s.use_soon, false) AS use_soon
"""


@dataclass
class Item:
    id: str
    name: str
    emoji: str
    qty: str
    optional: bool
    status: str                      # have | swap | buy | skip | blocked
    swap: dict | None = None         # the replacement, when status is swap/buy-with-swap
    reasons: list[dict] = field(default_factory=list)  # why it can't be used as written
    use_soon: bool = False

    @property
    def buy_id(self) -> str | None:
        if self.status != "buy":
            return None
        return self.swap["id"] if self.swap else self.id

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "emoji": self.emoji, "qty": self.qty,
                "optional": self.optional, "status": self.status, "swap": self.swap,
                "reasons": self.reasons, "use_soon": self.use_soon, "buy_id": self.buy_id}


@dataclass
class Match:
    recipe: dict
    items: list[Item]

    @property
    def status(self) -> str:
        if any(i.status == "blocked" for i in self.items):
            return "blocked"
        n = len(self.to_buy)
        return "ready" if n == 0 else "almost" if n <= 2 else "shop"

    @property
    def to_buy(self) -> list[Item]:
        return [i for i in self.items if i.status == "buy"]

    @property
    def swaps(self) -> list[Item]:
        return [i for i in self.items if i.swap and i.status in ("swap", "buy")]

    @property
    def uses_up(self) -> list[Item]:
        return [i for i in self.items if i.use_soon and i.status in ("have", "swap")]

    @property
    def score(self) -> float:
        have = sum(i.status in ("have", "swap") and not i.optional for i in self.items)
        return 3 * len(self.uses_up) + have - 0.5 * len(self.swaps) - 2 * len(self.to_buy)

    @property
    def affects(self) -> dict[str, str]:
        """Who this dish had to change for: person id -> 'adapted' | 'unsafe' (everyone else is safe as written)."""
        out: dict[str, str] = {}
        for i in self.items:
            for r in i.reasons:
                if i.status == "blocked":
                    out[r["person"]] = "unsafe"
                else:
                    out.setdefault(r["person"], "adapted")
        return out

    def to_dict(self, full: bool = False) -> dict:
        d = {**self.recipe, "status": self.status, "score": round(self.score, 2),
             "to_buy": [{"id": i.buy_id, "name": (i.swap or {}).get("name", i.name),
                         "emoji": (i.swap or {}).get("emoji", i.emoji)} for i in self.to_buy],
             "swaps": [{"from": i.name, "to": i.swap["name"], "emoji": i.swap["emoji"],
                        "why": "safety" if i.reasons else "missing"} for i in self.swaps],
             "uses_up": [i.name for i in self.uses_up],
             "blocked_by": [{"ingredient": i.name, "reasons": i.reasons}
                            for i in self.items if i.status == "blocked"],
             "hidden_catches": sum(any(r["hidden"] for r in i.reasons) for i in self.items),
             "affects": self.affects}
        if full:
            d["items"] = [i.to_dict() for i in self.items]
        return d


def kitchen(conn) -> dict[str, bool]:
    """Ingredient id -> use_soon flag."""
    return {r["id"]: r["use_soon"] for r in db.rows(conn, KITCHEN)}


def match_all(conn, eaters: list[str], max_minutes: int = 999,
              pantry: dict[str, bool] | None = None, safe: safety.Safety | None = None) -> list[Match]:
    pantry = kitchen(conn) if pantry is None else pantry
    safe = safe or safety.blocked_ingredients(conn, eaters)
    recipes = {r["id"]: r for r in db.rows(conn, RECIPES, {"max_minutes": max_minutes})}
    items: dict[str, list[Item]] = {rid: [] for rid in recipes}
    rows = db.rows(conn, RECIPE_ITEMS, {"max_minutes": max_minutes, "blocked": list(safe.blocked),
                                        "pantry": list(pantry)})
    for r in rows:
        items[r["recipe"]].append(_judge(r, pantry, safe))
    out = [Match(recipes[rid], sorted(its, key=lambda i: (i.optional, i.name))) for rid, its in items.items()]
    order = {"ready": 0, "almost": 1, "shop": 2, "blocked": 3}
    out.sort(key=lambda m: (order[m.status], len(m.to_buy), -m.score, m.recipe["minutes"]))
    return out


def _judge(r: dict, pantry: dict[str, bool], safe: safety.Safety) -> Item:
    have = r["staple"] or r["ingredient"] in pantry
    swaps = sorted(r["swaps"], key=lambda s: (not s["have"], s["name"]))
    item = Item(r["ingredient"], r["name"], r["emoji"], r["qty"], r["optional"], "have",
                use_soon=pantry.get(r["ingredient"], False))
    if safe.is_blocked(r["ingredient"]):
        item.reasons = [x.to_dict() for x in safe.reasons(r["ingredient"])]
        if r["optional"]:
            item.status = "skip"
        elif swaps:
            item.swap = swaps[0]
            item.status = "swap" if swaps[0]["have"] else "buy"
            item.use_soon = pantry.get(swaps[0]["id"], False)
        else:
            item.status = "blocked"
    elif not have:
        in_kitchen = [s for s in swaps if s["have"]]
        if in_kitchen:
            item.swap, item.status = in_kitchen[0], "swap"
            item.use_soon = pantry.get(in_kitchen[0]["id"], False)
        else:
            item.status = "skip" if r["optional"] else "buy"
    return item


def best_buys(matches: list[Match], limit: int = 4) -> list[dict]:
    """Single ingredients that would unlock the most dishes right now."""
    unlocks: dict[str, list[str]] = {}
    names: dict[str, tuple[str, str]] = {}
    for m in matches:
        if m.status == "blocked" or len(m.to_buy) != 1:
            continue
        i = m.to_buy[0]
        unlocks.setdefault(i.buy_id, []).append(m.recipe["name"])
        names[i.buy_id] = ((i.swap or {}).get("name", i.name), (i.swap or {}).get("emoji", i.emoji))
    ranked = sorted(unlocks.items(), key=lambda kv: (-len(kv[1]), names[kv[0]][0]))
    return [{"id": k, "name": names[k][0], "emoji": names[k][1], "unlocks": v} for k, v in ranked[:limit]]


def plan(conn, eaters: list[str], max_minutes: int = 999) -> dict:
    """Everything the main screen needs, from one consistent view of the graph."""
    safe = safety.blocked_ingredients(conn, eaters)
    matches = match_all(conn, eaters, max_minutes, safe=safe)
    counts = Counter(m.status for m in matches)
    return {
        "eaters": eaters,
        "max_minutes": max_minutes,
        "counts": {k: counts.get(k, 0) for k in ("ready", "almost", "shop", "blocked")},
        "recipes": [m.to_dict() for m in matches],
        "best_buys": best_buys(matches),
        "rules": rules_for(conn, eaters),
        "hidden_catches": sum(1 for reasons in safe.blocked.values() for r in reasons if r.hidden),
    }


def recipe_detail(conn, recipe_id: str, eaters: list[str]) -> dict | None:
    safe = safety.blocked_ingredients(conn, eaters)
    match = next((m for m in match_all(conn, eaters, safe=safe) if m.recipe["id"] == recipe_id), None)
    if match is None:
        return None
    extra = db.one(conn, """
        MATCH (r:Recipe {id: $id})
        RETURN r.steps AS steps,
               COUNT { MATCH (r)-[:USES]->()-[:MADE_WITH]->{1,4}(x) RETURN DISTINCT x } AS hidden_components,
               COUNT { MATCH (r)-[:USES]->(i) RETURN i } AS ingredients
    """, {"id": recipe_id})
    d = match.to_dict(full=True)
    d.update(extra)
    d["checks"] = _per_person(conn, eaters, match)
    return d


def _per_person(conn, eaters: list[str], match: Match) -> list[dict]:
    """A one-line safety verdict per person at the table."""
    people = {p["id"]: p for p in db.rows(conn, "MATCH (p:Person) WHERE p.id IN $ids "
                                                "RETURN p.id AS id, p.name AS name, p.emoji AS emoji",
                                          {"ids": eaters})}
    out = []
    for pid in eaters:
        if pid not in people:
            continue
        mine = [(i, r) for i in match.items for r in i.reasons if r["person"] == pid]
        fixed = [(i, r) for i, r in mine if i.status in ("swap", "buy", "skip")]
        stuck = [(i, r) for i, r in mine if i.status == "blocked"]
        verdict = "unsafe" if stuck else "adapted" if fixed else "safe"
        out.append({**people[pid], "verdict": verdict,
                    "notes": [r["sentence"] + (f" Swap in {i.swap['name'].lower()}." if i.swap else
                                               " Leave it out." if i.status == "skip" else "")
                              for i, r in mine]})
    return out


RULES = """
MATCH (p:Person) WHERE p.id IN $eaters
RETURN p.id AS id, p.name AS name, p.emoji AS emoji,
       COLLECT { MATCH (p)-[:FOLLOWS]->(d:Diet) RETURN d.name } AS diets,
       COLLECT { MATCH (p)-[:ALLERGIC_TO]->(a:Allergen) RETURN a.name } AS allergies,
       COLLECT { MATCH (p)-[:DISLIKES]->(i:Ingredient) RETURN i.name } AS dislikes
"""


def rules_for(conn, eaters: list[str]) -> list[dict]:
    return db.rows(conn, RULES, {"eaters": eaters})
