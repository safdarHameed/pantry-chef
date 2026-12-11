"""The graph reasoning: hidden ingredients, diets, swaps and the planner."""

from pantry_chef import db, household, insights, loader, planner, safety


def test_sources_are_valid():
    loader.validate(loader.read_sources())


def test_store_has_the_whole_model(conn):
    c = loader.counts(conn)
    assert c["nodes"]["Recipe"] >= 50
    assert c["nodes"]["Ingredient"] >= 150
    for rel in ["USES", "MADE_WITH", "IS_A", "CONTAINS", "SWAP_FOR", "AVOIDS", "STOCKS"]:
        assert c["relationships"][rel] > 0, rel


def test_tree_nut_hidden_inside_pesto(conn):
    s = safety.blocked_ingredients(conn, ["aisha"])
    assert s.is_blocked("pesto")
    r = next(r for r in s.reasons("pesto") if r.kind == "allergy")
    assert r.hidden and r.culprit == "Pine nuts"
    assert r.rels[0] == "MADE_WITH"
    assert "Aisha" in r.sentence()


def test_wheat_hidden_inside_soy_sauce_for_gluten_free(conn):
    s = safety.blocked_ingredients(conn, ["sam"])
    assert s.is_blocked("soy_sauce")
    assert any(r.hidden for r in s.reasons("soy_sauce"))
    assert not s.is_blocked("rice")


def test_vegetarian_rule_follows_category_tree(conn):
    s = safety.blocked_ingredients(conn, ["aisha"])
    assert s.is_blocked("chicken")            # chicken -> poultry -> meat -> slaughter
    assert s.is_blocked("parmesan")           # parmesan -> animal rennet -> slaughter by-product
    assert not s.is_blocked("egg")            # vegetarians eat eggs
    assert not s.is_blocked("milk")


def test_vegan_blocks_dairy_and_honey_but_not_coconut_milk(conn):
    s = safety.blocked_ingredients(conn, ["lena"])
    assert s.is_blocked("milk") and s.is_blocked("honey") and s.is_blocked("egg")
    assert not s.is_blocked("coconut_milk")


def test_halal_blocks_lard_hidden_in_refried_beans(conn):
    s = safety.blocked_ingredients(conn, ["omar"])
    assert s.is_blocked("refried_beans")
    assert not s.is_blocked("chicken")


def test_person_who_eats_everything_blocks_nothing(conn):
    assert not safety.blocked_ingredients(conn, ["me"]).blocked


def test_ingredient_facts_show_made_with_tree(conn):
    f = safety.ingredient_facts(conn, "pesto")
    names = {m["name"] for m in f["made_with"]}
    assert {"Pine nuts", "Parmesan"} <= names
    assert "Tree nuts" in f["allergens"]


def test_plan_for_me_has_ready_dishes(conn):
    p = planner.plan(conn, ["me"])
    assert p["counts"]["ready"] > 0
    assert p["counts"]["blocked"] == 0
    assert sum(p["counts"].values()) == len(p["recipes"])


def test_plan_for_whole_household_rules_out_unsafe_dishes(conn):
    everyone = [p["id"] for p in household.people(conn)]
    p = planner.plan(conn, everyone)
    assert p["counts"]["blocked"] > 0
    assert p["hidden_catches"] > 0
    pesto = next(r for r in p["recipes"] if r["id"] == "spaghetti_pesto")
    # pesto is adapted with a safe swap rather than thrown away
    assert pesto["status"] != "blocked"
    assert any(s["from"] == "Pesto" for s in pesto["swaps"])


def test_time_limit_filters_recipes(conn):
    quick = planner.plan(conn, ["me"], max_minutes=15)
    assert quick["recipes"] and all(r["minutes"] <= 15 for r in quick["recipes"])


def test_swap_only_in_respects_recipe_tags(conn):
    # egg -> flax egg is only for baking; an omelette must not offer it
    d = planner.recipe_detail(conn, "omelette", ["lena"])
    egg = next(i for i in d["items"] if i["id"] == "egg")
    assert not egg["swap"] or egg["swap"]["id"] != "flax_egg"


def test_recipe_detail_gives_per_person_verdicts(conn):
    d = planner.recipe_detail(conn, "spaghetti_pesto", ["me", "aisha", "sam"])
    verdicts = {c["id"]: c["verdict"] for c in d["checks"]}
    assert verdicts["me"] == "safe"
    assert verdicts["aisha"] == "adapted"
    assert verdicts["sam"] == "adapted"
    assert d["steps"]


def test_graph_beats_keyword_filter(conn):
    s = insights.summary(conn)
    assert s["comparison"]["missed_total"] > 0
    assert s["hidden_recipes"] > 0


def test_kitchen_and_people_write_through_relate(store_path):
    conn = db.connect(store_path)
    before = planner.kitchen(conn)
    try:
        household.set_kitchen(conn, [{"id": "rice", "use_soon": True}])
        assert planner.kitchen(conn) == {"rice": True}
        saved = household.save_person(conn, {"name": "Test Guest", "emoji": "🙂", "guest": True,
                                             "follows": ["vegan"], "allergic_to": ["sesame"], "dislikes": []})
        assert safety.blocked_ingredients(conn, [saved["id"]]).is_blocked("tahini")
        household.delete_person(conn, saved["id"])
        assert saved["id"] not in {p["id"] for p in household.people(conn)}
    finally:
        household.set_kitchen(conn, [{"id": k, "use_soon": v} for k, v in before.items()])
