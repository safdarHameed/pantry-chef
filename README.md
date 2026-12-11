# Pantry Chef

Cook for everyone at the table with what you already have. A Relate graph knows what every ingredient is *made of*, so nobody gets served something they can't eat.

![Pantry Chef](docs/cook.png)

## Use case

You're cooking for friends: one is vegetarian with a nut allergy, one is vegan, one is gluten-free. Recipe apps check the words in the ingredient list, but the danger is often *inside* an ingredient:

- **Pesto** is made with pine nuts (tree nut) and parmesan (animal rennet).
- **Soy sauce** is made with wheat (gluten).
- **Butter chicken** sauce is thickened with cashews.

Pantry Chef keeps all of this in a graph and checks every dish for every person. You pick who's eating and what's in your kitchen, and it:

1. **Sorts recipes** into *ready to cook*, *1–2 items away*, *needs shopping* and *can't serve*.
2. **Swaps instead of throwing dishes away**, such as nut-free pesto or gluten-free pasta. Swaps have to suit the dish.
3. **Shows why**, as a path: `Pesto → made with → Pine nuts → is a → Tree nut → Aisha is allergic`.
4. **Answers questions** through *Ask Chef*: "does butter chicken contain nuts?" or "is miso soup vegetarian?"

On the demo household, a filter that only reads ingredient names would **serve 20 unsafe dishes** and wrongly reject 5 safe ones. 33 of the 58 recipes hide an allergen inside another ingredient.

| Why a dish is safe | Ask Chef | Graph vs. keyword filter |
|---|---|---|
| ![why](docs/why-path.png) | ![ask chef](docs/ask-chef.png) | ![comparison](docs/graph-vs-keywords.png) |

## How it uses Relate

**Mode: single file** (`data/pantry.rl`)

**Why this mode:** the whole app is the graph. One committed file means you clone the repo and get the exact data the app runs on, with no server to start and nothing to import. The web app, the CLI, the tests and Relate's MCP server all open the same file, and changes you make in the app (guests, pantry) are saved back to it.

**What the graph models** (286 nodes, 878 relationships):

```
(:Recipe)-[:USES]->(:Ingredient)-[:MADE_WITH]->(:Ingredient)    pesto → pine nuts
(:Ingredient)-[:IS_A]->(:Category)-[:IS_A]->(:Category)         chicken → poultry → meat
(:Category|:Ingredient)-[:CONTAINS]->(:Allergen)                tree nut → tree-nut allergen
(:Diet)-[:AVOIDS]->(:Category|:Allergen)                        vegan → animal products
(:Person)-[:FOLLOWS]->(:Diet), -[:ALLERGIC_TO]->(:Allergen), -[:DISLIKES]->(:Ingredient)
(:Ingredient)-[:SWAP_FOR {note, only_in}]->(:Ingredient)
(:Kitchen)-[:STOCKS {use_soon}]->(:Ingredient)
```

The safety check is **one Cypher query** for the whole table (`src/pantry_chef/safety.py`). It follows *made with* links, then the category tree, to anything a person avoids, at any depth, and returns the path as the explanation:

```cypher
MATCH path = (i:Ingredient)-[:MADE_WITH]->{0,4}()-[:IS_A]->{0,4}()-[:CONTAINS]->{0,1}(t)
```

What-if questions ("my friend is vegan and allergic to sesame") add the guest inside a Relate transaction that is **always rolled back**, so nothing is saved.

**Ask Chef** works with no API key: it reads common cooking questions and answers with graph tools, listing every lookup under the reply. If `ANTHROPIC_API_KEY` is set, it uses Claude with the same tools for free-form questions. `.mcp.json` also exposes the store to any MCP agent through `relate serve --mcp` (see `prompts/mcp-agent.md`).

## Setup and run

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs Python 3.12 and every dependency for you.

```bash
git clone https://github.com/safdarHameed/pantry-chef.git
cd pantry-chef
uv run pantry-chef serve
```

Open **http://127.0.0.1:8000**. No API key or account is needed.

Try it:
1. Tap **Aisha**, **Lena** and **Sam** to seat them. The menu updates instantly.
2. Open **Spaghetti al Pesto** to see who can eat it and why.
3. Click **✨ Ask Chef** and ask *"does butter chicken contain nuts?"*
4. Open **How it works** to see the comparison and a live Cypher console.

From the terminal:

```bash
uv run pantry-chef cook --for me,aisha,sam --minutes 30
uv run pantry-chef check spaghetti_pesto --for aisha,sam
uv run pantry-chef ask "is miso soup vegetarian?"
uv run pytest                        # 35 tests
```

## Where the data lives

| Path | What it is |
|---|---|
| `data/pantry.rl` | The Relate store: one file, committed. |
| `data/source/*.yaml` | Readable source data: 58 recipes, 165 ingredients, 83 swaps, allergens, diets and the household. |
| `src/pantry_chef/` | Python backend: `safety.py` (graph safety query), `planner.py` (matching and swaps), `agent.py` (Ask Chef), `api.py` (web server). |
| `src/pantry_chef/web/` | The web app (plain HTML, CSS and JS; no build step). |

- **Reset the demo data:** click **Reset demo data** on the *How it works* page, or stop the app and run `uv run pantry-chef load`.
- **One writer at a time:** while the app is running, the terminal commands can't open the store.

Recipes and ingredient data were written for this project. Always check real product labels for allergies.

## License

MIT
