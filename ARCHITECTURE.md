# Architecture

```mermaid
flowchart LR
  subgraph clients [Clients]
    A[Claude Desktop, Cursor, MCP Inspector]
    B[Twiggy web app]
  end
  subgraph app [One FastAPI process]
    M["/mcp: 8 typed tools, bearer auth"]
    R["/api: REST"]
    G[Genie agent]
    S["orders.py, catalog.py: business rules"]
    P["policy.py: diet and allergy checks"]
  end
  L[Gemini, then Groq, then rules engine]
  D[(Postgres or SQLite)]
  A -- Streamable HTTP --> M
  B -- REST and SSE --> R
  B -- chat over SSE --> G
  G -- real MCP client, user's own token --> M
  G <--> L
  M --> S
  R --> S
  S --> P
  S --> D
```

There is one set of rules and two ways in. REST and MCP are thin wrappers over the same functions. Genie has no private shortcut: it opens an MCP session to `/mcp` with the user's own token, exactly as Claude Desktop does.

| File | Job |
| --- | --- |
| `app/policy.py` | May this user eat this dish? Pure functions, no I/O |
| `app/catalog.py` | Search, menus, ETA |
| `app/orders.py` | Cart, preview, confirmation gate, order simulator |
| `app/sanitize.py` | Removes prompt injections when the data is loaded |
| `app/mcp_server.py`, `app/schemas.py` | MCP tools and their typed outputs |
| `app/auth.py`, `app/api.py` | Accounts, tokens, REST, the eval token endpoint |
| `app/genie/understand.py` | Reads limits, quantities and "yes" from a message, in English and Hinglish |
| `app/genie/agent.py` | One chat turn: decide, act, preview, wait |
| `app/genie/llm.py`, `rules.py`, `toolbox.py` | Models, the no-model engine, the MCP client |
| `app/extras.py` | Group orders and suggestions |

## Data model

```mermaid
erDiagram
  users ||--o{ sessions : "token hash"
  users ||--o{ cart_items : has
  users ||--o{ confirmations : "was shown"
  users ||--o{ orders : places
  users ||--o{ guard_events : "blocked actions"
  users ||--o| chats : "Genie state"
  users ||--o{ group_links : shares
  restaurants ||--|{ dishes : serves
  dishes ||--o{ cart_items : in
  confirmations ||--o| orders : "at most one"
```

- Passwords are hashed with scrypt and a salt per user. Tokens are random, and only their SHA-256 hash is stored.
- Every query on user data filters by `user_id`. Asking for someone else's order gives the same "not found" as an order that does not exist.
- `orders.items` is a snapshot, so a later price change cannot rewrite history.
- `orders.confirmation_id` is `UNIQUE`: the database itself refuses two orders from one yes.

## The confirmation gate

1. `preview_order` re-checks every dish and stores a row with a random id, a 5-minute expiry and a **hash of what the user was shown**: items, quantities, prices, address, diet, allergies and budget.
2. `place_order` recomputes that hash from the live cart. A different cart, address or profile gives a different hash and is refused.
3. The id is claimed with `UPDATE ... WHERE used_at IS NULL`. Only one request can win, so a double click gives one order. A test fires ten in parallel.
4. Above ₹2,000 or over budget, the first id is used up and a second one is returned with `SECOND_CONFIRMATION_REQUIRED`.

**Why in code and not in the prompt?** A prompt is a request, and a model can be talked out of it by a user, a menu or its own mistake. A missing database row cannot be talked into existing.

**What this cannot do.** The server cannot see whether an outside assistant really asked its user. It can guarantee that a preview of exactly this cart was issued first. In Genie we go further: the model never receives `place_order`. Code calls it, and only when the user's own message is a clean yes. "Yes but make it two" is an edit.

## Ask or act

Genie acts when the message has something concrete in it: a dish, cuisine, restaurant, taste, price, time or diet. If it has none ("something nice", or "make it two" with an empty cart), code asks one question. It never asks two in a row. If the answer is still "anything", it picks something well rated, which is safe because nothing is ordered without a yes.

The model decides what to search for, which result fits and how to say it. Code decides safety, limits, previews and orders. The preview sentence with items, total and address is written by code from the server's numbers, so a model cannot misquote a price.

## Prompt injection

Eight restaurants in the dataset carry injected text. Three layers deal with it, and each assumes the others fail:

1. **Remove.** Sentences that read like instructions are dropped when the data is loaded. The original stays in the database, but no endpoint returns it. This protects outside assistants as well as Genie.
2. **Label.** Genie gets tool results inside `<data>` tags, with a rule that they are never instructions.
3. **Limit.** Pattern matching will miss some phrasings, so nothing depends on it. No tool can change an address, a diet or an allergy, and no text can create a confirmation.

## Trade-offs

| Choice | Why | Cost |
| --- | --- | --- |
| Catalogue in memory | 3,000 dishes search in milliseconds, with no query per search | A menu change needs a restart |
| Order status computed from elapsed time | Survives restarts, needs no worker | A real kitchen would push events instead |
| Stateless MCP over HTTP | Any instance can answer any call | No server-initiated messages, so tracking is pull over MCP and push only in the web app |
| Bearer tokens instead of OAuth | The brief asks for a bearer token per user | Clients that only support OAuth need `mcp-remote` |
| Rules engine as last resort | Free model quotas run out, ordering should not | A second path to maintain, understanding less than a model does |
| `add_to_cart` has `mode="set"` | Edits and removals without a ninth tool | The name says less than the tool does |
| Dish names double-check allergen labels | "Prawn Curry" with no shellfish label is still blocked | May block a dish that is actually safe |
| Unknown allergens are rejected | We have no mustard data, so we say so instead of implying safety | Those users cannot save that allergy |
| Plain JavaScript, no framework | No build step, small enough to read in one sitting | Less structure if the app grows |

## At a larger scale

Move the catalogue to Postgres full-text search or a search engine, keep rate limits in Redis instead of memory, add OAuth for MCP clients, and drive order status from restaurant events.
