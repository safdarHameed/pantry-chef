# Using the Pantry Chef graph from any MCP agent

The repo ships a `.mcp.json` that starts Relate's own MCP server on the committed store,
read-only:

```json
{ "command": "relate", "args": ["serve", "--mcp", "stdio", "--database", "./data/pantry.rl", "--read-only"] }
```

Install the Relate CLI (`brew install relatedb/tap/relate`), open this folder in any MCP-compatible client, and the agent gets three tools: `get_schema`, `read_cypher` and
`write_cypher` (writes are refused in read-only mode).

## Prompt to paste

> You can query a Relate graph of recipes, ingredients, allergens, diets and a household.
> Call `get_schema` first. Ingredients link to what they're made with through
> `(:Ingredient)-[:MADE_WITH]->(:Ingredient)`, to categories through `-[:IS_A]->`
> (a tree), and categories or ingredients link to allergens through `-[:CONTAINS]->`.
> People `-[:FOLLOWS]->(:Diet)-[:AVOIDS]->(Category|Allergen)`,
> `-[:ALLERGIC_TO]->(:Allergen)` and `-[:DISLIKES]->(:Ingredient)`.
> Use quantified paths like `-[:MADE_WITH]->{0,4}` to find hidden ingredients.
> Question: which dishes can Aisha and Sam both eat tonight, and what would you swap?

## Queries the agent typically writes

Hidden allergens in one recipe:

```cypher
MATCH path = (r:Recipe {id: 'pad_thai'})-[:USES]->(i)-[:MADE_WITH]->{0,4}()-[:IS_A]->{0,4}()-[:CONTAINS]->(a:Allergen)
RETURN i.name AS ingredient, [n IN nodes(path) | n.name] AS path, a.name AS allergen
```

Everything one person can't eat, with the reason:

```cypher
MATCH (p:Person {id: 'aisha'})-[:FOLLOWS]->(:Diet)-[:AVOIDS]->(t)
MATCH (i:Ingredient)-[:MADE_WITH]->{0,4}()-[:IS_A]->{0,4}(t)
RETURN DISTINCT i.name AS ingredient, t.name AS because
```

Safe swaps for an ingredient:

```cypher
MATCH (:Ingredient {id: 'egg'})-[s:SWAP_FOR]->(b)
RETURN b.name AS swap, s.note AS note, s.only_in AS only_in
```
