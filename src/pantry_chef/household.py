"""The people you cook for and your kitchen, stored in the same Relate graph.

Changes are written inside Relate transactions, so a person and all of their
rules appear (or disappear) together.
"""

from __future__ import annotations

import re

from . import db, loader

PEOPLE = """
MATCH (p:Person)
RETURN p.id AS id, p.name AS name, p.emoji AS emoji, coalesce(p.guest, false) AS guest,
       COLLECT { MATCH (p)-[:FOLLOWS]->(d:Diet) RETURN d.id } AS follows,
       COLLECT { MATCH (p)-[:ALLERGIC_TO]->(a:Allergen) RETURN a.id } AS allergic_to,
       COLLECT { MATCH (p)-[:DISLIKES]->(i:Ingredient) RETURN i.id } AS dislikes
ORDER BY guest, CASE p.id WHEN 'me' THEN 0 ELSE 1 END, name
"""


def people(conn) -> list[dict]:
    return db.rows(conn, PEOPLE)


def _tx(conn, fn):
    conn.autocommit = False
    try:
        out = fn()
        conn.commit()
        return out
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = True


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "guest"


def save_person(conn, person: dict) -> dict:
    """Create or replace a person and their diets, allergies and dislikes."""
    name = (person.get("name") or "").strip()
    if not name:
        raise ValueError("A person needs a name.")
    pid = person.get("id") or _slug(name)
    if not person.get("id"):  # new person: keep ids unique
        taken = {p["id"] for p in people(conn)}
        base, n = pid, 2
        while pid in taken:
            pid, n = f"{base}-{n}", n + 1
    valid = {
        "follows": {r["id"] for r in db.rows(conn, "MATCH (d:Diet) RETURN d.id AS id")},
        "allergic_to": {r["id"] for r in db.rows(conn, "MATCH (a:Allergen) RETURN a.id AS id")},
        "dislikes": {r["id"] for r in db.rows(conn, "MATCH (i:Ingredient) RETURN i.id AS id")},
    }
    clean = {"id": pid, "name": name[:40], "emoji": person.get("emoji") or "🙂",
             "guest": bool(person.get("guest", False))}
    for key, ok in valid.items():
        bad = [x for x in person.get(key, []) if x not in ok]
        if bad:
            raise ValueError(f"Unknown {key.replace('_', ' ')}: {', '.join(bad)}")
        clean[key] = list(dict.fromkeys(person.get(key, [])))

    def write():
        conn.execute("MATCH (p:Person {id: $id}) DETACH DELETE p", {"id": pid})
        loader.write_person(conn, clean)
        return clean

    return _tx(conn, write)


def delete_person(conn, pid: str) -> None:
    if pid == "me":
        raise ValueError("You can't remove yourself.")
    _tx(conn, lambda: conn.execute("MATCH (p:Person {id: $id}) DETACH DELETE p", {"id": pid}))


def set_kitchen(conn, items: list[dict]) -> list[dict]:
    """Replace what's in the kitchen. items: [{id, use_soon}]"""
    known = {r["id"] for r in db.rows(conn, "MATCH (i:Ingredient) RETURN i.id AS id")}
    rows = [{"id": i["id"], "use_soon": bool(i.get("use_soon", False))} for i in items if i["id"] in known]

    def write():
        conn.execute("MATCH (:Kitchen {id: 'home'})-[s:STOCKS]->() DELETE s")
        conn.execute("""UNWIND $rows AS r MATCH (k:Kitchen {id: 'home'}), (i:Ingredient {id: r.id})
                        CREATE (k)-[:STOCKS {use_soon: r.use_soon}]->(i)""", {"rows": rows})
        return rows

    return _tx(conn, write)


def catalog(conn) -> dict:
    """Everything the UI needs to render pickers."""
    return {
        "ingredients": db.rows(conn, """
            MATCH (i:Ingredient)-[:IS_A]->(c:Category)
            RETURN i.id AS id, i.name AS name, i.emoji AS emoji, c.name AS category,
                   coalesce(i.staple, false) AS staple, i.aliases AS aliases,
                   COUNT { (r:Recipe)-[:USES]->(i) } AS used_in
            ORDER BY name"""),
        "diets": db.rows(conn, "MATCH (d:Diet) RETURN d.id AS id, d.name AS name, d.emoji AS emoji ORDER BY name"),
        "allergens": db.rows(conn, "MATCH (a:Allergen) RETURN a.id AS id, a.name AS name, a.emoji AS emoji ORDER BY name"),
    }
