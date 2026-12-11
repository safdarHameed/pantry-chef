"""Ask Chef: a chat agent that answers by walking the Relate graph.

Two brains, same tools:

* **Offline (default, no key needed).** A small intent parser understands things
  like "my vegan friend is coming, something under 30 minutes with spinach",
  "what can I use instead of eggs?", "is the pad thai safe for Aisha?" or
  "what's in pesto?", then calls the graph tools below.
* **Claude (when credentials are set).** Claude Opus 5.5 gets the same tools
  and decides which to call. It never judges safety itself: every answer comes
  from a graph lookup, and the UI shows each lookup in a trace.

Guests mentioned in chat ("a friend who's allergic to sesame") are added inside a
Relate transaction that is always rolled back: a what-if that never touches the
saved household.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field

from . import db, household, loader, planner, safety

MODEL = os.environ.get("PANTRY_CHEF_MODEL", "claude-opus-5-5")
MAX_STEPS = 8

DIET_WORDS = {
    "vegan": "vegan", "plant-based": "vegan", "plant based": "vegan",
    "vegetarian": "vegetarian", "veggie": "vegetarian",
    "pescatarian": "pescatarian", "halal": "halal",
    "gluten-free": "gluten-free", "gluten free": "gluten-free", "coeliac": "gluten-free", "celiac": "gluten-free",
    "dairy-free": "dairy-free", "dairy free": "dairy-free", "lactose": "dairy-free",
}
ALLERGY_WORDS = {
    "tree nut": "tree-nut", "tree-nut": "tree-nut", "nut": "tree-nut", "nuts": "tree-nut",
    "peanut": "peanut", "peanuts": "peanut", "gluten": "gluten", "wheat": "gluten",
    "dairy": "milk", "milk": "milk", "egg": "egg", "eggs": "egg", "soy": "soy",
    "fish": "fish", "shellfish": "shellfish", "shrimp": "shellfish", "prawn": "shellfish",
    "sesame": "sesame",
}
FIRST_PERSON = re.compile(r"\b(i'm|i am|im|i can't|i cannot|i don't|i do not|i'm allergic|my diet|i follow|i eat)\b")
GREETING = re.compile(r"^\s*(hi|hello|hey|salam|assalam[a-z ]*|good (morning|evening|afternoon)|thanks|thank you)\b[\s!.?]*$")
ALLERGY_PATTERNS = [r"allergic to ((?:[a-z\-]+(?:,| and| or)? ?){1,6})", r"([a-z\-]+) allerg", r"no ([a-z\-]+)",
                    r"([a-z\-]+)-free", r"can't (?:have|eat) ([a-z\- ]+?)(?:[,.!?]| and | but |$)"]


@dataclass
class Turn:
    reply: str
    mode: str = "offline"
    cards: list[dict] = field(default_factory=list)
    facts: dict | None = None
    swaps: list[dict] | None = None
    trace: list[dict] = field(default_factory=list)
    eaters: list[str] = field(default_factory=list)
    guest: dict | None = None

    def to_dict(self) -> dict:
        return self.__dict__.copy()


# ------------------------------------------------------------------ graph tools

class Tools:
    """The agent's tools. Every call is logged to the trace the UI shows."""

    def __init__(self, conn, eaters: list[str], max_minutes: int = 999):
        self.conn, self.eaters, self.max_minutes = conn, list(eaters), max_minutes
        self.trace: list[dict] = []
        self.last_dishes: list[dict] = []
        self.last_facts: dict | None = None
        self.last_swaps: list[dict] | None = None

    def _log(self, tool: str, args: dict, summary: str) -> None:
        self.trace.append({"tool": tool, "args": args, "summary": summary})

    def get_table(self) -> dict:
        people = household.people(self.conn)
        stocked = planner.kitchen(self.conn)
        out = {"people": [{"id": p["id"], "name": p["name"], "diets": p["follows"],
                           "allergies": p["allergic_to"], "dislikes": p["dislikes"]} for p in people],
               "eating_tonight": self.eaters, "kitchen": sorted(stocked)}
        self._log("get_table", {}, f"{len(people)} people, {len(stocked)} items in the kitchen")
        return out

    def find_dishes(self, eaters: list[str] | None = None, max_minutes: int | None = None,
                    must_use: list[str] | None = None, limit: int = 6) -> dict:
        eaters = eaters or self.eaters
        max_minutes = max_minutes or self.max_minutes
        p = planner.plan(self.conn, eaters, max_minutes)
        dishes = [r for r in p["recipes"] if r["status"] != "blocked"]
        if must_use:  # never "prefer" something someone at the table can't have
            blocked = safety.blocked_ingredients(self.conn, eaters)
            must_use = [i for i in must_use if not blocked.is_blocked(i)]
        if must_use:
            want = set(must_use)
            used = {r["id"]: r["n"] for r in db.rows(self.conn, """
                MATCH (r:Recipe)-[u:USES]->(i:Ingredient) WHERE i.id IN $want AND NOT u.optional
                RETURN r.id AS id, count(i) AS n""", {"want": list(want)})}
            rank = {"ready": 0, "almost": 1, "shop": 2}
            dishes = sorted([d for d in dishes if d["id"] in used],
                            key=lambda d: (-used[d["id"]], rank[d["status"]])) or dishes
        dishes = dishes[:limit]
        self.last_dishes = dishes
        self._log("find_dishes", {"eaters": eaters, "max_minutes": max_minutes, "must_use": must_use or []},
                  f"{p['counts']['ready']} ready, {p['counts']['almost']} one or two items away, "
                  f"{p['counts']['blocked']} ruled out, {p['hidden_catches']} hidden-ingredient catches")
        return {"counts": p["counts"], "best_buys": p["best_buys"][:3],
                "dishes": [{k: d[k] for k in ("id", "name", "emoji", "status", "minutes", "to_buy", "swaps", "uses_up")}
                           for d in dishes]}

    def check_contains(self, ingredients: list[str], targets: list[str]) -> list[dict]:
        """Shortest graph path from each ingredient to each allergen/category asked about."""
        rows = db.rows(self.conn, """
            MATCH path = (i:Ingredient)-[:MADE_WITH]->{0,4}()-[:IS_A]->{0,4}()-[:CONTAINS]->{0,1}(t)
            WHERE i.id IN $ings AND t.id IN $targets AND (t:Allergen OR t:Category)
            RETURN i.name AS ingredient, t.name AS target, [n IN nodes(path) | n.name] AS path
            ORDER BY size(path)""", {"ings": ingredients, "targets": targets})
        seen, hits = set(), []
        for r in rows:
            if (r["ingredient"], r["target"].lower().rstrip("s")) not in seen:
                seen.add((r["ingredient"], r["target"].lower().rstrip("s")))
                hits.append(r)
        self._log("check_contains", {"ingredients": ingredients, "targets": targets},
                  f"{len(hits)} path(s) found" if hits else "no path: not contained")
        return hits

    def explain_dish(self, recipe: str, eaters: list[str] | None = None) -> dict:
        eaters = eaters or self.eaters
        d = planner.recipe_detail(self.conn, recipe, eaters)
        if not d:
            self._log("explain_dish", {"recipe": recipe}, "no such recipe")
            return {"error": f"No recipe with id '{recipe}'. Use search to find the id."}
        self.last_dishes = [d]
        self._log("explain_dish", {"recipe": recipe, "eaters": eaters},
                  f"{d['name']}: {d['status']}, checked {d['ingredients']} ingredients and "
                  f"{d['hidden_components']} hidden components")
        return {"name": d["name"], "status": d["status"], "checks": d["checks"],
                "items": [{"name": i["name"], "status": i["status"], "swap": (i["swap"] or {}).get("name")}
                          for i in d["items"]]}

    def ingredient_info(self, ingredient: str) -> dict:
        f = safety.ingredient_facts(self.conn, ingredient)
        if not f:
            self._log("ingredient_info", {"ingredient": ingredient}, "unknown ingredient")
            return {"error": f"No ingredient with id '{ingredient}'. Use search to find the id."}
        self.last_facts = f
        self._log("ingredient_info", {"ingredient": ingredient},
                  f"{f['name']}: made with {len(f['made_with'])} things, allergens {', '.join(f['allergens']) or 'none'}")
        return f

    def find_swaps(self, ingredient: str, eaters: list[str] | None = None) -> dict:
        eaters = eaters or self.eaters
        safe = safety.blocked_ingredients(self.conn, eaters)
        stocked = planner.kitchen(self.conn)
        rows = db.rows(self.conn, """
            MATCH (i:Ingredient {id: $id})-[s:SWAP_FOR]->(alt:Ingredient)
            RETURN alt.id AS id, alt.name AS name, alt.emoji AS emoji, s.note AS note, s.only_in AS only_in
            ORDER BY name""", {"id": ingredient})
        swaps = [{**r, "safe": not safe.is_blocked(r["id"]), "have": r["id"] in stocked,
                  "why_not": [x.sentence() for x in safe.reasons(r["id"])]} for r in rows]
        swaps.sort(key=lambda s: (not s["safe"], not s["have"], s["name"]))
        self.last_swaps = swaps
        self._log("find_swaps", {"ingredient": ingredient, "eaters": eaters},
                  f"{sum(s['safe'] for s in swaps)} safe swaps of {len(swaps)}")
        return {"ingredient": ingredient, "swaps": swaps}

    def search(self, text: str) -> dict:
        q = " OR ".join(re.findall(r"[a-z]{3,}", text.lower())) or text
        out = {}
        for idx, label in (("ingredient_text", "ingredients"), ("recipe_text", "recipes")):
            try:
                out[label] = db.rows(self.conn, f"""
                    CALL db.index.fulltext.queryNodes('{idx}', $q) YIELD node, score
                    RETURN node.id AS id, node.name AS name, score ORDER BY score DESC LIMIT 5""", {"q": q})
            except Exception:
                out[label] = []
        self._log("search", {"text": text}, f"{len(out['ingredients'])} ingredients, {len(out['recipes'])} recipes")
        return out

    def run_cypher(self, statement: str) -> dict:
        """Read-only Cypher: it runs in a transaction that is always rolled back."""
        self.conn.autocommit = False
        try:
            rows = db.rows(self.conn, statement)[:25]
            self._log("run_cypher", {"statement": statement}, f"{len(rows)} rows")
            return {"rows": rows}
        except Exception as e:  # Relate's errors explain how to fix the query
            self._log("run_cypher", {"statement": statement}, "error")
            return {"error": str(e)}
        finally:
            self.conn.rollback()
            self.conn.autocommit = True


