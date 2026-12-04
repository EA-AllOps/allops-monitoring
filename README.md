# allops-monitoring

# Monitor EC2 instances with Prometheus, Node Exporter, and Grafana

This guide sets up host-level monitoring on Amazon Linux 2023 without Docker:

- **Node Exporter** runs on every EC2 instance whose CPU, memory, disk, and network metrics you want.
- **Prometheus** scrapes Node Exporter and stores the metrics.
- **Grafana** queries Prometheus and displays dashboards.

Run Prometheus and Grafana on one monitoring EC2 instance. In this guide, that machine is called the **monitoring instance**; the machines running Node Exporter are **monitored instances**. The monitoring instance can also be a monitored instance if you install Node Exporter on it.

> **Security:** Node Exporter and Prometheus are not configured for authenticated public access here. Do not expose TCP ports 9100, 9090, or 3000 to the public internet. This guide binds Prometheus and Grafana to the monitoring instance's loopback interface and uses AWS Systems Manager (SSM) port forwarding for browser access.

## 1. Prerequisites and network setup

1. Use Amazon Linux 2023 EC2 instances in the same VPC, with routing that allows the monitoring instance to reach each monitored instance.
2. Attach an instance profile with `AmazonSSMManagedInstanceCore` to the monitoring instance. It must be a Systems Manager managed node and have network access to Systems Manager endpoints. The computer initiating the tunnel needs AWS CLI, the Session Manager plugin, and permission to start SSM sessions.
3. In each **monitored instance's security group**, allow inbound TCP port **9100** with the **monitoring instance's security group** as the source. Do not use `0.0.0.0/0`.
4. Do not add public inbound security-group rules for ports **3000**, **9090**, or **9100**. SSM port forwarding does not require public inbound rules for these ports.
5. Record the private IP address of each instance you plan to scrape.

## 2. Install Node Exporter on every monitored instance

Run the following on **each instance whose host metrics you want**. Amazon Linux 2023's enabled repositories may not contain a `prometheus-node-exporter` package, so this installs the official prebuilt release binary.

This example pins Node Exporter `1.9.1` for reproducibility. Review and update the version deliberately when upgrading.

```bash
set -eu

VERSION=1.9.1
case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64) ARCH=arm64 ;;
  *) echo "Unsupported CPU architecture: $(uname -m)" >&2; exit 1 ;;
esac

cd /tmp
ARCHIVE="node_exporter-${VERSION}.linux-${ARCH}.tar.gz"
curl -fLO "https://github.com/prometheus/node_exporter/releases/download/v${VERSION}/${ARCHIVE}"
curl -fLO "https://github.com/prometheus/node_exporter/releases/download/v${VERSION}/sha256sums.txt"
grep "${ARCHIVE}" sha256sums.txt | sha256sum --check
tar -xzf "${ARCHIVE}"

sudo install -m 0755 \
  "node_exporter-${VERSION}.linux-${ARCH}/node_exporter" \
  /usr/local/bin/node_exporter

if ! id node_exporter >/dev/null 2>&1; then
  sudo useradd --system --no-create-home --shell /sbin/nologin node_exporter
fi

sudo tee /etc/systemd/system/node_exporter.service >/dev/null <<'EOF'
[Unit]
Description=Prometheus Node Exporter
After=network-online.target
Wants=network-online.target

[Service]
User=node_exporter
Group=node_exporter
Type=simple
ExecStart=/usr/local/bin/node_exporter
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now node_exporter
```

Verify the service and metrics endpoint:

```bash
sudo systemctl is-active node_exporter
curl -sS -o /dev/null -w 'HTTP %{http_code}\n' http://127.0.0.1:9100/metrics
```

Expected: `active` and `HTTP 200`.

If `curl ... | head` prints `curl: (23) Failure writing output`, that is usually because `head` exits after reading a few lines and closes the pipe. Use the HTTP-status check above instead.

## 3. Configure Prometheus scrape targets

On the **monitoring instance**, create the configuration. Replace the sample addresses with the actual private IP addresses for the instances where Node Exporter is running:

