# how we use Docker, nginx and the API

if you're about to change `docker-compose.yml`, the nginx config or `api/main.py`, read the relevant
section first, since a few of the settings could look odd until you know what they're for.

the whole setup:

```
browser -> nginx (port 80) -> api (FastAPI, port 8001) -> db (PostgreSQL + PostGIS, port 5432)
```

nginx also hands the browser the React app, so it's the only thing anyone outside the machine ever
talks to.

## Docker

### why we use it

we wanted the same setup on our laptops and on the VM, without anyone installing Postgres, PostGIS,
Python or Node by hand. with Compose, the VM only needs Docker and Git, and
`docker compose up --build -d` gives you the whole stack. it also makes it easy to throw the
database away and start clean (`docker compose down -v`), which you'd do a lot while the schema is
still changing.

### the three containers

`docker-compose.yml` defines three services. Compose puts them on a private network where they can
reach each other by service name, which is why the API connects to a host called `db` and nginx
forwards to a host called `api`.

**db** runs the `postgis/postgis:17-3.5` image, which is plain Postgres 17 with PostGIS already
installed. the data lives in a named volume, `pgdata`, so it survives restarts and rebuilds. it's
only deleted if you pass `-v` to `docker compose down`.

`db/schema.sql` and `db/seed.sql` are mounted into `/docker-entrypoint-initdb.d/` as `01_schema.sql`
and `02_seed.sql`. the Postgres image runs whatever is in that folder, in name order, but only the
first time it starts with an empty volume. that's how the table and the 127 survey reports get
there. it also means editing either file does nothing to a database that already exists; you have to
`down -v` and start again.

the healthcheck runs `pg_isready -h 127.0.0.1`. during first-time setup, Postgres starts a temporary
server that only accepts connections over a local socket while it runs the init scripts. without
`-h`, `pg_isready` checks that socket, passes, and Compose starts the API while the real server
isn't accepting TCP connections yet. the API then fails to connect on its first start. checking over
TCP, the same way the API connects, avoids that.

the database doesn't publish any ports. only the API can reach it. if you want a SQL shell, run:

```bash
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

**api** is built from `api/Dockerfile`: `python:3.13-slim`, install `requirements.txt`, copy in
`main.py`, run uvicorn on port 8001. a few details:

- dependencies are pinned. `requirements.in` lists what we actually use and `requirements.txt` is
  generated from it with pip-tools (`pip-compile`), so a rebuild months from now installs the same
  versions. if you add a package, add it to `requirements.in` and regenerate.
- it gets `DATABASE_URL` from Compose, built from the values in `.env`. the password should be
  letters and numbers only because it goes straight into a URL, and characters like `@`, `/` or `:`
  would break it.

the API's port is published as `127.0.0.1:8001:8001`, not `8001:8001`. that binds it to localhost
only, so other machines can't hit the API directly and skip nginx. it's still published because
`npm run dev` needs it (more on that below), and because it's handy to `curl localhost:8001` when
you want to rule nginx out while debugging.

**nginx** is built from `nginx/Dockerfile`, which has two stages. the first uses
`node:22.16.0-alpine` to run `npm ci` and `npm run build` on `frontend/`. the second starts from
`nginx:1.30.6-alpine` and copies in only the built files from `dist/` plus our config template.
Node, `node_modules` and the frontend source never make it into the final image, which keeps it
small. since this build needs both `frontend/` and `nginx/`, its build context is the repo root
rather than the `nginx/` folder.

### settings shared by all three

- `restart: unless-stopped` brings containers back if they crash, and after a reboot as long as
  Docker itself starts at boot (`sudo systemctl enable docker` on the VM). a container stopped on
  purpose stays stopped.
- the `x-logging` block at the top of the compose file caps each container's logs at three 10 MB
  files. Docker's default is to keep logs forever, which would fill the disk.

### .dockerignore

the root `.dockerignore` keeps `.env`, `.git`, `node_modules`, build output and the raw survey data
out of the build context. that matters most for the nginx image, which is built from the repo root:
without it, Docker would send all of that to the builder on every build, and `.env` could end up
inside an image layer. `api/.dockerignore` does the same for the API's build.

### commands we actually use

```bash
docker compose up --build -d    # start everything, or rebuild after changing code
docker compose ps               # what's running and whether it's healthy
docker compose logs -f api      # follow the API's logs (or nginx, or db)
docker compose restart nginx    # pick up a config change without touching the others
docker compose down             # stop everything, data is kept
docker compose down -v          # stop everything and DELETE the database
```

## nginx

### what it's for

nginx sits in front of everything and does two jobs: it serves the built React app, and it forwards
API requests to the `api` container. the config is `nginx/default.conf.template`.

putting both behind one server means the frontend and the API share an origin (`http://localhost` or
the VM's address). the browser never sees a cross-origin request, so we don't need CORS headers in
FastAPI, and `frontend/src/api.js` can just call `/reports` with a relative path. it also gives us a
single place to add HTTPS later, instead of having to secure both the API and a separate frontend
server.

### why it's a template

the file ends in `.template` and gets copied to `/etc/nginx/templates/`. the official nginx image
runs `envsubst` on everything in that folder when the container starts and writes the result to
`/etc/nginx/conf.d/`. that's how `${SERVER_NAME}` from `.env` ends up in the config. it only
replaces variables that are actually set in the environment, so nginx's own variables like `$uri`
and `$host` are left alone.