TOOL_SPECS = [
    {"name": "get_table", "description": "Who is in the household (diets, allergies, dislikes), who is eating tonight, and what is in the kitchen.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "find_dishes", "description": "Rank recipes for the people eating, using the kitchen. Ingredients that someone can't have (including hidden ones inside sauces and pastes) are swapped for safe alternatives or rule the dish out. Returns status ready / almost (1-2 items to buy) / shop, plus best single items to buy.",
     "input_schema": {"type": "object", "properties": {
         "eaters": {"type": "array", "items": {"type": "string"}, "description": "person ids; default: tonight's table"},
         "max_minutes": {"type": "integer"},
         "must_use": {"type": "array", "items": {"type": "string"}, "description": "ingredient ids to prefer"}}}},
    {"name": "explain_dish", "description": "Per-person safety verdict for one recipe, with the graph path behind every swap or block.",
     "input_schema": {"type": "object", "properties": {"recipe": {"type": "string", "description": "recipe id"},
                                                       "eaters": {"type": "array", "items": {"type": "string"}}},
                      "required": ["recipe"]}},
    {"name": "check_contains", "description": "Does an ingredient (or every ingredient of a recipe) contain an allergen or category such as pork, meat or alcohol? Follows every made-with and is-a link and returns the shortest path for each hit; an empty list means no.",
     "input_schema": {"type": "object", "properties": {
         "ingredients": {"type": "array", "items": {"type": "string"}, "description": "ingredient ids"},
         "targets": {"type": "array", "items": {"type": "string"}, "description": "allergen or category ids, e.g. tree-nut, gluten, pork, alcohol"}},
                      "required": ["ingredients", "targets"]}},
    {"name": "ingredient_info", "description": "What an ingredient is made with (all levels), its allergens, and which diets it suits.",
     "input_schema": {"type": "object", "properties": {"ingredient": {"type": "string", "description": "ingredient id"}},
                      "required": ["ingredient"]}},
    {"name": "find_swaps", "description": "Replacements for an ingredient, marked safe/unsafe for the people eating and whether they're in the kitchen.",
     "input_schema": {"type": "object", "properties": {"ingredient": {"type": "string"},
                                                       "eaters": {"type": "array", "items": {"type": "string"}}},
                      "required": ["ingredient"]}},
    {"name": "search", "description": "Full-text search for ingredient and recipe ids by name.",
     "input_schema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}},
    {"name": "run_cypher", "description": "Run a read-only Cypher query on the Relate graph (labels: Recipe, Ingredient, Category, Allergen, Diet, Person, Kitchen, Cuisine; rels: USES, MADE_WITH, IS_A, CONTAINS, SWAP_FOR, AVOIDS, FOLLOWS, ALLERGIC_TO, DISLIKES, STOCKS, FROM). Changes are always rolled back.",
     "input_schema": {"type": "object", "properties": {"statement": {"type": "string"}}, "required": ["statement"]}},
]

SYSTEM = """You are Chef, the assistant inside Pantry Chef. Pantry Chef keeps recipes, ingredients, what each \
ingredient is made with, allergens, diets, safe swaps, the household and the kitchen in a Relate graph.

Rules:
- Never decide food safety yourself. Use the tools: they follow hidden ingredients through the graph.
- Ingredient and recipe ids are snake_case (e.g. soy_sauce, pad_thai). Use search when unsure.
- If a guest is mentioned, they have already been added to tonight's table as person id "guest".
- Answer in 2-5 short sentences, friendly and concrete. Name the dish, what to swap and why \
(e.g. "the soy sauce has wheat in it, so use tamari for Sam"). Mention what to buy only if needed.
- Don't list every dish: the app shows the dishes you looked up as cards next to your answer."""


# ------------------------------------------------------------------ understanding text (offline)

def _vocab(conn) -> tuple[list[tuple[str, str]], dict[str, str], list[dict]]:
    words = []
    for i in db.rows(conn, "MATCH (i:Ingredient) RETURN i.id AS id, i.name AS name, i.aliases AS aliases"):
        for w in [i["name"], *(i["aliases"] or [])]:
            words.append((w.lower(), i["id"]))
    words.sort(key=lambda w: -len(w[0]))
    people = {p["name"].lower(): p["id"] for p in household.people(conn)}
    recipes = db.rows(conn, "MATCH (r:Recipe) RETURN r.id AS id, r.name AS name")
    return words, people, recipes


def find_ingredients(text: str, vocab: list[tuple[str, str]]) -> list[str]:
    found, taken = [], text.lower()
    for word, iid in vocab:
        pattern = r"\b" + re.escape(word) + r"(es|s)?\b"
        if re.search(pattern, taken):
            if iid not in found:
                found.append(iid)
            taken = re.sub(pattern, " ", taken)
    return found


def find_recipe(text: str, recipes: list[dict]) -> str | None:
    t = text.lower()
    best, best_n = None, 0
    for r in recipes:
        words = [w for w in re.findall(r"[a-z]+", r["name"].lower()) if len(w) > 2 and w not in {"and", "the", "with"}]
        n = sum(1 for w in words if re.search(r"\b" + w + r"\b", t))
        need = len(words) if len(words) <= 3 else len(words) - 1  # short names must match in full
        if words and n >= need and n > best_n:
            best, best_n = r["id"], n
    return best


def parse_guest(text: str) -> dict | None:
    t = text.lower()
    diets = sorted({d for w, d in DIET_WORDS.items() if re.search(r"\b" + re.escape(w) + r"\b", t)})
    allergies = set()
    for pat in ALLERGY_PATTERNS:
        for m in re.findall(pat, t):
            for w, a in ALLERGY_WORDS.items():
                if re.search(r"\b" + re.escape(w) + r"\b", m):
                    allergies.add(a)
    if "gluten-free" in diets:
        allergies.discard("gluten")
    if "dairy-free" in diets:
        allergies.discard("milk")
    if not diets and not allergies:
        return None
    return {"id": "guest", "name": "Guest", "emoji": "🧑", "guest": True,
            "follows": diets, "allergic_to": sorted(allergies)}


CATEGORY_WORDS = {"pork": "pork", "bacon": "pork", "lard": "pork", "meat": "meat", "alcohol": "alcohol",
                  "wine": "alcohol", "beer": "alcohol", "animal products": "animal-product", "seafood": "seafood",
                  "poultry": "poultry", "chicken": "poultry", "beef": "red-meat"}


def contains_targets(text: str) -> set[str]:
    """Allergens or categories named in a 'does X contain ...' question."""
    found = {a for w, a in ALLERGY_WORDS.items() if re.search(r"\b" + re.escape(w) + r"\b", text)}
    found |= {c for w, c in CATEGORY_WORDS.items() if re.search(r"\b" + re.escape(w) + r"\b", text)}
    return found


def parse_minutes(text: str) -> int | None:
    t = text.lower()
    m = re.search(r"(\d+)\s*(?:min|mins|minutes)\b", t)
    if m:
        return int(m.group(1))
    if re.search(r"\b(an|one|1)\s*hour\b", t):
        return 60
    if re.search(r"\b(quick|fast|hurry|rush)\b", t):
        return 20
    return None


def parse_people(text: str, people: dict[str, str], default: list[str]) -> list[str]:
    t = text.lower()
    if re.search(r"\b(everyone|everybody|all of us|whole family|the family)\b", t):
        return list(people.values())
    named = [pid for name, pid in people.items() if name != "me" and re.search(r"\b" + re.escape(name) + r"\b", t)]
    if not named:
        return list(default)
    return list(dict.fromkeys((["me"] if "me" in people.values() else []) + named))


# ------------------------------------------------------------------ the two brains

def ask(conn, message: str, eaters: list[str], max_minutes: int = 999, history: list[dict] | None = None,
        use_llm: bool | None = None) -> Turn:
    """Answer one chat message. A guest mentioned in the message exists only for this answer."""
    words, people, recipes = _vocab(conn)
    guest = parse_guest(message)
    who = parse_people(message, people, eaters)
    minutes = parse_minutes(message) or max_minutes
    conn.autocommit = False
    try:
        if guest:
            loader.write_person(conn, guest)
            who = list(dict.fromkeys(who + ["guest"]))
        tools = Tools(conn, who, minutes)
        tools.first_person = bool(guest) and bool(FIRST_PERSON.search(message.lower()))
        llm = llm_available() if use_llm is None else use_llm
        turn = None
        if llm:
            try:
                turn = _ask_claude(tools, message, history or [])
            except Exception as e:  # network/credentials problems never break the app
                tools.trace.append({"tool": "claude", "args": {}, "summary": f"Claude unavailable ({type(e).__name__}); answered offline"})
        if turn is None:
            turn = _ask_offline(tools, message, words, recipes)
        turn.trace, turn.eaters, turn.guest = tools.trace, who, guest
        return turn
    finally:
        conn.rollback()  # the what-if guest (and anything else) is never saved
        conn.autocommit = True


def _ask_offline(tools: Tools, message: str, words, recipes) -> Turn:
    t = message.lower()
    ings = find_ingredients(message, words)
    recipe = find_recipe(message, recipes)
    names = {p["id"]: p["name"] for p in household.people(tools.conn)}
    names["guest"] = "you" if getattr(tools, "first_person", False) else "your guest"
    table = ", ".join(names.get(e, e) for e in tools.eaters if e != "me") or "you"

    if re.search(r"\b(who are you|what are you|your name|are you (a |an )?(bot|ai|human|real|robot))\b", t):
        return Turn("I'm **Chef**, the assistant inside Pantry Chef. I don't make things up: every answer comes from "
                    "walking the Relate graph of recipes, ingredients, what they're made with, allergens, diets and your "
                    "pantry. Ask me what to cook, whether a dish is safe for someone, what to swap, or what's hiding "
                    "inside an ingredient. Each answer shows the graph lookups I made.")
    if re.search(r"\b(what can you do|help|how do(es)? (you|this|it) work|what do you know|how to use)\b", t):
        return Turn("Here's what I can do, straight from the graph:\n"
                    "• **What to cook**: \"what can I make in 20 minutes?\", \"something with chickpeas\"\n"
                    "• **Is it safe**: \"is the pad thai safe for Aisha?\", \"is miso soup vegetarian?\"\n"
                    "• **What's inside**: \"does butter chicken contain nuts?\", \"what's in pesto?\"\n"
                    "• **Swaps**: \"what can I use instead of eggs?\"\n"
                    "• **Guests**: \"my friend is vegan and allergic to sesame\". They're checked, never saved.\n"
                    "• **Shopping**: \"what should I buy?\"")
    if GREETING.match(t) and re.match(r"\s*thank", t):
        return Turn("You're welcome! Enjoy the meal. 🍽️")
    if GREETING.match(t):
        return Turn("Hi! Tell me who's eating and I'll find something everyone can have. Try: "
                    "\"my friend is vegan, something quick with spinach?\", \"is the pad thai safe for Aisha?\" "
                    "or \"what's in pesto?\"")

    swap_m = re.search(r"(instead of|substitute|replace|swap|out of|don't have|dont have|run out of|ran out of)", t)
    if swap_m and ings:
        res = tools.find_swaps(ings[-1] if "instead of" not in t else _after(t, "instead of", words) or ings[-1])
        ok = [s for s in res["swaps"] if s["safe"]]
        name = _name(tools.conn, res["ingredient"])
        if not ok:
            return Turn(f"I couldn't find a swap for {name} that's safe for {table}.", swaps=res["swaps"])
        first = ok[0]
        have = " You have it in the kitchen." if first["have"] else ""
        return Turn(f"Use **{first['name']}** instead of {name.lower()}: {first['note']}{have}"
                    + (f" Other safe options: {', '.join(s['name'] for s in ok[1:4])}." if len(ok) > 1 else ""),
                    swaps=res["swaps"])

    contain_q = re.match(r"\s*(does|do|has|have)\b", t) and re.search(r"\b(have|has|contain|contains|got)\b", t[4:])
    if contain_q:
        tail = re.split(r"\b(?:have|has|contain|contains|got)\b", t[4:], maxsplit=1)[-1]
        subject = t[: len(t) - len(tail)]
        targets = contains_targets(tail)
        sub_recipe, sub_ings = find_recipe(subject, recipes), find_ingredients(subject, words)
        if targets and (sub_recipe or sub_ings):
            if sub_recipe:
                ids = [r["id"] for r in db.rows(tools.conn, "MATCH (:Recipe {id: $r})-[:USES]->(i) RETURN i.id AS id",
                                                {"r": sub_recipe})]
                label = db.one(tools.conn, "MATCH (r:Recipe {id: $r}) RETURN r.name AS n", {"r": sub_recipe})["n"]
            else:
                ids, label = [sub_ings[0]], _name(tools.conn, sub_ings[0])
            hits = tools.check_contains(ids, sorted(targets))
            if hits:
                return Turn(f"**Yes.** {label} contains {', '.join(dict.fromkeys(h['target'].lower() for h in hits))}: "
                            + "; ".join(" → ".join(_dedupe(([label] if sub_recipe else []) + h["path"])) for h in hits[:3]) + ".")
            names = ", ".join(sorted(targets)).replace("-", " ")
            return Turn(f"**No.** Nothing in {label.lower()} contains {names}, following every "
                        f"\"made with\" link in the graph. (Always check the label of the brand you buy.)")

    asked_rules = "guest" in tools.eaters or re.search(
        r"\b(vegan|vegetarian|halal|pescatarian|gluten|dairy|lactose|celiac|coeliac|allerg|suitable|contain)", t)
    if recipe and (re.search(r"\b(safe|can|okay|ok|fine|allowed|eat)\b", t) or asked_rules):
        d = tools.explain_dish(recipe)
        checks = [c for c in d["checks"] if c["id"] != "me"] or d["checks"]
        verdicts = {c["verdict"] for c in checks}
        head = ("No: not as written, and there's no safe swap." if "unsafe" in verdicts
                else "Not as written, but yes with a swap." if "adapted" in verdicts else "Yes, it's safe as written.")
        lines = [head]
        for c in checks:
            if c["verdict"] == "safe":
                lines.append(f"✅ {c['name']}: safe as written.")
            elif c["verdict"] == "adapted":
                lines.append(f"🔄 {c['name']}: " + " ".join(c["notes"][:2]))
            else:
                lines.append(f"⛔ {c['name']}: " + " ".join(c["notes"][:2]))
        return Turn(f"**{d['name']}** for {table}:\n" + "\n".join(lines or ["Safe for everyone."]),
                    cards=tools.last_dishes)

    guest_rules = parse_guest(message) or {"follows": [], "allergic_to": []}
    wants_yes_no = (guest_rules["follows"] or guest_rules["allergic_to"]) and not recipe and re.match(r"\s*(is|are|can)\b", t)
    if ings and wants_yes_no:
        f = tools.ingredient_info(ings[0])
        alg = {a["id"]: a["name"] for a in db.rows(tools.conn, "MATCH (a:Allergen) RETURN a.id AS id, a.name AS name")}
        diet = {d["id"]: d["name"] for d in db.rows(tools.conn, "MATCH (d:Diet) RETURN d.id AS id, d.name AS name")}
        bad = [alg[a] for a in guest_rules["allergic_to"] if alg[a] in f["allergens"]]
        bad += [diet[d] for d in guest_rules["follows"] if diet[d] not in f["suits"]]
        inside = ", ".join(x["name"].lower() for x in f["made_with"])
        why = f" It's made with {inside}." if inside else ""
        if bad:
            msg = f"**No.** {f['name']} isn't {' or '.join(b.lower() + '-safe' if b in alg.values() else b.lower() for b in bad)}.{why}"
        else:
            msg = f"**Yes.** {f['name']} is fine for that.{why}"
        return Turn(msg + f" Allergens: {', '.join(f['allergens']) or 'none'}.", facts=f)

    if ings and re.search(r"(what'?s in|what is in|made (with|of|from)|contain|ingredients of|inside)", t):
        f = tools.ingredient_info(ings[0])
        parts = ", ".join(x["name"].lower() for x in f["made_with"]) or "nothing else; it's a basic ingredient"
        suits = ", ".join(f["suits"]) or "none of the diets we track"
        return Turn(f"**{f['name']}** is made with {parts}. Allergens: {', '.join(f['allergens']) or 'none'}. "
                    f"Suits: {suits}.", facts=f)

    if re.search(r"\b(buy|shop|shopping|store|grocer)", t):
        res = tools.find_dishes()
        buys = res["best_buys"]
        if not buys:
            return Turn("Nothing single-handedly unlocks a new dish right now. Try adding a few staples.")
        b = buys[0]
        return Turn(f"Buy **{b['name']}**: it unlocks {len(b['unlocks'])} dish(es) for {table}: "
                    f"{', '.join(b['unlocks'][:4])}.", cards=tools.last_dishes)

    cooking = re.search(r"\b(cook|make|eat|dinner|lunch|breakfast|brunch|supper|snack|dessert|recipe|dish|meal|hungry|"
                        r"tonight|today|quick|something|idea|suggest|menu|food|serve|prepare|use up|leftover)", t)
    if not (cooking or ings or "guest" in tools.eaters or tools.max_minutes < 999 or len(tools.eaters) > 1
            and parse_people_mentioned(t, names)):
        return Turn("I'm not sure about that one. I only know what's in the graph: recipes, ingredients, allergens, "
                    "diets, swaps and your pantry. Try \"what can I cook tonight?\", \"is miso soup vegetarian?\" "
                    "or \"does pesto contain nuts?\"")
    res = tools.find_dishes(must_use=ings or None)
    dishes = res["dishes"]
    if not dishes:
        return Turn(f"I couldn't find anything that works for {table} in that time. Try a longer time limit.")
    top = dishes[0]
    ready = [d for d in dishes if d["status"] == "ready"]
    intro = f"For {table}" + (f", in {tools.max_minutes} minutes or less" if tools.max_minutes < 999 else "")
    if top["status"] == "ready":
        swaps = "; ".join(f"{s['from']} → {s['to']}" for s in top["swaps"])
        msg = f"{intro}, you can make **{top['name']}** right now" + (f" (swap {swaps})" if swaps else "") + "."
        if len(ready) > 1:
            msg += f" Also ready: {', '.join(d['name'] for d in ready[1:3])}."
    else:
        buy = ", ".join(x["name"].lower() for x in top["to_buy"])
        msg = f"{intro}, the closest is **{top['name']}**: you'd just need {buy}."
    return Turn(msg, cards=dishes)


def parse_people_mentioned(t: str, names: dict) -> bool:
    return any(re.search(r"\b" + re.escape(n.lower()) + r"\b", t) for pid, n in names.items() if pid not in ("me", "guest"))


def _dedupe(names: list[str]) -> list[str]:
    """Drop repeated neighbours in a path (Fish → Fish) so it reads naturally."""
    return [n for k, n in enumerate(names) if k == 0 or n.lower().rstrip("s") != names[k - 1].lower().rstrip("s")]


def _after(t: str, phrase: str, words) -> str | None:
    found = find_ingredients(t.split(phrase, 1)[1], words)
    return found[0] if found else None


def _name(conn, iid: str) -> str:
    r = db.one(conn, "MATCH (i:Ingredient {id: $id}) RETURN i.name AS n", {"id": iid})
    return r["n"] if r else iid


def llm_available() -> bool:
    if os.environ.get("PANTRY_CHEF_OFFLINE"):
        return False
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    if os.environ.get("PANTRY_CHEF_USE_CLAUDE"):
        return True
    from pathlib import Path  # a profile saved by `ant auth login`, which the SDK reads automatically
    return any((Path.home() / ".config" / "anthropic").glob("**/*.json"))


def _ask_claude(tools: Tools, message: str, history: list[dict]) -> Turn:
    import anthropic

    client = anthropic.Anthropic()
    msgs = [{"role": h["role"], "content": h["text"]} for h in history[-6:]
            if h.get("role") in ("user", "assistant") and h.get("text")]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    msgs.append({"role": "user", "content": message})
    table = tools.get_table()
    msgs[-1]["content"] = f"{message}\n\n(Tonight's table: {json.dumps(table['eating_tonight'])}; " \
                          f"time limit: {tools.max_minutes if tools.max_minutes < 999 else 'none'} minutes.)"
    response = None
    for _ in range(MAX_STEPS):
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM,
            tools=TOOL_SPECS,
            messages=msgs,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            return Turn("Sorry, I can't help with that one. Try asking about dishes, swaps or ingredients.",
                        mode="claude")
        if response.stop_reason != "tool_use":
            break
        msgs.append({"role": "assistant", "content": response.content})
        results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            fn = getattr(tools, block.name, None)
            try:
                out = fn(**(block.input or {})) if fn else {"error": f"unknown tool {block.name}"}
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": json.dumps(out, default=str)})
            except Exception as e:
                results.append({"type": "tool_result", "tool_use_id": block.id, "content": str(e), "is_error": True})
        msgs.append({"role": "user", "content": results})
    text = "".join(b.text for b in (response.content if response else []) if b.type == "text").strip()
    return Turn(text or "I looked that up; see the dishes on the right.", mode="claude",
                cards=tools.last_dishes, facts=tools.last_facts, swaps=tools.last_swaps)
