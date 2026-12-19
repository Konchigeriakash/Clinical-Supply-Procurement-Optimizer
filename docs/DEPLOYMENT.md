# Local deployment

Use Docker Compose v2:

```bash
docker compose up --build --wait
```

Open http://127.0.0.1:8000. The port is published only on loopback. The API listens inside the container, without an externally published network interface. The runtime volume persists SQLite, generated orders, edited dataset copies and logs. Stop the container with `docker compose down`. Removing volumes deletes its local data.

The Docker image installs runtime dependencies constrained by requirements.lock. Python 3.11–3.13 are verified by CI.

## Manual environment

```bash
python -m venv .venv
# Activate the environment for your shell.
python -m pip install -r requirements.lock
python -m pip install --no-deps --no-build-isolation -e .
python -m cocytus.api --host 127.0.0.1 --port 8000
```

For optional Excel/PDF ingestion, install the verified dependencies:

```bash
python -m pip install -c requirements.lock -r requirements-ingestion.lock
python -m pip install --no-deps --no-build-isolation -e ".[ingestion]"
```

The optional copilot defaults to disabled. For a manual server, set `COCYTUS_COPILOT_ENABLED=1` before starting it. Without an API key it uses a deterministic mock. To try the mock in Docker, stop the default container and run `docker compose run --rm --service-ports -e COCYTUS_COPILOT_ENABLED=1 cocytus`. The optional live LLM SDK requires separate credentials and manual installation of `.[llm]` in the Python environment. The offline demo has no API-key dependency. Do not expose the local API publicly: there is deliberately no account authentication. No cloud deployment or live demo URL is provided.

## Health and jobs

GET `/health` checks liveness; GET `/ready` checks database and worker readiness. POST `/api/run` returns 202 and the UI polls the persistent job until completion. Interrupted running jobs are marked failed on restart; queued work stays available.

## Existing runtime data

Back up the SQLite file before upgrading. Existing historical receipts without expiry remain in the history and are excluded from usable stock. Enter actual expiry and a positive integer quantity for each new receipt; over-receipt tolerance is zero. Dataset/month caps initialize from the canonical dataset policy, independently of the scenario input. Old plans without verified solver status should be rebuilt before approval.

SQLite is the durable approval source. CSV/PDF files are regenerable; GET downloads render in memory and the CLI can write exports explicitly. The application does not transmit orders.
