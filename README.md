# Semantic catalog search

Product search for your shop that understands meaning, prices, colours and typing mistakes.

![A search for a waterproof jacket under $100 and not black, with the filters it understood and the reason for each result](docs/images/main.png)

## What it does

For shops whose search box only finds exact words. You upload your products as a CSV file and search them in plain words,
on the page or from your own shop through the API.

- Understands prices ("under $100", "between 20 and 50", "around 30"), ratings, "in stock", colours, brands and
  exclusions ("not wool or down"). Each one is shown as a filter that can be removed.
- Finds products by meaning, so "keep coffee hot" finds a vacuum flask.
- Corrects typing mistakes and says so, with a link to search the original spelling.
- When nothing has the colour or brand you asked for, it leaves that filter out and says so. Price limits always stay.
- Gives the reason for each result: matching words, thesaurus entry, or closeness in meaning.
- Lets you mark results as right or wrong, and measures search with those marks.
- Lists what people searched for, with the searches that found nothing first.

![The quality report compares plain keywords, the rules and the full search on labelled searches](docs/images/quality.png)

## How it works

```
CSV file ─► job: read, check, split into words ─► products and word index ─► job: embeddings, in batches
                                                                                    │
search ─► prices, colours, brands, exclusions ─► filters                            ▼
      └─► words, corrected ─► keywords + thesaurus + closeness in meaning ─► one score ─► results with reasons
```

The API process answers from words, filters and the thesaurus at once. It never loads the embedding model. The first time
somebody searches a text, a job in the worker embeds it, and the answer says `"meaning": "pending"`. A repeated search a
moment later also finds products by meaning. The page repeats it for you.

A new file replaces the catalog only when it was read completely. Until then the old one stays in use.

The thesaurus is a small English file: `src/products/semantic_catalog_search/data/concepts.json`. Adapt it to your shop.

## Where AI is used, and how it is checked

- **Embeddings** (`BAAI/bge-small-en-v1.5`) run on your own server. No text leaves it for this. A product that has none of
  the searched words must pass a fixed closeness limit, otherwise it is not shown.
- **Claude** can read a search before it runs. This is off unless somebody ticks the box or calls `POST /readings`. Code
  checks the answer: colours and brands must exist in the catalog, prices must be numbers written in the search, and
  related words must occur in some product. What fails is dropped and shown.
- Everything else, such as filters, spelling and ranking, is plain code.

Without a key for Claude, search works as before, and the page says why the reading failed.

## How good it is

Measured on 24 December 2026 with the 64 invented products and 24 labelled searches that come with the product:

```sh
curl -X POST http://127.0.0.1:8000/api/v1/semantic-catalog-search/catalog/sample -H "Authorization: Bearer $KEY"
# when GET /catalog says "embedded": 64
curl -X POST http://127.0.0.1:8000/api/v1/semantic-catalog-search/quality/report -H "Authorization: Bearer $KEY"
curl http://127.0.0.1:8000/api/v1/semantic-catalog-search/quality -H "Authorization: Bearer $KEY"
```

| Average of 24 searches | nDCG@10 | MRR | Recall@10 | No results |
|---|---|---|---|---|
| Plain keywords | 0.767 | 0.799 | 0.785 | 8% |
| Rules, no meaning | 0.929 | 0.958 | 0.903 | 0% |
| Full search | 0.970 | 1.000 | 0.944 | 0% |

For the 12 searches that were not used to tune the thesaurus, nDCG@10 is 0.799, 0.923 and 0.960.

The same author wrote the products, the searches and the labels, and 64 products are few. These numbers show that the parts
work together. They do not tell how search does on your catalog: label your own searches and make a report. The reading by
Claude was tested with prepared answers only, not with a live model.

## Try it with the API

Create a key on the account page.

```sh
curl -X POST http://127.0.0.1:8000/api/v1/semantic-catalog-search/catalog/sample -H "Authorization: Bearer $KEY"
```

```json
{"products": 0, "importing": true, "import_error": null, "embedded": 0, "embedding": false, …}
```

```sh
curl -G http://127.0.0.1:8000/api/v1/semantic-catalog-search/search -H "Authorization: Bearer $KEY" \
  --data-urlencode 'q=waterproof jacket under $100, not black' --data-urlencode limit=1
```

```json
{"meaning": "used", "filters": {"price_max": "100", "exclude": ["black"], …}, "total": 3,
 "results": [{"product": {"id": "P15", "title": "Packable Rain Jacket", "color": "blue", "price": "85", …},
              "score": 2.0, "matched": ["waterproof", "jacket"], "similarity": 0.83}], …}
```

