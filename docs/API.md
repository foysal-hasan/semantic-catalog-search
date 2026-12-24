# API of Semantic catalog search

Create a key on the account page and send it as `Authorization: Bearer <key>`. Errors have a `code` and a `message` that can be shown to people. A running service describes every field at `/docs`.

| Status | Meaning |
|---|---|
| 202 | Accepted; the result follows in the background |
| 401, 403 | Not signed in, or not allowed |
| 402 | A limit of the plan is reached |
| 404 | Not found, also for things of other customers |
| 409 | Somebody else changed it first |
| 422 | The input cannot be used; the message says why |
| 429 | Too many requests; `Retry-After` says how long to wait |

## Semantic catalog search

| Route | What it does |
|---|---|
| `GET /api/v1/semantic-catalog-search/catalog` | How many products there are, whether a file is being read, and how far search by meaning is. |
| `POST /api/v1/semantic-catalog-search/catalog` | A UTF-8 CSV file with `id` and `title`, and optional `description`, `category`, `brand`, `color`, `price`, `rating`, `stock` and `tags`. It is read in the background: read the catalog until `importing` is false. |
| `DELETE /api/v1/semantic-catalog-search/catalog` | Removes the products, labels, search history and reports. |
| `POST /api/v1/semantic-catalog-search/catalog/sample` | Replace the catalog with invented products and labels, to try the product with. |
| `POST /api/v1/semantic-catalog-search/catalog/embeddings` | Continue preparing search by meaning after it stopped with an error. |
| `GET /api/v1/semantic-catalog-search/search` | Products for a search in plain words. Prices, ratings, colours, brands and exclusions become filters. |
| `POST /api/v1/semantic-catalog-search/readings` | Let Claude read a search. When the reading is `ready`, searches with `ai=true` use it. |
| `GET /api/v1/semantic-catalog-search/readings/{reading_id}` | One reading, with its error if Claude could not make it. |
| `PUT /api/v1/semantic-catalog-search/labels` | Say how well a product answers a search. The quality report is made from these labels. |
| `GET /api/v1/semantic-catalog-search/quality` | The last report, and the searches that people make: those without results first. |
| `POST /api/v1/semantic-catalog-search/quality/report` | Measure search with your labels. This runs in the background. |

## Sign in

| Route | What it does |
|---|---|
| `POST /api/v1/auth/register` | Create an account and an organization. Always answers the same, also when the address is known. |
| `POST /api/v1/auth/verify` | Confirm an email address with the token from the message. |
| `POST /api/v1/auth/login` | Sign in and get the session cookie. |
| `POST /api/v1/auth/logout` | End this session. |
| `POST /api/v1/auth/request-reset` | Send a link for a new password, if the account exists. |
| `POST /api/v1/auth/reset` | Choose a new password with the token from the message. Ends every session. |
| `POST /api/v1/auth/accept-invitation` | Join an organization with the token from the invitation. |

## Account

| Route | What it does |
|---|---|
| `GET /api/v1/account/me` | Who is signed in, and for which organization. |
| `GET /api/v1/account/members` | The people in your organization. |
| `POST /api/v1/account/invitations` | Invite somebody by email. Needs the admin role. |
| `DELETE /api/v1/account/members/{user_id}` | Remove somebody from your organization. Needs the admin role. |
| `GET /api/v1/account/api-keys` | Your organization's API keys, without the keys themselves. |
| `POST /api/v1/account/api-keys` | Create a key for your own programs. It is shown only once. |
| `DELETE /api/v1/account/api-keys/{key_id}` | Make a key useless at once. |
| `GET /api/v1/account/ai-usage` | AI cost of your organization this month, and its limit. |
| `GET /api/v1/account/history` | The latest 100 changes to members, keys and plan. |
| `GET /api/v1/products` | The products of this service. |
