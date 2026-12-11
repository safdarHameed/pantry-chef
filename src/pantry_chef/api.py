"""HTTP API + the web app. Run with `uv run pantry-chef serve`."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from . import agent, db, household, insights, loader, planner, safety

WEB = Path(__file__).resolve().parent / "web"
store: db.Store | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global store
    store = db.Store()
    empty = await graph(lambda c: db.one(c, "MATCH (r:Recipe) RETURN count(r) AS n")["n"] == 0)
    if empty:
        await graph(loader.load)
    yield
    store.close()


app = FastAPI(title="Pantry Chef", lifespan=lifespan)


@app.middleware("http")
async def no_stale_pages(request, call_next):
    """Always serve the current page, script and styles together (no mixed cached versions)."""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


async def graph(fn, *args, **kwargs):
    """Run fn(conn, ...) on the Relate thread without blocking the event loop."""
    return await run_in_threadpool(store.run, fn, *args, **kwargs)


class PlanIn(BaseModel):
    eaters: list[str] = Field(default_factory=lambda: ["me"])
    max_minutes: int = 999


class KitchenItem(BaseModel):
    id: str
    use_soon: bool = False


class KitchenIn(BaseModel):
    items: list[KitchenItem]


class PersonIn(BaseModel):
    id: str | None = None
    name: str
    emoji: str = "🙂"
    guest: bool = False
    follows: list[str] = []
    allergic_to: list[str] = []
    dislikes: list[str] = []


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=500)
    eaters: list[str] = Field(default_factory=lambda: ["me"])
    max_minutes: int = 999
    history: list[dict] = []


class CypherIn(BaseModel):
    statement: str = Field(min_length=1, max_length=4000)


@app.get("/api/bootstrap")
async def bootstrap():
    def go(c):
        return {**household.catalog(c), "people": household.people(c),
                "kitchen": [{"id": k, "use_soon": v} for k, v in planner.kitchen(c).items()],
                "graph": loader.counts(c), "chat_mode": "claude" if agent.llm_available() else "offline",
                "store": str(db.db_path().relative_to(db.REPO_ROOT)) if db.db_path().is_relative_to(db.REPO_ROOT)
                else db.db_path().name}
    return await graph(go)


@app.post("/api/plan")
async def plan(body: PlanIn):
    return await graph(planner.plan, body.eaters, body.max_minutes)


@app.get("/api/recipes/{recipe_id}")
async def recipe(recipe_id: str, eaters: str = "me"):
    d = await graph(planner.recipe_detail, recipe_id, [e for e in eaters.split(",") if e])
    if not d:
        raise HTTPException(404, f"No recipe '{recipe_id}'")
    return d


@app.get("/api/ingredients/{ingredient_id}")
async def ingredient(ingredient_id: str):
    f = await graph(safety.ingredient_facts, ingredient_id)
    if not f:
        raise HTTPException(404, f"No ingredient '{ingredient_id}'")
    return f


@app.put("/api/kitchen")
async def set_kitchen(body: KitchenIn):
    return {"items": await graph(household.set_kitchen, [i.model_dump() for i in body.items])}


@app.post("/api/people")
async def save_person(body: PersonIn):
    try:
        return await graph(household.save_person, body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/people/{pid}")
async def delete_person(pid: str):
    try:
        await graph(household.delete_person, pid)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/chat")
async def chat(body: ChatIn):
    turn = await graph(agent.ask, body.message, body.eaters, body.max_minutes, body.history)
    return turn.to_dict()


@app.get("/api/insights")
async def get_insights():
    return await graph(insights.summary)


@app.post("/api/cypher")
async def cypher(body: CypherIn):
    """Read-only Cypher console: runs in a transaction that is always rolled back."""
    return await graph(lambda c: agent.Tools(c, ["me"]).run_cypher(body.statement))


@app.post("/api/reset")
async def reset():
    """Rebuild the store from data/source (undo every change made in the app)."""
    return await graph(loader.load)


app.mount("/static", StaticFiles(directory=WEB), name="static")


@app.get("/")
async def index():
    return FileResponse(WEB / "index.html")