```bash
sudo mkdir -p /etc/prometheus /var/lib/prometheus

sudo tee /etc/prometheus/prometheus.yml >/dev/null <<'EOF'
global:
  scrape_interval: 15s

scrape_configs:
  - job_name: "ec2-node-exporters"
    static_configs:
      - targets:
          - "172.31.17.179:9100"
          - "REPLACE_WITH_SECOND_PRIVATE_IP:9100"
          - "REPLACE_WITH_THIRD_PRIVATE_IP:9100"
EOF
```

Edit out unused entries and replace **every** `REPLACE_WITH_...` placeholder. Example: if Node Exporter is running on the monitoring instance itself and you prefer to scrape it locally, use `127.0.0.1:9100` for that instance. The example `172.31.17.179` is only the private IP shown in the setup conversation; use the current private IP in your EC2 console.

## 4. Install Prometheus directly on the monitoring instance

This example pins Prometheus `3.5.0`, matching the version used during setup. Update the version deliberately when upgrading.

```bash
set -eu

VERSION=3.5.0
case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64) ARCH=arm64 ;;
  *) echo "Unsupported CPU architecture: $(uname -m)" >&2; exit 1 ;;
esac

cd /tmp
ARCHIVE="prometheus-${VERSION}.linux-${ARCH}.tar.gz"
curl -fLO "https://github.com/prometheus/prometheus/releases/download/v${VERSION}/${ARCHIVE}"
curl -fLO "https://github.com/prometheus/prometheus/releases/download/v${VERSION}/sha256sums.txt"
grep "${ARCHIVE}" sha256sums.txt | sha256sum --check
tar -xzf "${ARCHIVE}"
cd "prometheus-${VERSION}.linux-${ARCH}"

sudo install -m 0755 prometheus /usr/local/bin/prometheus
sudo install -m 0755 promtool /usr/local/bin/promtool

if ! id prometheus >/dev/null 2>&1; then
  sudo useradd --system --no-create-home --shell /sbin/nologin prometheus
fi

sudo chown -R prometheus:prometheus /var/lib/prometheus
sudo chown root:prometheus /etc/prometheus /etc/prometheus/prometheus.yml
sudo chmod 0750 /etc/prometheus
sudo chmod 0640 /etc/prometheus/prometheus.yml
```

The `consoles` and `console_libraries` directories included with some Prometheus archives are optional files for Prometheus's legacy console templates. They are not required for Prometheus's web UI, API, scraping, or Grafana dashboards. This setup intentionally does not copy them.

Create the systemd service. The loopback listen address keeps the Prometheus UI/API off the public network:

```bash
sudo tee /etc/systemd/system/prometheus.service >/dev/null <<'EOF'
[Unit]
Description=Prometheus
After=network-online.target
Wants=network-online.target

[Service]
User=prometheus
Group=prometheus
Type=simple
ExecStart=/usr/local/bin/prometheus \
  --config.file=/etc/prometheus/prometheus.yml \
  --storage.tsdb.path=/var/lib/prometheus \
  --storage.tsdb.retention.time=15d \
  --web.listen-address=127.0.0.1:9090
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF

sudo /usr/local/bin/promtool check config /etc/prometheus/prometheus.yml
sudo systemctl daemon-reload
sudo systemctl enable --now prometheus
```

Whenever you edit `prometheus.yml`, validate it and restart Prometheus:

```bash
sudo /usr/local/bin/promtool check config /etc/prometheus/prometheus.yml
sudo systemctl restart prometheus
```

Check service health on the monitoring instance:

```bash
sudo systemctl is-active prometheus
curl -fsS http://127.0.0.1:9090/-/ready
```

Expected: `active` and `Prometheus Server is Ready.`

## 5. Install Grafana directly on the monitoring instance

Add Grafana's RPM repository and install the package:

```bash
sudo tee /etc/yum.repos.d/grafana.repo >/dev/null <<'EOF'
[grafana]
name=Grafana
baseurl=https://rpm.grafana.com
enabled=1
repo_gpgcheck=1
gpgcheck=1
gpgkey=https://rpm.grafana.com/gpg.key
sslverify=1
EOF

sudo dnf install -y grafana
```

Configure Grafana to listen only on the monitoring instance's loopback interface, then enable and start it:

```bash
sudo mkdir -p /etc/systemd/system/grafana-server.service.d
sudo tee /etc/systemd/system/grafana-server.service.d/override.conf >/dev/null <<'EOF'
[Service]
Environment="GF_SERVER_HTTP_ADDR=0.0.0.0"
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now grafana-server
sudo systemctl restart grafana-server
sudo systemctl status grafana-server --no-pager
```

