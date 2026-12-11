"""Build the Relate graph from the YAML sources in data/source/.

Graph model
-----------
  (:Recipe)-[:USES {qty, optional}]->(:Ingredient)
  (:Recipe)-[:FROM]->(:Cuisine)
  (:Ingredient)-[:MADE_WITH]->(:Ingredient)        compound ingredients (pesto, soy sauce...)
  (:Ingredient)-[:IS_A]->(:Category)-[:IS_A]->(:Category)
  (:Ingredient|:Category)-[:CONTAINS]->(:Allergen)
  (:Ingredient)-[:SWAP_FOR {note, only_in}]->(:Ingredient)
  (:Diet)-[:AVOIDS]->(:Category|:Allergen)
  (:Person)-[:FOLLOWS]->(:Diet)
  (:Person)-[:ALLERGIC_TO]->(:Allergen)
  (:Person)-[:DISLIKES]->(:Ingredient)
  (:Kitchen)-[:STOCKS {use_soon}]->(:Ingredient)

Every node has a unique `id` within its label.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from . import db


class DataError(ValueError):
    """The YAML sources reference something that doesn't exist."""


def _read(source: Path, name: str):
    with open(source / name, encoding="utf-8") as f:
        return yaml.safe_load(f)


def read_sources(source: Path | None = None) -> dict:
    source = source or db.SOURCE_DIR
    tax = _read(source, "taxonomy.yaml")
    data = {
        "allergens": tax["allergens"],
        "categories": tax["categories"],
        "diets": tax["diets"],
        "ingredients": _read(source, "ingredients.yaml"),
        "swaps": _read(source, "swaps.yaml"),
        "recipes": _read(source, "recipes.yaml"),
        "household": _read(source, "household.yaml"),
    }
    validate(data)
    return data


def validate(d: dict) -> None:
    """Fail loudly, with every problem listed, if a reference is broken."""
    errors: list[str] = []
    allergens = {a["id"] for a in d["allergens"]}
    cats = {c["id"] for c in d["categories"]}
    diets = {x["id"] for x in d["diets"]}
    ings = [i["id"] for i in d["ingredients"]]
    ing_set = set(ings)

    def check(ref, pool, where):
        if ref not in pool:
            errors.append(f"{where}: unknown '{ref}'")

    for dup in {i for i in ings if ings.count(i) > 1}:
        errors.append(f"ingredient '{dup}' is defined twice")
    for c in d["categories"]:
        for p in c.get("is", []):
            check(p, cats, f"category {c['id']}.is")
        for a in c.get("contains", []):
            check(a, allergens, f"category {c['id']}.contains")
    for x in d["diets"]:
        for t in x["avoids"]:
            check(t, cats | allergens, f"diet {x['id']}.avoids")
    for i in d["ingredients"]:
        check(i["is"], cats, f"ingredient {i['id']}.is")
        for m in i.get("made_with", []):
            check(m, ing_set, f"ingredient {i['id']}.made_with")
        for a in i.get("contains", []):
            check(a, allergens, f"ingredient {i['id']}.contains")
    for s in d["swaps"]:
        check(s["from"], ing_set, "swap.from")
        check(s["to"], ing_set, "swap.to")
    rids = [r["id"] for r in d["recipes"]]
    for dup in {r for r in rids if rids.count(r) > 1}:
        errors.append(f"recipe '{dup}' is defined twice")
    for r in d["recipes"]:
        for i in list(r["uses"]) + list(r.get("optional") or {}):
            check(i, ing_set, f"recipe {r['id']}")
    hh = d["household"]
    for p in hh["people"]:
        for x in p.get("follows", []):
            check(x, diets, f"person {p['id']}.follows")
        for a in p.get("allergic_to", []):
            check(a, allergens, f"person {p['id']}.allergic_to")
        for i in p.get("dislikes", []):
            check(i, ing_set, f"person {p['id']}.dislikes")
    for i in hh["kitchen"]:
        check(i, ing_set, "kitchen")
    if errors:
        raise DataError("Broken references in data/source:\n  " + "\n  ".join(errors))


# ---------------------------------------------------------------------------- writes

