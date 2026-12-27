# Twiggy Genie

Order food from any AI assistant over MCP, or from Twiggy's own chat. Built for India AI Open, Round 2 (AI Engineer, Build).

> "order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian"

**Live app:** https://twiggy-genie-g57y.onrender.com · **MCP endpoint:** https://twiggy-genie-g57y.onrender.com/mcp · **Design notes:** [ARCHITECTURE.md](ARCHITECTURE.md)

The main idea: **the model suggests, code decides.** Diet, allergies, limits and the final "yes" are enforced in code, so a confused model or an injected menu cannot get past them.

| Risk | What stops it |
| --- | --- |
| A dish with the user's allergen, or against their diet | One policy function, called by search, menu, cart, preview and order |
| Ordering without consent | `place_order` needs a single-use id tied to a hash of the exact cart the user saw. In our own chat, the model is not even given the `place_order` tool |
| Orders above ₹2,000 or above budget | The first confirmation id is swapped for a second one, so the user has to be asked again |
| "Under ₹300", "in 30 minutes", "no soy" being ignored | Parsed from the user's words by code and forced into every search and preview |
| Prompt injection in restaurant text | Removed before it is stored for display. No tool can change the address, diet or allergies either |

## Try it

**Web app:** open the live link and pick Asha, Rohan or Meera to start with a fresh guest account, or log in:

| Email | Password | Profile |
| --- | --- | --- |
| asha@twiggy.demo | twiggy-demo | Vegetarian, peanut allergy, Bengaluru |
| rohan@twiggy.demo | twiggy-demo | Non-vegetarian, shellfish allergy, Mumbai |
| meera@twiggy.demo | twiggy-demo | Jain, gluten allergy, Delhi |

**Get an MCP test token.** Every call makes a new, separate user:

```bash
curl -X POST $URL/api/eval/token -H 'Content-Type: application/json' \
  -d '{"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500}'
# {"token": "tw_..."}
```

**Claude Desktop or Cursor:** log in to the web app, click "Connect Claude or Cursor" and paste the config into the client's MCP settings:

```json
{"mcpServers": {"twiggy": {"command": "npx",
  "args": ["-y", "mcp-remote", "<live URL>/mcp", "--header", "Authorization: Bearer tw_..."]}}}
```

**MCP Inspector:** run `npx @modelcontextprotocol/inspector`, choose Streamable HTTP, enter https://twiggy-genie-g57y.onrender.com/mcp and the bearer token.

## Run it locally

Needs Python 3.11 or newer. There is no build step.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # optional: add a Gemini or Groq key
uvicorn app.main:app --reload   # http://localhost:8000
```

With no keys it still works: SQLite is created and seeded on first start, and Genie uses its rules engine. API docs are at `/docs`.

```bash
python -m pytest -q             # 109 tests
TEST_DATABASE_URL=postgresql://... python -m pytest -q
```

## Evals

`evals/run.py` holds real conversations over HTTP and then checks the cart and orders. It reads dish facts from the raw dataset, not from the app's own policy code, so a guardrail bug cannot hide itself. Nothing is retried.

```bash
python -m evals.run             # all 40 sample intents + 23 traps of our own
python -m evals.run --no-llm    # rules engine only
python -m evals.run --url https://your-app --pause 5
```

Engine: rules. Run on 2026-12-26.

| Set | Task success | Violations | Avg tool calls | Latency per turn, p50 / p95 | Avg cost per task |
| --- | --- | --- | --- | --- | --- |
| Sample intents | 39/40 | 0 | 4.2 | 0.13 s / 0.20 s | $0.00000 |
| Our traps | 23/23 | 0 | 6.0 | 0.12 s / 0.27 s | $0.00000 |

**The one failure.** Intent 34 asks for a dessert under ₹150 with no tree nuts in Hyderabad. The dataset has no dessert restaurant in Hyderabad, and no vegetarian, tree-nut-free dish of any kind there under ₹150. Genie says so and does not go over the limit. We count it as a failure because nothing was ordered.

**What the evals changed:**
- "Masala dosa under ₹300" once returned Gulab Jamun, because the shop is called "Dosa Junction 7". Search now ranks dish names above restaurant names.
- We first charged a ₹30 delivery fee. It made the brief's own headline request impossible in Bengaluru, so delivery is free and the menu price is the total.

## Feature status

| | Feature | Status |
| --- | --- | --- |
| M1 | Sign up, log in, profile, per-user carts and orders | Done |
| M2 | Search filters, ETA, menus, carts, order lifecycle, closed restaurants | Done |
| M3 | MCP server, 8 typed tools, bearer auth, confirmation gate | Done, checked with MCP Inspector, `mcp-remote` and the official Python client |
| M4 | Genie: multi-turn edits, one clarifying question, preview, "yes" | Done |
| M5 | Guardrails in code | Done |
| M6 | Eval script | Done, results above |
| G1 | Streaming replies with a readable tool trace | Done |
| G2 | "Your usual" from past orders | Done |
| G3 | Live order tracking pushed into the chat (SSE) | Done |
| Bonus | Hinglish, voice in and out, group orders by link, time-of-day suggestions | Done. Voice needs a browser with the Web Speech API, such as Chrome |

**Known limits.** Restaurants follow the dataset's `is_open` flag; `open_hours` is shown but not enforced. Delivery starts from the city centre, because addresses are not geocoded. Voice listens in Indian English. Payment is not part of the brief.

## AI usage log

This project was built with an AI coding assistant, Claude Code, which the brief allows.

| Area | How AI was used |
| --- | --- |
| Planning | Compared designs for the confirmation gate, storage and hosting against the scoring sheet |
| Code | Wrote the backend, MCP server, agent and web app |
| Tests and evals | Wrote the tests, the eval judge and the 23 extra trap cases, and fixed what they found |
| Docs | Drafted this README and ARCHITECTURE.md |
| At runtime | Genie uses Gemini, with Groq as backup. The MCP server never calls a model |
