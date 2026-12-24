# Architecture

```
              internet
                 │ HTTPS
              Caddy ── certificates, size limit, retries during updates
                 │
   ┌─────────────┴─────────────┐        ┌──────────────────────────┐
   │ API (N processes)         │        │ Worker (N slots)         │
   │ accounts, product, pages  │        │ slow work, AI, email     │──► Claude, SMTP
   └──────┬─────────────┬──────┘        └────────────┬─────────────┘
          │             │                            │
        Redis        Postgres + pgvector ◄───────────┘
     rate limits     all data, job queue, AI budgets

   Prometheus ─► Alertmanager ─► email        Grafana ─► dashboard
```

## Layers

| Layer | Holds | May import |
|---|---|---|
| `domain` | Rules and calculations | Python, Pydantic |
| `application` | Use cases, and interfaces for what they need | `domain` |
| `infrastructure` | Postgres, Redis, Claude, SMTP | `application`, `domain` |
| `api` | HTTP routes and shapes | `application`, `domain` |

`src/products/semantic_catalog_search/module.py` and `src/foundation/services.py` connect the parts.
`tests/unit/test_architecture.py` fails when an import breaks these rules.

## Decisions

**Search answers before meaning is ready.** Embedding a text needs a model of its own that takes memory and time. API
processes stay small and quick, the worker embeds, and the answer says when a second search will find more.

**Three signals, one score.** Exact words, thesaurus and meaning each get a share of the score, measured against the best
product for that signal. Words alone miss synonyms, and meaning alone ignores product codes and exact names.

**A price limit is never relaxed.** Showing a red jacket to somebody who asked for blue is useful when the page says so.
Showing a more expensive one breaks what they asked for.

**A colour filter includes its shades.** "Blue" also fits "Navy Blue" and "blue/white". A strict comparison would hide
products that the shopper wants to see.

**Customers are separated twice.** Every query names the organization, and Postgres row-level security
enforces it again. The service connects as `app`, which cannot bypass the policies. A query that forgets
the organization returns no rows. Account tables are outside the policies, because sign-in has
to look a user up before the organization is known.

**The job queue is a Postgres table.** A change and the job that follows from it are saved in one transaction, so
a crash cannot lose one of them. Workers take jobs with `SKIP LOCKED` and hold them for ten minutes. A job can run
twice after a crash, so handlers must be safe to repeat: work carries a run number, and only the current run can
save a result.

**AI money is reserved before it is spent.** Each call reserves its highest possible cost against the
customer's plan and against a limit for the whole service, then settles at the real cost. Parallel calls
cannot pass a limit together. A call that was cut off counts at its reserved cost.

**Vector search is exact, inside one customer.** Plans limit passages per customer, so a scan is fast. An
approximate index shared by all customers could miss a small customer's passages.

**Cookies for people, keys for programs.** Sessions are random tokens in an HttpOnly cookie, stored only
as hashes, and writes must come from our own pages. API keys act as members and cannot manage the account.