INDEXES = [
    "CREATE INDEX ingredient_id IF NOT EXISTS FOR (n:Ingredient) ON (n.id)",
    "CREATE INDEX recipe_id IF NOT EXISTS FOR (n:Recipe) ON (n.id)",
    "CREATE INDEX person_id IF NOT EXISTS FOR (n:Person) ON (n.id)",
    "CREATE FULLTEXT INDEX ingredient_text IF NOT EXISTS FOR (n:Ingredient) ON EACH [n.name, n.search]",
    "CREATE FULLTEXT INDEX recipe_text IF NOT EXISTS FOR (n:Recipe) ON EACH [n.name, n.cuisine]",
]


def _edges(conn, query: str, rows: list[dict]) -> None:
    if rows:
        conn.execute(query, {"rows": rows})


def load(conn, source: Path | None = None) -> dict:
    """Wipe the store and rebuild it from YAML, in one transaction."""
    d = read_sources(source)
    conn.autocommit = False
    try:
        conn.execute("MATCH (n) DETACH DELETE n")
        _write_taxonomy(conn, d)
        _write_ingredients(conn, d)
        _write_recipes(conn, d)
        _write_household(conn, d["household"])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = True
    for stmt in INDEXES:
        try:
            conn.execute(stmt)
        except Exception:  # indexes speed things up but aren't required
            pass
    return counts(conn)


def _write_taxonomy(conn, d: dict) -> None:
    conn.execute("UNWIND $rows AS r CREATE (:Allergen {id: r.id, name: r.name, emoji: r.emoji})",
                 {"rows": d["allergens"]})
    conn.execute("UNWIND $rows AS r CREATE (:Category {id: r.id, name: r.name})",
                 {"rows": [{"id": c["id"], "name": c["name"]} for c in d["categories"]]})
    conn.execute("UNWIND $rows AS r CREATE (:Diet {id: r.id, name: r.name, emoji: r.emoji})",
                 {"rows": [{k: x[k] for k in ("id", "name", "emoji")} for x in d["diets"]]})
    _edges(conn, """UNWIND $rows AS r
        MATCH (a:Category {id: r.a}), (b:Category {id: r.b}) CREATE (a)-[:IS_A]->(b)""",
           [{"a": c["id"], "b": p} for c in d["categories"] for p in c.get("is", [])])
    _edges(conn, """UNWIND $rows AS r
        MATCH (a:Category {id: r.a}), (b:Allergen {id: r.b}) CREATE (a)-[:CONTAINS]->(b)""",
           [{"a": c["id"], "b": x} for c in d["categories"] for x in c.get("contains", [])])
    allergens = {a["id"] for a in d["allergens"]}
    avoid = [{"d": x["id"], "t": t} for x in d["diets"] for t in x["avoids"]]
    _edges(conn, """UNWIND $rows AS r
        MATCH (d:Diet {id: r.d}), (t:Allergen {id: r.t}) CREATE (d)-[:AVOIDS]->(t)""",
           [r for r in avoid if r["t"] in allergens])
    _edges(conn, """UNWIND $rows AS r
        MATCH (d:Diet {id: r.d}), (t:Category {id: r.t}) CREATE (d)-[:AVOIDS]->(t)""",
           [r for r in avoid if r["t"] not in allergens])


def _write_ingredients(conn, d: dict) -> None:
    conn.execute("""UNWIND $rows AS r
        CREATE (:Ingredient {id: r.id, name: r.name, emoji: r.emoji, staple: r.staple,
                             aliases: r.aliases, search: r.search})""",
                 {"rows": [{
                     "id": i["id"], "name": i["name"], "emoji": i.get("emoji", "•"),
                     "staple": bool(i.get("staple", False)), "aliases": i.get("aliases", []),
                     "search": " ".join([i["name"], *i.get("aliases", [])]),
                 } for i in d["ingredients"]]})
    _edges(conn, """UNWIND $rows AS r
        MATCH (i:Ingredient {id: r.i}), (c:Category {id: r.c}) CREATE (i)-[:IS_A]->(c)""",
           [{"i": i["id"], "c": i["is"]} for i in d["ingredients"]])
    _edges(conn, """UNWIND $rows AS r
        MATCH (i:Ingredient {id: r.i}), (m:Ingredient {id: r.m}) CREATE (i)-[:MADE_WITH]->(m)""",
           [{"i": i["id"], "m": m} for i in d["ingredients"] for m in i.get("made_with", [])])
    _edges(conn, """UNWIND $rows AS r
        MATCH (i:Ingredient {id: r.i}), (a:Allergen {id: r.a}) CREATE (i)-[:CONTAINS]->(a)""",
           [{"i": i["id"], "a": a} for i in d["ingredients"] for a in i.get("contains", [])])
    _edges(conn, """UNWIND $rows AS r
        MATCH (a:Ingredient {id: r.f}), (b:Ingredient {id: r.t})
        CREATE (a)-[:SWAP_FOR {note: r.note, only_in: r.only_in}]->(b)""",
           [{"f": s["from"], "t": s["to"], "note": s.get("note", ""), "only_in": s.get("only_in", [])}
            for s in d["swaps"]])


