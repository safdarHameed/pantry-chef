"""The Ask Chef agent (offline mode) and the HTTP API."""

import pytest
from fastapi.testclient import TestClient

from pantry_chef import agent, household


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("PANTRY_CHEF_OFFLINE", "1")


def people_count(conn):
    return len(household.people(conn))


def test_what_if_guest_is_never_saved(conn):
    n = people_count(conn)
    turn = agent.ask(conn, "My friend is vegan and allergic to sesame, what can we cook?", ["me"])
    assert turn.guest
    assert people_count(conn) == n          # the guest lived only inside a rolled-back transaction


def test_agent_finds_dishes_with_trace(conn):
    turn = agent.ask(conn, "Something quick with spinach", ["me"]).to_dict()
    assert turn["reply"]
    assert turn["trace"] and turn["trace"][0]["tool"] == "find_dishes"


def test_agent_explains_what_is_inside(conn):
    turn = agent.ask(conn, "What's in pesto?", ["me"]).to_dict()
    assert "pine nuts" in turn["reply"].lower()


def test_agent_suggests_swaps(conn):
    turn = agent.ask(conn, "What can I use instead of eggs?", ["me"]).to_dict()
    assert any(t["tool"] == "find_swaps" for t in turn["trace"])


def test_agent_safety_check_names_the_person(conn):
    turn = agent.ask(conn, "Is the pad thai safe for Aisha?", ["me"]).to_dict()
    assert "Aisha" in turn["reply"]


def test_run_cypher_cannot_change_the_graph(conn):
    tools = agent.Tools(conn, ["me"])
    tools.run_cypher("MATCH (p:Person) DETACH DELETE p")
    assert people_count(conn) > 0


@pytest.fixture()
def client(store_path, monkeypatch):
    monkeypatch.setenv("PANTRY_CHEF_DB", str(store_path))
    from pantry_chef.api import app
    with TestClient(app) as c:
        yield c


def test_api_end_to_end(client):
    b = client.get("/api/bootstrap").json()
    assert b["people"] and b["ingredients"] and b["graph"]["nodes"]["Recipe"] > 0

    plan = client.post("/api/plan", json={"eaters": ["me", "aisha"], "max_minutes": 999}).json()
    assert set(plan["counts"]) == {"ready", "almost", "shop", "blocked"}

    d = client.get("/api/recipes/spaghetti_pesto", params={"eaters": "me,aisha"}).json()
    assert d["name"] and d["checks"]
    assert client.get("/api/recipes/nope").status_code == 404

    assert client.get("/api/ingredients/soy_sauce").json()["made_with"]
    assert client.post("/api/chat", json={"message": "what can I cook?", "eaters": ["me"]}).json()["reply"]
    assert client.get("/api/insights").json()["hidden_recipes"] > 0

    q = client.post("/api/cypher", json={"statement": "MATCH (r:Recipe) RETURN count(r) AS n"}).json()
    assert q["rows"][0]["n"] > 0
    assert "error" in client.post("/api/cypher", json={"statement": "NOT CYPHER"}).json()


def test_api_rejects_bad_people(client):
    r = client.post("/api/people", json={"name": "X", "follows": ["not-a-diet"]})
    assert r.status_code in (400, 422)
    assert client.delete("/api/people/me").status_code == 400


def test_index_page_is_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Pantry Chef" in r.text
    assert client.get("/static/app.js").status_code == 200


@pytest.mark.parametrize("question, expected", [
    ("does granola have nuts?", "**Yes.**"),
    ("does the miso soup have fish?", "Bonito flakes"),
    ("do refried beans have pork?", "Lard"),
    ("does butter chicken contain nuts?", "Cashews"),
    ("does chana masala contain gluten?", "**No.**"),
    ("is honey vegan?", "**No.**"),
    ("is hummus vegan?", "**Yes.**"),
    ("is miso soup vegetarian?", "Not as written"),
])
def test_agent_answers_yes_no_questions_from_the_graph(conn, question, expected):
    assert expected in agent.ask(conn, question, ["me"]).reply


def test_agent_understands_first_person_and_greetings(conn):
    assert agent.ask(conn, "I'm lactose intolerant, what can I make?", ["me"]).reply.startswith("For you")
    assert "Hi!" in agent.ask(conn, "hello", ["me"]).reply


def test_agent_knows_who_it_is_and_admits_what_it_cannot_answer(conn):
    assert "I'm **Chef**" in agent.ask(conn, "who are you?", ["me"]).reply
    assert "Here's what I can do" in agent.ask(conn, "what can you do?", ["me"]).reply
    off_topic = agent.ask(conn, "what is the weather like?", ["me"])
    assert "not sure" in off_topic.reply and not off_topic.cards