### how a request gets routed

- `location /` serves files from `/usr/share/nginx/html`. `try_files $uri /index.html` returns
  `index.html` for any path that isn't a real file, which is the usual setup for a single-page app.
  it's sent with `Cache-Control: no-cache` so browsers check for a new version every time instead of
  holding on to an old build.
- `location /assets/` serves the JS and CSS that Vite builds. Vite puts a content hash in those
  filenames, so a changed file always gets a new name. that makes it safe to tell browsers to cache
  them for a year (`max-age=31536000, immutable`).
- `location ~ ^/(health|reports|docs|redoc|openapi\.json)` is everything the API handles, including
  FastAPI's generated docs pages. these get proxied to `http://api:8001`. **if you add a new
  top-level path to the API, add it to this regex too**, or nginx will hand back `index.html`
  instead.
- `client_max_body_size 64k`: reports are small JSON objects. this rejects anything large with `413`
  before it reaches the API. it'll need raising when photo uploads are added.

### the resolver line

```nginx
resolver 127.0.0.11 valid=10s;
set $api_upstream http://api:8001;
proxy_pass $api_upstream;
```

we don't use `proxy_pass http://api:8001;`. the problem with that is that nginx looks up `api` once
when it starts and keeps that IP forever. when you run `docker compose up --build` after changing
the API, Compose recreates the API container and it can come back with a different IP. nginx keeps
sending requests to the old one and every API call returns `502 Bad Gateway` until you restart nginx
too.

putting the address in a variable makes nginx resolve it at request time instead, using Docker's
built-in DNS server, which is always at `127.0.0.11` inside a container. `valid=10s` means it caches
the answer for 10 seconds at most. with this, rebuilding just the API is fine.

## the API

### stack

the API is a single file, `api/main.py`, using:

- **FastAPI** for routing. the big wins are request validation through Pydantic models and the docs
  it generates at `/docs` and `/redoc`, which are always in sync with the code.
- **asyncpg** to talk to Postgres. there's no ORM. the queries are short enough that plain SQL is
  easier to read, and PostGIS functions are awkward to express through most ORMs anyway.

on startup, the `lifespan` function creates a connection pool (1 to 5 connections) and closes it on
shutdown. each request borrows a connection through the `get_db` dependency and gives it back when
it's done. `init_connection` registers a codec so the `tags` column (`jsonb`) comes back as a Python
dict instead of a JSON string.

### the data

everything is in one table, `reports`, defined in `db/schema.sql`. the parts worth knowing:

- `lat` and `lon` are stored as plain numbers, and `geom` is a PostGIS point **generated** from
  them. you never write `geom` yourself; Postgres keeps it in sync. the API takes and returns
  `lat`/`lon`, and only the bounding-box query uses `geom`.
- `geom` has a GiST index, so "reports inside this box" stays fast as the table grows.
- `tags` is a `jsonb` column for anything beyond the basic fields: subtype, ground material, whether
  it's wheelchair accessible, and so on. the survey data had a lot of optional fields that didn't
  apply to every report type, and a column for each would have been mostly empty.
- survey rows keep the survey app's `global_id` in `tags`, and there's a unique index on it so the
  same survey point can't be loaded twice. this is why the API refuses `global_id` in user-submitted
  tags. rows without one aren't affected by the index.
- `osm_id` and `image_path` exist but nothing fills them in yet. they're there for linking reports
  to OpenStreetMap and for photo uploads.

### validation

most of the validation happens in the Pydantic models before any SQL runs, and failures come back as
`422` with a list of what was wrong. the rules:

- every report has to be inside the WWU bounding box (campus plus the Sehome Hill Arboretum). `BBOX`
  is defined in `api/main.py` and again in `frontend/src/constants.js` so the map can stop people
  from placing a report outside it. if you change one, change the other.
- `GET /reports` doesn't reject a box that reaches past the bbox. it trims it to the bbox instead,
  because a map zoomed out a bit will always ask for more than campus. it only returns `422` if
  nothing is left after trimming.
- some strings are valid JSON but can't be stored in Postgres (a null character, for example).
  `POST /reports` catches the resulting `DataError` and returns `422` instead of a `500`.

all queries use asyncpg's `$1, $2, ...` parameters, never string formatting with user input. the one
f-string in the SQL only inserts the fixed `COLUMNS` list.

### changing it

for frontend changes, `npm run dev` in `frontend/` gives you hot reload at `http://localhost:5173`.
`frontend/vite.config.js` proxies `/reports`, `/health`, `/docs` and `/openapi.json` to
`localhost:8001`, which plays the same role nginx does in the full stack. this is the reason the
API's port is published to localhost at all. the stack still has to be running for this to work.

### routing (on hold)

earlier versions had a `/route` endpoint that asked Unweaver, an accessibility-aware routing engine,
for a path and then looked up obstacles near it. it was turned off when we moved from Supabase to
the local PostGIS database. `unweaver_stub/` is a small Flask app that fakes Unweaver's
`/shortest_path/<profile>.json` response so the API side can be developed without a real Unweaver
instance. it isn't in `docker-compose.yml` right now. when routing comes back, both it (or real
Unweaver) and the endpoint will need adding back, along with a new path in the nginx regex.
