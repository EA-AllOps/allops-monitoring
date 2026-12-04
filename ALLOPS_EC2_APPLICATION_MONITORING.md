# Monitor the AllOps application with Prometheus and Grafana

This guide adds **application-level monitoring** to the existing EC2 Prometheus and Grafana setup. It deploys the small Python demo [`allops_app.py`](./allops_app.py) on an application EC2 and teaches Prometheus to scrape its metrics.

For the simplest practice setup, run the app on the same EC2 as Prometheus and Grafana by following [ALLOPS_EC2_APPLICATION_MONITORING.md](./ALLOPS_EC2_APPLICATION_MONITORING.md).

For the EKS deployment variant while keeping Prometheus and Grafana on EC2, see [ALLOPS_EKS_APPLICATION_MONITORING.md](./ALLOPS_EKS_APPLICATION_MONITORING.md).

The demo exposes:

- `GET /`, `GET /health`, and `GET /work` on port `8080`.
- Prometheus metrics on port `8000/metrics`.
- Request totals labeled by method, route, and HTTP status.
- Request duration histogram, processed-job counter, and jobs-in-progress gauge.

This is a learning example, not a production application framework. The same instrumentation concepts apply to your actual application.

## Architecture

```text
Browser / test client
       |
       | app requests (local in this demo)
       v
AllOps app :8080       -- metrics :8000 --> Prometheus :9090 --> Grafana :3000
Application EC2          private only       Monitoring EC2       Browser
```

The AllOps app can run on a separate EC2 from Prometheus/Grafana. Prometheus must be able to reach the app EC2's private IP on port `8000`.

## Prerequisites

- Prometheus and Grafana are installed and running on a monitoring EC2.
- The AllOps demo file is available at `allops_app.py` on your computer.
- The application and monitoring EC2s have network routing between them (for example, in the same VPC).
- You can connect to the application EC2 to install the service.

### Security group rules

On the **application EC2 security group**, add:

| Port | Source | Purpose |
|---|---|---|
| TCP 8000 | Monitoring EC2 security group | Prometheus scrapes application metrics |

Do **not** make port `8000` public. Do not expose Prometheus port `9090` or Node Exporter port `9100` to the internet.

The demo's application HTTP server listens on `127.0.0.1:8080`, so the sample app is only reachable locally on the application EC2. This keeps the example focused on monitoring. If you later need external application traffic, put it behind an appropriately secured load balancer or reverse proxy rather than opening the demo server indiscriminately.

If Grafana is accessed directly through a public IP, restrict inbound TCP `3000` to your trusted client IP (`x.x.x.x/32`) and use HTTPS for ongoing use. Remove any security-group rule allowing all ports or all sources.

## 1. Copy the application to the application EC2

From your computer, in the directory containing `allops_app.py`, copy it to the application EC2. Replace the key path and address with your own:

```bash
scp -i /path/to/your-key.pem \
  allops_app.py \
  ec2-user@APP_EC2_PUBLIC_IP:/tmp/allops_app.py
```

SSH must be enabled for this copy method. If you use SSH, restrict inbound TCP `22` to your trusted client IP and remove that rule when no longer needed. You can instead use your established secure file-transfer method. The app file must arrive on the EC2 at `/tmp/allops_app.py` for the commands below.

## 2. Install and run AllOps as a system service

Run these commands **on the application EC2**:

```bash
sudo dnf install -y python3

if ! id allops >/dev/null 2>&1; then
  sudo useradd --system --create-home --home-dir /opt/allops \
    --shell /sbin/nologin allops
fi

sudo install -o allops -g allops -m 0644 \
  /tmp/allops_app.py /opt/allops/app.py

sudo -u allops python3 -m venv /opt/allops/venv
sudo -u allops /opt/allops/venv/bin/pip install prometheus-client
```

Create a systemd unit. The app is bound to loopback on port `8080`; the metrics server listens on the instance network interface on port `8000` so Prometheus on another EC2 can scrape it:

```bash
sudo tee /etc/systemd/system/allops.service >/dev/null <<'EOF'
[Unit]
Description=AllOps demo application
After=network-online.target
Wants=network-online.target

[Service]
User=allops
Group=allops
WorkingDirectory=/opt/allops
Environment=ALLOPS_APP_ADDR=127.0.0.1
Environment=ALLOPS_APP_PORT=8080
Environment=ALLOPS_METRICS_ADDR=0.0.0.0
Environment=ALLOPS_METRICS_PORT=8000
ExecStart=/opt/allops/venv/bin/python /opt/allops/app.py
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now allops
sudo systemctl status allops --no-pager
```

The `0.0.0.0` listener makes metrics reachable on the EC2 network interface; it is **not** a reason to expose port `8000` publicly. The security-group source restriction is essential.

Verify locally on the application EC2:

```bash
curl -fsS http://127.0.0.1:8080/health
curl -fsS http://127.0.0.1:8080/work
curl -fsS http://127.0.0.1:8000/metrics | grep '^allops_'
```

Expected: `/health` says `ok`, `/work` says `AllOps job completed`, and the metrics endpoint lists names beginning with `allops_`.

Generate a little demo traffic for dashboards:

```bash
for i in {1..20}; do
  curl -fsS http://127.0.0.1:8080/work >/dev/null
done
```

For a 404 sample, run `curl -i http://127.0.0.1:8080/not-a-route`. The demo records that under route label `not_found`, status `404`.

## 3. Add AllOps to Prometheus

On the **monitoring EC2**, edit `/etc/prometheus/prometheus.yml`. Keep your existing Node Exporter scrape job, and add the `allops` job under `scrape_configs`. Replace `APP_PRIVATE_IP` with the application's actual private IP:

```yaml
global:
  scrape_interval: 15s

scrape_configs:
  - job_name: "ec2-node-exporters"
    static_configs:
      - targets:
          - "NODE_EXPORTER_PRIVATE_IP_1:9100"
          - "NODE_EXPORTER_PRIVATE_IP_2:9100"

  - job_name: "allops"
    static_configs:
      - targets:
          - "APP_PRIVATE_IP:8000"
```

Do not leave the example placeholders in the real configuration. If Node Exporter runs on more or fewer instances, update that job to match.

Validate and restart Prometheus:

```bash
sudo /usr/local/bin/promtool check config /etc/prometheus/prometheus.yml
sudo systemctl restart prometheus
sudo systemctl is-active prometheus
```

From the monitoring EC2, test that the app's metrics endpoint is reachable. Replace the address with the application's private IP:

```bash
curl -fsS http://APP_PRIVATE_IP:8000/metrics | grep '^allops_'
```

If this fails, check the app service and the application EC2 security group. Port `8000` must allow traffic from the monitoring EC2's security group.

## 4. Verify the scrape in Prometheus

Open the Prometheus UI using the access method configured for your monitoring server. If using SSM port forwarding, the URL is <http://localhost:9090>.

1. Open **Status → Targets** (or `/targets`).
2. Find the `allops` job and confirm its target is **UP**.
3. Run this query in the Prometheus query page:

   ```promql
   up{job="allops"}
   ```

   A result of `1` means Prometheus is scraping the application metrics endpoint successfully.
4. Confirm application metrics exist:

   ```promql
   allops_http_requests_total
   ```

## 5. Build an application dashboard in Grafana

Open Grafana through your configured secure access method. Its Prometheus data source should already be configured and pass **Save & test**. For Grafana and Prometheus on the same host, the Prometheus URL is `http://127.0.0.1:9090`.

Create a dashboard with **Dashboards → New → New dashboard → Add visualization**. Select the Prometheus data source and add panels with these PromQL queries:

### Request rate by route

```promql
sum by (route) (rate(allops_http_requests_total[5m]))
```

### Request rate by HTTP status

```promql
sum by (status) (rate(allops_http_requests_total[5m]))
```

### 95th-percentile request duration by route

```promql
histogram_quantile(
  0.95,
  sum by (le, route) (
    rate(allops_http_request_duration_seconds_bucket[5m])
  )
)
```

The duration result is in seconds; configure the Grafana panel unit as **seconds (s)**.

### Completed demo jobs per second

```promql
rate(allops_jobs_processed_total[5m])
```

### Jobs currently in progress

```promql
allops_jobs_in_progress
```

### Application scrape health

```promql
up{job="allops"}
```

Save the dashboard with a name such as **AllOps Application Metrics**. After sending requests to `/work`, allow at least one scrape interval for new samples to appear.

## 6. What these metrics mean

- **Counter** (`allops_http_requests_total`, `allops_jobs_processed_total`): monotonically increasing totals. Use `rate(...[5m])` to graph per-second rates.
- **Histogram** (`allops_http_request_duration_seconds`): request duration buckets and summary series, which allow latency quantiles to be calculated across instances.
- **Gauge** (`allops_jobs_in_progress`): a current value that can go up or down.
- **Prometheus `up`**: scrape health, not application business health. The demo's `/health` endpoint is not currently configured as a Prometheus probe; `up{job="allops"} == 1` confirms that the metrics endpoint is scrapeable.

The demo limits its route label to `/`, `/health`, `/work`, or `not_found`. Avoid using raw URLs, user IDs, request IDs, or other unbounded values as Prometheus labels; high label cardinality can consume substantial memory and storage.

## Troubleshooting

### AllOps service is not active

On the application EC2:

```bash
sudo systemctl status allops --no-pager
sudo journalctl -u allops -n 50 --no-pager
```

Check that `/opt/allops/venv/bin/python` exists, `prometheus-client` installed successfully in that virtual environment, and `/opt/allops/app.py` is present.

### Metrics work locally but Prometheus target is DOWN

On the monitoring EC2:

```bash
curl -v http://APP_PRIVATE_IP:8000/metrics
```

Check the target uses the application's **private IP** and port `8000`, the app's metrics listener is configured as `0.0.0.0:8000`, the EC2s can route to each other, and the application security group permits inbound TCP `8000` from the monitoring EC2's security group. Do not solve this by opening the metrics port to the internet.

### Target is UP but dashboard panels are empty

- Generate requests to `/work` on the application EC2.
- Check that `allops_http_requests_total` returns data in Prometheus.
- Check Grafana uses the correct Prometheus data source and time range.
- Wait at least one scrape interval; rate queries need enough samples in their range.
- Confirm panel queries use the exact metric names shown by `/metrics`.

### AllOps runs on the monitoring EC2 itself

Set `ALLOPS_METRICS_ADDR=127.0.0.1` in `/etc/systemd/system/allops.service` instead of `0.0.0.0`, then run:

```bash
sudo systemctl daemon-reload
sudo systemctl restart allops
```

Use `127.0.0.1:8000` as the Prometheus target. No security-group rule for port `8000` is needed for local scraping.

## Production considerations

This demo is intended to teach instrumentation and scraping. Before adapting it for production, consider:

- Run the app behind a production-ready server and load balancer; do not rely on Python's simple demo HTTP server for production traffic.
- Keep the metrics endpoint private to Prometheus and use network restrictions or authentication where required by your environment.
- Add application-specific error, dependency, and business metrics with bounded labels.
- Add alert rules and notification routing for meaningful SLOs; a dashboard alone does not alert operators.
- Manage dependency versions, upgrades, logs, backups, and service deployment using your normal release process.
