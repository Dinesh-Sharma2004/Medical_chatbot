# Ubuntu operations

Install Docker Engine, Buildx and the Compose plugin for your Ubuntu version using Docker's [Ubuntu installation instructions](https://docs.docker.com/engine/install/ubuntu/). Use Linux containers. Place Docker's persistent volumes on the intended EBS filesystem, enable EBS encryption, and verify the mount after reboot. Keep TLS and secrets outside the image.

For initial capacity planning, budget approximately 6 GB of RAM on the host with one worker, then measure your model and scanned-page workload. This is a planning allowance, not a benchmark. Monitoring, additional workers, large scans and optional rerankers need extra capacity. For an approximately 20 GB volume, the examples limit source PDFs globally to 4 GiB, indexes to 4 GiB, and preserve 2 GiB physical headroom. Space is also needed for images, model downloads, SQL, Redis AOF, temporary staging and the operating system. Adjust allowances to the actual available filesystem.

Copy .env.production.example to .env on a new host. Configure random independent URL-safe secrets, the provider allowlist, HTTPS ingress and volume backups. Start and inspect the stack locally on that host when deployment is authorized.

```sh
docker compose -f docker-compose.yml -f docker-compose.production.yml up -d --build
docker compose ps
docker compose logs --tail 100 api worker maintenance
docker compose exec api df -h /app/vectorstore /app/backend/data
docker system df -v
docker stats --no-stream
docker compose exec api python -m backend.maintenance audit
docker compose exec api python -m backend.maintenance dry-run
```

Audit reports missing files, mismatched manifests and FAISS counts, unknown tenant roots, legacy indexes and aged staging. Dry-run leaves files untouched. Repair is explicit and can remove aged unreferenced artifacts when the inventory is consistent and jobs are inactive. Scheduled sweeps expire indexes, recover abandoned reservations, and clean eligible temporary staging. Review audit output before running `python -m backend.maintenance repair`. Model cache contents require operator review before removal.

### Backup and restore

Use a maintenance window for a consistent database and volume backup. Stop ingress and writes, allow active jobs to complete, then stop the application processes. Leave PostgreSQL available for pg_dump. These Ubuntu examples use the local Docker project and service environment.

```sh
docker compose stop frontend api worker maintenance
docker compose exec -T postgres sh -c 'pg_dump -Fc -U "$POSTGRES_USER" "$POSTGRES_DB"' > medibot.pg.dump
docker compose exec -T redis redis-cli SAVE
docker compose stop redis postgres
```

At this point take an encrypted snapshot of the filesystem(s) containing **all** project named volumes. Keep the snapshot and database dump together with the Compose configuration and a separately protected copy of the environment secrets. Record the project name and UTC time. Restart with `docker compose up -d`. Never copy an actively modified FAISS generation and database independently as a consistent backup.

For full recovery, restore the matched snapshot to an isolated host or disk, attach the same volume names and configuration, then start PostgreSQL and Redis. For a logical database recovery into a fresh PostgreSQL volume, after restoring the matching app and index volumes, use:

```sh
docker compose up -d postgres redis
docker compose exec -T postgres sh -c 'pg_restore --exit-on-error --no-owner -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < medibot.pg.dump
docker compose up -d
docker compose exec api python -m backend.maintenance audit
```

Verify readiness, sign in, download a retained PDF and re-index a synthetic test document. Absolute expiry timestamps survive restoration. Old indexes can expire immediately. Rehearse restores separately before relying on backups.

`docker compose down` retains volumes. `docker compose down --volumes` permanently removes this project's named volumes. Do not use the latter as a routine restart.