Verify:

```bash
sudo systemctl is-active grafana-server
curl -fsS http://127.0.0.1:3000/api/health
```



Open <http://<ip>:3000> in your browser.
Then open <http://localhost:9090> or <http://localhost:9090/targets>. You do not need public inbound security-group rules for ports 3000 or 9090.

## 7. Connect Grafana to Prometheus

1. Sign in at <http://localhost:3000>. On a fresh install, the initial credentials are `admin` / `admin`; Grafana prompts you to change the password.
2. Go to **Connections → Data sources → Add data source → Prometheus**.
3. Set the Prometheus server URL to:

   ```text
   http://127.0.0.1:9090
   ```

   Grafana and Prometheus run on the same EC2 host, so Grafana can reach Prometheus on the host's loopback interface.
4. Select **Save & test** and confirm Grafana reports a successful connection.

Do not use the EC2's public IP as the data source URL. Prometheus is intentionally bound to loopback and should not be made public.

## 8. Verify metrics and import a dashboard

1. In Prometheus, open **Status → Targets** or <http://localhost:9090/targets>. Wait at least one scrape interval. Every configured Node Exporter target should show **UP**.
2. In Prometheus's Graph page, query:

   ```promql
   up
   ```

   A value of `1` means the target is being scraped successfully. A value of `0` indicates a scrape failure.
3. In Grafana, go to **Explore**, select the Prometheus data source, and run `up`.
4. Import the Node Exporter Full dashboard:
   - Open **Dashboards → New → Import**.
   - Enter dashboard ID **1860** and choose **Load**.
   - Select the Prometheus data source created above.
   - Choose **Import**.

An imported dashboard is a visualization template; it will show useful panels only after Prometheus has scraped Node Exporter metrics from healthy targets.

Example PromQL queries for Grafana Explore:

CPU usage percentage:

```promql
100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))
```

Memory usage percentage:

```promql
100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)
```

## 9. Troubleshooting

### A target is DOWN

On the monitoring instance, test the target using its actual private IP:

```bash
curl -sS -o /dev/null -w 'HTTP %{http_code}\n' http://PRIVATE_IP:9100/metrics
```

If this does not return `HTTP 200`, check:

- Node Exporter is active on that monitored EC2: `sudo systemctl status node_exporter --no-pager`.
- The target IP in `/etc/prometheus/prometheus.yml` is correct and is a **private** IP.
- The monitored instance's security group allows inbound TCP 9100 from the monitoring instance's security group.
- The instances are in routable networks and any network ACLs allow the traffic.
- Prometheus configuration contains no placeholder addresses, passes `promtool check config`, and Prometheus was restarted after editing.

### Grafana has no data

- In Grafana **Data sources**, confirm the Prometheus URL is `http://127.0.0.1:9090` and **Save & test** succeeds.
- Run `up` in Grafana Explore.
- Check Prometheus **Status → Targets**; targets must be **UP**.
- Confirm Node Exporter metrics exist, for example by querying `node_cpu_seconds_total` in Prometheus.
- Check the service logs:

  ```bash
  sudo journalctl -u prometheus -n 50 --no-pager
  sudo journalctl -u grafana-server -n 50 --no-pager
  ```

### A public-IP URL does not load

This setup deliberately binds Grafana and Prometheus to `127.0.0.1`. Access them through SSM tunnels and `localhost` URLs. Do not open their ports to the internet to make the public-IP URLs work.

### Check service status

```bash
sudo systemctl status node_exporter prometheus grafana-server --no-pager
```

## 10. Operations and maintenance

- Prometheus retains local time-series data for 15 days with the service command above. Ensure the monitoring instance has enough disk; persistence is on its local filesystem.
- Keep the instance patched and plan backups if the metrics history matters. The Grafana package stores its database and dashboards under `/var/lib/grafana`.
- Pin software versions during installation and update them deliberately. Before upgrading, review release notes, back up Prometheus data and Grafana data, then validate services and targets afterward.
- Node Exporter provides host metrics; it does not collect application logs or AWS service metrics. Use a separate solution, such as CloudWatch, for those needs.


Grafana Id for nodeExporter: 1860