Your own file: `-F file=@products.csv` to `POST /catalog`, with the columns `id` and `title`.

## Limits

- UTF-8 CSV with commas, up to 5 MB. The number of products depends on the plan: 500 in the free one, 20,000 in the
  largest. With long descriptions, 5 MB are reached earlier. One error in a row refuses the whole file.
- One catalog for each organization. A file always replaces all products.
- Filters, thesaurus, word endings and embeddings are made for English. Other languages with spaces between words are
  found by exact words, and by meaning only roughly. In languages without spaces, such as Japanese, a search can show
  unrelated products.
- A search has at most 200 characters, and shows at most 100 results.
- Numbers after "under" or "over" count as a price, unless a known unit such as kg, lbs or years follows. "Under 20
  pounds" is read as a price.
- "Not wool or down" excludes both. "Not wool and down" excludes only wool.
- A brand that is also a normal word, such as "Next", becomes a filter when the word appears in a search.
- Products without a price are left out when the search has a price limit. The currency is not known or converted.
- The embedding model reads only the start of a very long description.
- A catalog with thousands of products needs some minutes until all can be found by meaning. In a large catalog, a search
  with typing mistakes can take a second or more.
- Every search counts against the request limit of the plan. A busy shop should keep frequent answers for a while.

## Data and privacy

- Stored: the products, their words and embeddings, labels with the email address of the person who set them, and the
  last quality report. The uploaded file is deleted when it was read.
- Searches are stored as text with a count and the last time, without the person: the last 5,000 different ones. A
  shopper can type personal data into a search box, so treat the list with care.
- Everybody in your organization sees all of this.
- Anthropic receives data only when a reading is requested: the search text and up to 200 colours, brands and categories
  each. Products are not sent.
- Deleting the catalog also deletes labels, searches, readings and reports. Copies stay in the backups until those expire.


## Run it on your computer

Needs [uv](https://docs.astral.sh/uv/) and Docker or Podman.

```sh
uv sync
deploy/dev.sh up                                                        # database, Redis, migrations
uv run uvicorn --factory entrypoints.api:create --port 8000 --reload    # http://127.0.0.1:8000
uv run platform-worker                                                  # in a second terminal
```

Sign up on the page. Without a mail server, the link to confirm your address is printed in the worker's log.
Everything except the AI features works without a key. To switch them on, set `ANTHROPIC_API_KEY` for the worker.

## Put it online

```sh
deploy/setup.sh                 # asks for domain, email and AI settings; creates passwords
deploy/deploy.sh --monitoring   # builds, backs up, migrates and starts everything with HTTPS
```

One server with 2 CPUs and 4 GB memory is enough to start. [docs/OPERATIONS.md](docs/OPERATIONS.md) covers the first
deployment, updates and undoing them, backups and restore, and what to do when something is wrong.

## What it comes with

| Part | What it does |
|---|---|
| Accounts | Sign-up, email confirmation, password reset, teams with roles, API keys, history |
| Separate customers | Every query names the customer, and Postgres row-level security enforces it again |
| AI spending limits | Per customer and for the whole service, reserved before each call |
| Background jobs | A queue in Postgres, saved together with the change that needs it |
| Monitoring | Grafana dashboard, Prometheus, and warnings by email: errors, speed, jobs, AI cost, database, disk, backups |
| Backups | Every day, checked when they are made, with a tested restore script |
| Build | GitHub checks lint, types and all tests against real Postgres and Redis, then publishes the image |

## Code

```
src/
  products/semantic_catalog_search/
    domain/             rules and calculations, without any framework
    application/        use cases, and the interfaces they need
    infrastructure/     Postgres and other outside systems
    api/  web/          HTTP routes, pages
  foundation/           accounts, limits, jobs, AI access, in the same layers
  entrypoints/          API server, worker, operator's commands
migrations/  deploy/  tests/  docs/
```

- [API](docs/API.md): every route. A running service describes each field at `/docs`.
- [Architecture](docs/ARCHITECTURE.md): how the parts work together, and why.

```sh
uv run ruff check . && uv run mypy && uv run pytest -q -n 4    # needs deploy/dev.sh up
```

## Not included

- Payments. Plans exist and are enforced; an operator sets them with `platform-admin set-plan`.
- Terms of service and a privacy policy. You need both before you take customers. Customers' texts are sent to
  Anthropic for the AI features, so name it as a processor of their data.
- Two-factor sign-in, single sign-on, and running on more than one server without changes to `compose.yaml`.

This repository is generated from a larger one that shares the foundation between products.
