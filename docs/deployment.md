# Deployment

Use the [Ubuntu production guide](../ops/production-guide.md) for Linux deployment, recovery and sizing. The supported entry point is Docker Compose. The production override adds CPU-oriented memory limits. Keep the shared app-data and index volumes on a filesystem that supports OS file locking and atomic rename. The supported topology runs the API, scheduler and ingestion workers on one host.

```sh
docker compose -f docker-compose.yml -f docker-compose.production.yml config --quiet
docker compose -f docker-compose.yml -f docker-compose.production.yml up -d --build
```

Only the frontend publishes a port. Use an HTTPS reverse proxy or TLS-terminating load balancer before making it public. Restrict the instance security group to that ingress and approved management access. Monitoring is optional and remains on the private network.

```sh
docker compose --profile monitoring up -d prometheus grafana
docker compose exec prometheus wget -qO- http://localhost:9090/-/ready
docker compose exec grafana wget -qO- http://localhost:3000/api/health
```
