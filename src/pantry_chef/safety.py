"""Who can eat what, and why: the hidden-ingredient check.

One Cypher query walks from every ingredient through what it's MADE_WITH (any
depth up to 4), up its IS_A category chain, to an allergen it CONTAINS, and
matches that against each person's allergies, diets and dislikes:

    Pesto -MADE_WITH-> Pine nuts -IS_A-> Tree nut -CONTAINS-> Tree nuts   (Aisha is allergic)
    Soy sauce -MADE_WITH-> Wheat -IS_A-> Gluten grain -CONTAINS-> Gluten (Sam is gluten-free)
    Parmesan -MADE_WITH-> Animal rennet -IS_A-> Slaughter by-product    (Aisha is vegetarian)

Every block comes back with the exact path, so the app can show *why*.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import db

# Rules come from three relationship types on a Person; all end at a target node
# (Allergen, Category or Ingredient) that an ingredient's path may reach.
BLOCKED = """
MATCH (p:Person) WHERE p.id IN $eaters
CALL (p) {
  MATCH (p)-[:ALLERGIC_TO]->(t:Allergen) RETURN t, 'allergy' AS kind, t.name AS rule
  UNION
  MATCH (p)-[:FOLLOWS]->(d:Diet)-[:AVOIDS]->(t) RETURN t, 'diet' AS kind, d.name AS rule
  UNION
  MATCH (p)-[:DISLIKES]->(t:Ingredient) RETURN t, 'dislike' AS kind, t.name AS rule
}
MATCH path = (i:Ingredient)-[:MADE_WITH]->{0,4}()-[:IS_A]->{0,4}()-[:CONTAINS]->{0,1}(t)
RETURN i.id AS ingredient, p.id AS person, p.name AS person_name, kind, rule,
       [n IN nodes(path) | {id: n.id, name: n.name, kind: labels(n)[0]}] AS nodes,
       [r IN relationships(path) | type(r)] AS rels
"""


@dataclass
class Reason:
    """One rule that blocks an ingredient for one person, with the graph path."""
    person: str
    person_name: str
    kind: str            # allergy | diet | dislike
    rule: str            # e.g. "Tree nuts", "Vegan"
    nodes: list[dict]    # the path, ingredient first
    rels: list[str]

    @property
    def hidden(self) -> bool:
        """True when the culprit is inside another ingredient (needs a MADE_WITH hop)."""
        return "MADE_WITH" in self.rels

    @property
    def culprit(self) -> str:
        """The ingredient that actually causes the problem (deepest ingredient on the path)."""
        ings = [n for n in self.nodes if n["kind"] == "Ingredient"]
        return ings[-1]["name"]

    def sentence(self) -> str:
        what = {"allergy": f"is allergic to {self.rule.lower()}",
                "diet": f"is {self.rule.lower()}",
                "dislike": f"doesn't like {self.rule.lower()}"}[self.kind]
        first = self.nodes[0]["name"]
        if self.hidden:
            return f"{self.culprit} inside the {first.lower()}: {self.person_name} {what}."
        if self.kind == "dislike":
            return f"{self.person_name} doesn't like {first.lower()}."
        return f"{self.person_name} {what}, so no {first.lower()}."

    def to_dict(self) -> dict:
        return {"person": self.person, "person_name": self.person_name, "kind": self.kind,
                "rule": self.rule, "nodes": self.nodes, "rels": self.rels,
                "hidden": self.hidden, "sentence": self.sentence()}


@dataclass
class Safety:
    eaters: list[str]
    blocked: dict[str, list[Reason]] = field(default_factory=dict)  # ingredient id -> reasons

    def is_blocked(self, ingredient: str) -> bool:
        return ingredient in self.blocked

    def reasons(self, ingredient: str) -> list[Reason]:
        return self.blocked.get(ingredient, [])


def blocked_ingredients(conn, eaters: list[str]) -> Safety:
    """Every ingredient someone at the table can't have, with the shortest reason per rule."""
    best: dict[tuple, Reason] = {}
    for r in db.rows(conn, BLOCKED, {"eaters": list(eaters)}):
        key = (r["ingredient"], r["person"], r["kind"], r["rule"])
        reason = Reason(r["person"], r["person_name"], r["kind"], r["rule"], r["nodes"], r["rels"])
        if key not in best or len(reason.nodes) < len(best[key].nodes):
            best[key] = reason
    safety = Safety(list(eaters))
    for (ing, *_), reason in sorted(best.items()):
        safety.blocked.setdefault(ing, []).append(reason)
    return safety


# What an ingredient is really made of: the tree used in the "inside this" view.
COMPONENTS = """
MATCH path = (i:Ingredient {id: $id})-[:MADE_WITH]->{1,4}(x:Ingredient)
RETURN [n IN nodes(path) | n.id] AS chain
"""

INGREDIENT_FACTS = """
MATCH (i:Ingredient {id: $id})
OPTIONAL MATCH (i)-[:MADE_WITH]->{0,4}()-[:IS_A]->{0,4}()-[:CONTAINS]->(a:Allergen)
WITH i, collect(DISTINCT a.name) AS allergens
OPTIONAL MATCH (i)-[:MADE_WITH]->{0,4}(x)-[:IS_A]->{1,4}(c:Category)
WITH i, allergens, collect(DISTINCT c.name) AS categories
RETURN i.id AS id, i.name AS name, i.emoji AS emoji, allergens, categories,
       COLLECT { MATCH (i)-[:IS_A]->(c:Category) RETURN c.name } AS is_a,
       COLLECT { MATCH (d:Diet) WHERE NOT EXISTS {
           MATCH (i)-[:MADE_WITH]->{0,4}()-[:IS_A]->{0,4}()-[:CONTAINS]->{0,1}(t)<-[:AVOIDS]-(d) }
         RETURN d.name } AS suits,
       COLLECT { MATCH (r:Recipe)-[:USES]->(i) RETURN r.name } AS used_in
"""


def ingredient_facts(conn, ingredient: str) -> dict | None:
    """Everything the graph knows about one ingredient: hidden components, allergens, diets."""
    facts = db.one(conn, INGREDIENT_FACTS, {"id": ingredient})
    if not facts:
        return None
    names = {r["id"]: r for r in db.rows(conn, "MATCH (i:Ingredient) RETURN i.id AS id, i.name AS name, i.emoji AS emoji")}
    tree: dict = {}
    for row in db.rows(conn, COMPONENTS, {"id": ingredient}):
        node = tree
        for uid in row["chain"][1:]:
            node = node.setdefault(uid, {})

    def build(t: dict) -> list[dict]:
        return [{"id": k, "name": names[k]["name"], "emoji": names[k]["emoji"], "made_with": build(v)}
                for k, v in sorted(t.items())]

    facts["made_with"] = build(tree)
    return facts
