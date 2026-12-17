# Deployment (one VM)

`compose.prod.yaml` runs the whole durable stack on one Ubuntu VM: Caddy (HTTPS + UI) → API → Kafka → trace writer → ClickHouse, with PostgreSQL for accounts. Single broker, single node, no replication: a disk loss loses data.

Production runs this way on a Vultr VM: https://ai-agent-debugger.duckdns.org.

## VM

- Ubuntu 24.04, **4 GB RAM** (2 GB swap added by the setup script), 2 vCPU, 30 GB disk.
- Inbound ports: **22** (SSH), **80** and **443** (Caddy; 80 is needed for the Let's Encrypt challenge and redirects to 443). Nothing else is published; Kafka, ClickHouse, PostgreSQL and the API are reachable only on the compose network.
- A DNS A record for your domain pointing at the VM's public IP.

Measured idle memory (2026-11-24, Docker Desktop): Kafka ~415 MiB, ClickHouse ~110 MiB (capped at 1.2 GiB by `deploy/clickhouse/low-memory.xml`), API ~65 MiB, trace writer ~35 MiB, PostgreSQL ~22 MiB, Caddy ~14 MiB. Each service also has a `mem_limit` in `compose.prod.yaml`.

## First deploy

```bash
git clone https://github.com/gcharpe1604/ai_agent_debugger.git && cd ai_agent_debugger
sudo bash scripts/deploy/vm-setup.sh      # Docker Engine + compose plugin, swap, docker on boot; safe to re-run
# log out and back in so your user can run docker without sudo

cp .env.prod.example .env.prod
nano .env.prod
```

In `.env.prod`:

- `SITE_ADDRESS`: your domain, e.g. `debugger.example.com` (no `https://`).
- `VITE_SITE_URL`: the same domain with `https://`, e.g. `https://debugger.example.com`. It is a build argument of the web image, for the canonical link, the absolute `og:image` URL of link previews, and the sitemaps (`/sitemap.xml`, named in `/robots.txt`). Compose reads it only with `--env-file .env.prod`, which is why the commands below pass it; without it the image URL is root-relative (some previews show no image) and there is no canonical link and no sitemap.
- Replace every `CHANGE_ME`. `POSTGRES_PASSWORD` must equal the password inside `DATABASE_URL`. Generate values with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
- `ALLOW_SIGNUP=false` once your accounts exist (`scripts/create_user.py` still works).
- Leave the Kafka and ClickHouse host names (`kafka:29092`, `clickhouse`) as they are.

`.env.prod` is read by every container, so it holds no model or cloud credentials. To run the investigator on a real model, put the key in `.env.prod.secrets`, which only the `api` container reads (it is optional; without it the API starts with `INVESTIGATOR_PROVIDER=scripted`):

```bash
cp .env.prod.secrets.example .env.prod.secrets
chmod 600 .env.prod.secrets
nano .env.prod.secrets        # e.g. INVESTIGATOR_PROVIDER=anthropic and ANTHROPIC_API_KEY
```

A value set in `.env.prod.secrets` overrides the same name in `.env.prod`.

```bash
docker compose --env-file .env.prod -f compose.prod.yaml up -d --build
docker compose -f compose.prod.yaml ps        # all healthy, kafka-init "Exited (0)"
```

Open `https://<SITE_ADDRESS>`, register, and copy the API key shown once.

## Sending traces from an agent

In the agent's `.env` (for example `examples/tool_task_agent/.env`):

```
AGENT_DEBUGGER_ENDPOINT=https://<SITE_ADDRESS>/api/v1/traces
AGENT_DEBUGGER_API_KEY=<your key>
```

## Update

```bash
git pull
docker compose --env-file .env.prod -f compose.prod.yaml up -d --build
```

The API runs `alembic upgrade head` each time it starts. Data stays in the named volumes.

### Moving model keys out of `.env.prod` (one time)

Older VMs keep `ANTHROPIC_API_KEY` or `AWS_*` credentials in `.env.prod`, which every container receives. After pulling this change:

```bash
cd ~/ai_agent_debugger
cp .env.prod .env.prod.bak && chmod 600 .env.prod.bak
# move the credential lines into the secrets file
grep -E '^(ANTHROPIC_API_KEY|AWS_BEARER_TOKEN_BEDROCK|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN)=' .env.prod > .env.prod.secrets
chmod 600 .env.prod.secrets
sed -i -E '/^(ANTHROPIC_API_KEY|AWS_BEARER_TOKEN_BEDROCK|AWS_ACCESS_KEY_ID|AWS_SECRET_ACCESS_KEY|AWS_SESSION_TOKEN)=/d' .env.prod
# recreate every container so the others lose the old variables
docker compose --env-file .env.prod -f compose.prod.yaml up -d --force-recreate
# check: only api should list the names (prints names, not values)
for s in api trace-writer postgres clickhouse caddy; do echo "$s: $(docker compose -f compose.prod.yaml exec -T $s env | grep -oE '^(ANTHROPIC|AWS)_[A-Z_]*' | tr '\n' ' ')"; done
rm .env.prod.bak               # once the investigator works
```

`AWS_REGION` is not a secret and may stay in `.env.prod`. `--force-recreate` is needed because the other services' own settings did not change, so a plain `up -d` would keep them running with the old environment.

## Logs and restarts

```bash
docker compose -f compose.prod.yaml logs -f api trace-writer
docker compose -f compose.prod.yaml logs --tail 100 caddy
docker compose -f compose.prod.yaml restart trace-writer
docker stats --no-stream
```

`docker compose ... down` keeps the data; `down -v` deletes every volume (all traces, users and the TLS certificates).

## Backup

Volumes: `agent-debugger_postgres_data` (users, keys), `agent-debugger_clickhouse_data` (spans), `agent-debugger_kafka_data` (messages not yet written; 7-day retention), `agent-debugger_caddy_data` (certificates). The simplest backup is a VM disk snapshot. For PostgreSQL alone:

```bash
docker compose -f compose.prod.yaml exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > backup.sql
```

## Testing the stack locally

Set `SITE_ADDRESS=localhost`: Caddy then signs its own certificate. Clients must trust Caddy's root CA:

```bash
docker compose -f compose.prod.yaml cp caddy:/data/caddy/pki/authorities/local/root.crt ./caddy-root.crt
export SSL_CERT_FILE=$PWD/caddy-root.crt   # the SDK then verifies https://localhost
```

Browsers show a certificate warning unless that root is trusted. The HSTS header makes a browser remember https for `localhost`.
