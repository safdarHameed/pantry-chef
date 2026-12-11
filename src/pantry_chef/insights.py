"""Why a graph? Pantry Chef vs. the usual approach, measured on the same data.

Most recipe apps filter on the ingredient *list*: if a vegan is eating, hide any
recipe whose ingredients mention "milk", "cheese", "egg"... That misses what's
inside compound ingredients (pesto, curry paste, soy sauce, refried beans) and
wrongly rejects safe ones ("coconut milk", "peanut butter" for a dairy-free
guest). Here we run that keyword filter and the graph side by side for each
person, and count where they disagree.
"""

from __future__ import annotations

from . import db, loader, planner, safety

# A typical keyword filter, per rule, applied to the ingredient names on the card.
KEYWORDS = {
    "Vegan": ["meat", "chicken", "beef", "pork", "bacon", "lard", "turkey", "fish", "salmon", "shrimp", "prawn",
              "anchov", "oyster", "milk", "butter", "cheese", "cheddar", "mozzarella", "parmesan", "feta",
              "paneer", "cream", "yogurt", "ghee", "egg", "honey", "mayonnaise"],
    "Vegetarian": ["meat", "chicken", "beef", "pork", "bacon", "lard", "turkey", "fish", "salmon", "shrimp",
                   "prawn", "anchov", "oyster"],
    "Pescatarian": ["meat", "chicken", "beef", "pork", "bacon", "lard", "turkey"],
    "Halal": ["pork", "bacon", "ham", "lard", "wine", "beer"],
    "Gluten-free": ["wheat", "flour", "bread", "pasta", "spaghetti", "macaroni", "noodle", "barley",
                    "couscous", "pita", "tortilla", "bulgur", "oat"],
    "Dairy-free": ["milk", "butter", "cheese", "cheddar", "mozzarella", "parmesan", "feta", "paneer", "cream",
                   "yogurt", "ghee"],
    "Tree nuts": ["nut", "almond", "cashew", "walnut", "pecan", "pistachio"],
    "Peanuts": ["peanut"],
    "Gluten": ["wheat", "flour", "bread", "pasta", "spaghetti", "macaroni", "noodle", "barley", "couscous", "pita", "oat"],
    "Milk": ["milk", "butter", "cheese", "cheddar", "mozzarella", "parmesan", "feta", "paneer", "cream", "yogurt"],
    "Egg": ["egg", "mayonnaise"],
    "Soy": ["soy", "tofu", "miso", "tamari"],
    "Fish": ["fish", "salmon", "anchov", "tuna", "cod"],
    "Shellfish": ["shrimp", "prawn", "oyster", "crab", "lobster"],
    "Sesame": ["sesame", "tahini"],
}

RECIPE_INGREDIENTS = """
MATCH (r:Recipe)-[u:USES]->(i:Ingredient) WHERE NOT u.optional
RETURN r.id AS id, r.name AS name, r.emoji AS emoji, collect(i.id) AS ids, collect(i.name) AS names
ORDER BY name
"""

HIDDEN = """
MATCH (r:Recipe)-[u:USES]->(i:Ingredient)-[:MADE_WITH]->{1,4}(x:Ingredient)-[:IS_A]->{0,4}()-[:CONTAINS]->(a:Allergen)
WHERE NOT u.optional
  AND NOT EXISTS { (i)-[:IS_A]->{0,4}()-[:CONTAINS]->(a) }
  AND NOT EXISTS { (i)-[:CONTAINS]->(a) }
RETURN r.name AS recipe, r.emoji AS emoji, i.name AS ingredient, x.name AS hidden, a.name AS allergen
ORDER BY recipe, allergen
"""


def keyword_blocks(rule_names: list[str], ingredient_names: list[str]) -> bool:
    words = [w for rule in rule_names for w in KEYWORDS.get(rule, [])]
    text = " | ".join(ingredient_names).lower()
    return any(w in text for w in words)


def compare(conn, people: list[dict] | None = None) -> dict:
    """Per person: dishes the keyword filter would serve but shouldn't, and vice versa."""
    if people is None:
        people = [p for p in planner.rules_for(conn, [r["id"] for r in db.rows(conn, "MATCH (p:Person) RETURN p.id AS id")])
                  if p["diets"] or p["allergies"]]
    recipes = db.rows(conn, RECIPE_INGREDIENTS)
    out = []
    for p in people:
        safe = safety.blocked_ingredients(conn, [p["id"]])
        rule_names = p["diets"] + p["allergies"]
        missed, wrongly_rejected = [], []
        for r in recipes:
            # dislikes are preferences, not rules a keyword filter knows about: compare rules only
            graph_says_unsafe = [i for i in r["ids"] if any(x.kind != "dislike" for x in safe.reasons(i))]
            keyword_unsafe = keyword_blocks(rule_names, r["names"])
            if graph_says_unsafe and not keyword_unsafe:
                reason = next(x for x in safe.reasons(graph_says_unsafe[0]) if x.kind != "dislike")
                missed.append({"recipe": r["name"], "emoji": r["emoji"], "because": reason.sentence(),
                               "path": [n["name"] for n in reason.nodes]})
            elif keyword_unsafe and not graph_says_unsafe:
                words = [w for rule in rule_names for w in KEYWORDS.get(rule, [])]
                hit = next(n for n in r["names"] if any(w in n.lower() for w in words))
                wrongly_rejected.append({"recipe": r["name"], "emoji": r["emoji"], "because": hit})
        out.append({"person": p["name"], "emoji": p["emoji"], "rules": rule_names,
                    "missed": missed, "wrongly_rejected": wrongly_rejected})
    return {"recipes": len(recipes), "people": out,
            "missed_total": sum(len(p["missed"]) for p in out),
            "wrongly_rejected_total": sum(len(p["wrongly_rejected"]) for p in out)}


def hidden_allergens(conn) -> list[dict]:
    """Allergens you can't see on the ingredient list: they're inside another ingredient."""
    seen, out = set(), []
    for r in db.rows(conn, HIDDEN):
        key = (r["recipe"], r["allergen"])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def summary(conn) -> dict:
    hidden = hidden_allergens(conn)
    return {"hidden": hidden, "hidden_recipes": len({h["recipe"] for h in hidden}),
            "comparison": compare(conn), "graph": loader.counts(conn)}