def _write_recipes(conn, d: dict) -> None:
    conn.execute("""UNWIND $rows AS r
        CREATE (:Recipe {id: r.id, name: r.name, emoji: r.emoji, cuisine: r.cuisine, minutes: r.minutes,
                         serves: r.serves, tags: r.tags, steps: r.steps})""",
                 {"rows": [{k: r.get(k) for k in ("id", "name", "emoji", "cuisine", "minutes", "serves",
                                                  "tags", "steps")} for r in d["recipes"]]})
    conn.execute("""UNWIND $rows AS name CREATE (:Cuisine {id: name, name: name})""",
                 {"rows": sorted({r["cuisine"] for r in d["recipes"]})})
    _edges(conn, """UNWIND $rows AS r
        MATCH (x:Recipe {id: r.r}), (c:Cuisine {id: r.c}) CREATE (x)-[:FROM]->(c)""",
           [{"r": r["id"], "c": r["cuisine"]} for r in d["recipes"]])
    uses = []
    for r in d["recipes"]:
        uses += [{"r": r["id"], "i": i, "qty": str(q), "opt": False} for i, q in r["uses"].items()]
        uses += [{"r": r["id"], "i": i, "qty": str(q), "opt": True} for i, q in (r.get("optional") or {}).items()]
    _edges(conn, """UNWIND $rows AS r
        MATCH (x:Recipe {id: r.r}), (i:Ingredient {id: r.i})
        CREATE (x)-[:USES {qty: r.qty, optional: r.opt}]->(i)""", uses)


def _write_household(conn, hh: dict) -> None:
    conn.execute("CREATE (:Kitchen {id: 'home', name: 'My kitchen'})")
    for p in hh["people"]:
        write_person(conn, p)
    _edges(conn, """UNWIND $rows AS id
        MATCH (k:Kitchen {id: 'home'}), (i:Ingredient {id: id})
        CREATE (k)-[:STOCKS {use_soon: false}]->(i)""", hh["kitchen"])


def write_person(conn, p: dict) -> None:
    """Create a person and their rules (call inside a transaction)."""
    conn.execute("CREATE (:Person {id: $id, name: $name, emoji: $emoji, guest: $guest})",
                 {"id": p["id"], "name": p["name"], "emoji": p.get("emoji", "🙂"),
                  "guest": bool(p.get("guest", False))})
    _edges(conn, """UNWIND $rows AS r MATCH (p:Person {id: r.p}), (d:Diet {id: r.x})
        CREATE (p)-[:FOLLOWS]->(d)""", [{"p": p["id"], "x": x} for x in p.get("follows", [])])
    _edges(conn, """UNWIND $rows AS r MATCH (p:Person {id: r.p}), (a:Allergen {id: r.x})
        CREATE (p)-[:ALLERGIC_TO]->(a)""", [{"p": p["id"], "x": x} for x in p.get("allergic_to", [])])
    _edges(conn, """UNWIND $rows AS r MATCH (p:Person {id: r.p}), (i:Ingredient {id: r.x})
        CREATE (p)-[:DISLIKES]->(i)""", [{"p": p["id"], "x": x} for x in p.get("dislikes", [])])


def counts(conn) -> dict:
    nodes = db.rows(conn, "MATCH (n) RETURN labels(n)[0] AS label, count(*) AS n ORDER BY label")
    rels = db.rows(conn, "MATCH ()-[r]->() RETURN type(r) AS type, count(*) AS n ORDER BY type")
    return {"nodes": {r["label"]: r["n"] for r in nodes}, "relationships": {r["type"]: r["n"] for r in rels}}
