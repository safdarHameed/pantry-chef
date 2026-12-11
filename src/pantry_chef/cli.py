"""`pantry-chef <command>`: the same graph from the terminal."""

from __future__ import annotations

import argparse
import os
import sys

from . import agent, db, household, insights, loader, planner

COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
ICON = {"ready": "✅", "almost": "🛒", "shop": "🧺", "blocked": "⛔"}


def c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def _eaters(conn, arg: str | None) -> list[str]:
    ids = [p["id"] for p in household.people(conn)]
    if not arg:
        return ["me"]
    if arg == "all":
        return ids
    wanted = [x.strip().lower() for x in arg.split(",") if x.strip()]
    bad = [w for w in wanted if w not in ids]
    if bad:
        raise SystemExit(f"Unknown person: {', '.join(bad)}. People: {', '.join(ids)}")
    return list(dict.fromkeys(["me", *wanted]))


def cmd_serve(args) -> None:
    import uvicorn
    print(c(f"\n  🍳 Pantry Chef → http://{args.host}:{args.port}\n", "1;32"))
    uvicorn.run("pantry_chef.api:app", host=args.host, port=args.port, log_level="warning")


def cmd_load(args) -> None:
    with db.connect() as conn:
        n = loader.load(conn)
    print(f"Built {db.db_path()} from data/source/")
    print("  nodes: " + ", ".join(f"{k} {v}" for k, v in n["nodes"].items()))
    print("  relationships: " + ", ".join(f"{k} {v}" for k, v in n["relationships"].items()))


def cmd_people(args) -> None:
    with db.connect(read_only=True) as conn:
        for p in household.people(conn):
            rules = [*p["follows"], *(f"allergic: {a}" for a in p["allergic_to"]),
                     *(f"dislikes: {d}" for d in p["dislikes"])]
            print(f"  {p['emoji']}  {p['id']:<8} {', '.join(rules) or 'eats everything'}")


def cmd_cook(args) -> None:
    with db.connect(read_only=True) as conn:
        eaters = _eaters(conn, args.for_)
        p = planner.plan(conn, eaters, args.minutes)
    counts = p["counts"]
    print(c(f"\nCooking for: {', '.join(eaters)}", "1") +
          (f" · under {args.minutes} min" if args.minutes < 999 else ""))
    print(f"{counts['ready']} ready · {counts['almost']} one or two items away · "
          f"{counts['blocked']} ruled out · {p['hidden_catches']} hidden-ingredient catches\n")
    for r in [x for x in p["recipes"] if x["status"] in ("ready", "almost")][: args.limit]:
        line = f"{ICON[r['status']]} {r['emoji']} {r['name']:<28} {r['minutes']:>3} min"
        if r["to_buy"]:
            line += c("  buy: " + ", ".join(x["name"] for x in r["to_buy"]), "33")
        if r["swaps"]:
            line += c("  swap: " + "; ".join(f"{s['from']} → {s['to']}" for s in r["swaps"]), "36")
        print(line)
    if p["best_buys"]:
        b = p["best_buys"][0]
        print(c(f"\n💡 Best buy: {b['name']} unlocks {len(b['unlocks'])}: {', '.join(b['unlocks'])}", "1"))
    print()


def cmd_check(args) -> None:
    with db.connect(read_only=True) as conn:
        eaters = _eaters(conn, args.for_)
        d = planner.recipe_detail(conn, args.recipe, eaters)
    if not d:
        raise SystemExit(f"No recipe '{args.recipe}'.")
    print(c(f"\n{d['emoji']} {d['name']}", "1") + f"  ({d['status']}) · checked {d['ingredients']} ingredients "
          f"and {d['hidden_components']} hidden components\n")
    mark = {"safe": "✅", "adapted": "🔄", "unsafe": "⛔"}
    for ch in d["checks"]:
        print(f"{mark[ch['verdict']]} {ch['name']}: {ch['verdict']}")
        for n in ch["notes"]:
            print(c(f"     {n}", "2"))
    print()
    for i in d["items"]:
        extra = f" → {i['swap']['name']}" if i["swap"] else ""
        print(f"  {i['emoji']} {i['name']:<22} {i['qty']:<14} {i['status']}{extra}")
    print()


def cmd_why(args) -> None:
    with db.connect(read_only=True) as conn:
        s = insights.summary(conn)
    cmp = s["comparison"]
    print(c("\nGraph vs. keyword filter on the ingredient list (same recipes, same people)\n", "1"))
    for p in cmp["people"]:
        print(f"{p['emoji']} {p['person']} ({', '.join(p['rules'])}): keyword filter would serve "
              f"{c(str(len(p['missed'])), '1;31')} unsafe dish(es), wrongly reject {len(p['wrongly_rejected'])}")
        for m in p["missed"][:3]:
            print(c(f"     ✗ {m['recipe']}: {m['because']}", "2"))
    print(c(f"\nTotal: {cmp['missed_total']} unsafe dishes served, {cmp['wrongly_rejected_total']} safe ones "
            f"wrongly rejected, because the filter can't see what ingredients are made of.", "1"))
    print(f"{s['hidden_recipes']} of {cmp['recipes']} recipes have an allergen hidden inside another ingredient.\n")


def cmd_ask(args) -> None:
    with db.connect() as conn:  # a what-if guest is written inside a transaction and rolled back
        t = agent.ask(conn, " ".join(args.message), _eaters(conn, args.for_))
    print(f"\n{t.reply}\n")
    for step in t.trace:
        print(c(f"  ↳ {step['tool']}: {step['summary']}", "2"))
    print()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="pantry-chef", description="Cook for everyone at the table, with what you have.")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="start the web app")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(fn=cmd_serve)
    sub.add_parser("load", help="rebuild data/pantry.rl from data/source/*.yaml").set_defaults(fn=cmd_load)
    sub.add_parser("people", help="who's in the household").set_defaults(fn=cmd_people)
    s = sub.add_parser("cook", help="what can we cook?")
    s.add_argument("--for", dest="for_", help="comma-separated people, or 'all'")
    s.add_argument("--minutes", type=int, default=999)
    s.add_argument("--limit", type=int, default=12)
    s.set_defaults(fn=cmd_cook)
    s = sub.add_parser("check", help="is this dish safe for everyone? (and why)")
    s.add_argument("recipe")
    s.add_argument("--for", dest="for_")
    s.set_defaults(fn=cmd_check)
    sub.add_parser("why", help="graph vs. keyword filter, measured").set_defaults(fn=cmd_why)
    s = sub.add_parser("ask", help="ask Chef a question")
    s.add_argument("message", nargs="+")
    s.add_argument("--for", dest="for_")
    s.set_defaults(fn=cmd_ask)
    args = p.parse_args(argv)
    try:
        return args.fn(args) or 0
    except Exception as e:  # the store is single-writer: explain a lock instead of a traceback
        if "storage locked" in str(e):
            print("The Relate store is in use by another process (is `pantry-chef serve` running?).\n"
                  "Stop the web app first, or use its UI / the Explore tab while it runs.", file=sys.stderr)
            return 1
        raise
