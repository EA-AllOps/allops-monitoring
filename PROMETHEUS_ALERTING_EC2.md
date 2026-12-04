# Prometheus and Alertmanager Discord alerts for AllOps and EC2

This guide adds alert rules to the existing EC2 monitoring setup and sends notifications to a Discord channel:

- Prometheus evaluates AllOps application and Node Exporter alert rules.
- Alertmanager groups, routes, and sends firing/resolved alerts.
- Alertmanager sends messages using a Discord channel webhook. Grafana remains the dashboard UI; Alertmanager performs delivery.

The rule file and a non-secret Alertmanager config template are in [`prometheus-alerting/`](./prometheus-alerting). The Discord webhook URL is a secret: store it in a protected file on the monitoring EC2 and never commit or paste it into source files or chat.

## Alerts included

Application:

- AllOps scrape target down.
- AllOps p95 request latency above 1 second for 5 minutes.
- AllOps HTTP 5xx ratio above 5% for 5 minutes.

EC2:

- Node Exporter target down.
- CPU above 85% for 10 minutes.
- Available memory below 10% for 5 minutes.
- Filesystem free space below 10% for 10 minutes.

Tune thresholds to your workload after observing normal behavior. The demo app normally produces successful requests and optional 404s; it does not intentionally generate 5xx responses, so the 5xx alert will not fire unless the application returns server errors.

## Prerequisites

- Prometheus is running on the monitoring EC2 as `prometheus.service`, with config `/etc/prometheus/prometheus.yml`.
- Prometheus scrape job names match the rule labels: `allops-ec2` and `ec2-node-exporters`.
- The monitoring EC2 can make outbound HTTPS connections to Discord over TCP port `443`.
- You can create/manage a webhook in a Discord server and have permission to edit its channel integrations.

## 1. Install Alertmanager on the monitoring EC2

These commands install the pinned Alertmanager release `0.28.1` for the common EC2 architectures:

```bash
set -eu

VERSION=0.28.1
case "$(uname -m)" in
  x86_64) ARCH=amd64 ;;
  aarch64) ARCH=arm64 ;;
  *) echo "Unsupported CPU architecture: $(uname -m)" >&2; exit 1 ;;
esac

cd /tmp
ARCHIVE="alertmanager-${VERSION}.linux-${ARCH}.tar.gz"
curl -fLO "https://github.com/prometheus/alertmanager/releases/download/v${VERSION}/${ARCHIVE}"
curl -fLO "https://github.com/prometheus/alertmanager/releases/download/v${VERSION}/sha256sums.txt"
grep "${ARCHIVE}" sha256sums.txt | sha256sum --check
tar -xzf "${ARCHIVE}"
cd "alertmanager-${VERSION}.linux-${ARCH}"

sudo install -m 0755 alertmanager /usr/local/bin/alertmanager
sudo install -m 0755 amtool /usr/local/bin/amtool

if ! id alertmanager >/dev/null 2>&1; then
  sudo useradd --system --no-create-home --shell /sbin/nologin alertmanager
fi

sudo install -d -o alertmanager -g alertmanager -m 0750 \
  /etc/alertmanager /var/lib/alertmanager
```

## 2. Create and store a Discord webhook securely

1. In Discord, choose the channel for alerts, open **Edit Channel → Integrations → Webhooks**, create a webhook, and copy its URL. The exact menu labels may vary slightly by Discord client.
2. Treat the webhook URL like a password. Do not share it publicly. If it is exposed, delete/regenerate that webhook.
3. On the monitoring EC2, create a URL file readable only by Alertmanager:

   ```bash
   sudo install -o alertmanager -g alertmanager -m 0600 \
     /dev/null /etc/alertmanager/discord-webhook-url
   sudoedit /etc/alertmanager/discord-webhook-url
   ```

   Paste the webhook URL into the editor, save, and exit. Keep the file mode at `0600`; never paste the URL into chat or commit it to a repository.
4. Copy the template from the repository to the monitoring EC2. Run this **on your computer**, from the repository root (the folder containing `prometheus-alerting/`), replacing the key path and host:

   ```bash
   scp -i /path/to/your-key.pem \
     prometheus-alerting/alertmanager.yml.example \
     ec2-user@MONITORING_EC2_HOST:/tmp/alertmanager.yml
   ```

   Then run this **on the monitoring EC2** to install it with restricted permissions:

   ```bash
   sudo install -o alertmanager -g alertmanager -m 0640 \
     /tmp/alertmanager.yml /etc/alertmanager/alertmanager.yml
   ```

   `MONITORING_EC2_HOST` can be the host name or IP you use for SSH. Restrict SSH access to your trusted client IP. The template uses `webhook_url_file` to read the webhook separately; do not put the webhook URL in the YAML or repository.

The monitoring EC2 needs outbound HTTPS access to Discord (`443`) but no public inbound port for Alertmanager. Check outbound routing, network ACLs, and host firewall rules if notifications cannot be delivered.

## 3. Run Alertmanager as a systemd service

On the monitoring EC2:

```bash
sudo tee /etc/systemd/system/alertmanager.service >/dev/null <<'EOF'
[Unit]
Description=Prometheus Alertmanager
After=network-online.target
Wants=network-online.target

[Service]
User=alertmanager
Group=alertmanager
Type=simple
ExecStart=/usr/local/bin/alertmanager \
  --config.file=/etc/alertmanager/alertmanager.yml \
  --storage.path=/var/lib/alertmanager \
  --web.listen-address=127.0.0.1:9093
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF

sudo /usr/local/bin/amtool check-config /etc/alertmanager/alertmanager.yml
sudo systemctl daemon-reload
sudo systemctl enable --now alertmanager
sudo systemctl status alertmanager --no-pager
```

Alertmanager listens on loopback port `9093`; do not open it publicly. Check readiness:

```bash
curl -fsS http://127.0.0.1:9093/-/ready
```

## 4. Install Prometheus alert rules

From your **computer**, run this from the repository root (the directory containing `prometheus-alerting/`). Replace the key path and host with the SSH details you use for the monitoring EC2:

```bash
scp -i /path/to/your-key.pem \
  prometheus-alerting/allops-and-ec2.rules.yml \
  ec2-user@MONITORING_EC2_HOST:/tmp/allops-and-ec2.rules.yml
```

Then, on the **monitoring EC2**, install the uploaded file with permissions Prometheus can read:

```bash
sudo install -d -o root -g prometheus -m 0750 /etc/prometheus/rules
sudo install -o root -g prometheus -m 0640 \
  /tmp/allops-and-ec2.rules.yml \
  /etc/prometheus/rules/allops-and-ec2.rules.yml
```

If the rule file is already present at `/etc/prometheus/rules/allops-and-ec2.rules.yml`, do not use that same path as both arguments to `install`. Just set its owner and permissions:

```bash
sudo chown root:prometheus /etc/prometheus/rules/allops-and-ec2.rules.yml
sudo chmod 0640 /etc/prometheus/rules/allops-and-ec2.rules.yml
```

Add these top-level sections to `/etc/prometheus/prometheus.yml`, preserving its existing `global` and `scrape_configs`:

```yaml
rule_files:
  - "/etc/prometheus/rules/*.yml"

alerting:
  alertmanagers:
    - static_configs:
        - targets:
            - "127.0.0.1:9093"
```

For example, the file structure is:

```yaml
global:
  scrape_interval: 15s

rule_files:
  - "/etc/prometheus/rules/*.yml"

alerting:
  alertmanagers:
    - static_configs:
        - targets:
            - "127.0.0.1:9093"

scrape_configs:
  # Keep your existing ec2-node-exporters and allops-ec2 jobs here.
```

Validate both the Prometheus config and the rules, then restart services:

```bash
sudo /usr/local/bin/promtool check rules \
  /etc/prometheus/rules/allops-and-ec2.rules.yml
sudo /usr/local/bin/promtool check config /etc/prometheus/prometheus.yml
sudo systemctl restart alertmanager
sudo systemctl restart prometheus
sudo systemctl is-active alertmanager prometheus
```

Prometheus should now show alerts under **Alerts** at `http://localhost:9090/alerts` (use the existing secure access method, such as SSM port forwarding).

## 5. Test Discord delivery

The rules file currently includes a **temporary, always-firing** `PrometheusDiscordPipelineTest` rule (`expr: vector(1)`) so you can test delivery from Prometheus through Alertmanager to Discord. Install/copy the updated rules file to the monitoring EC2 as described above, then validate and restart Prometheus:

```bash
sudo /usr/local/bin/promtool check rules \
  /etc/prometheus/rules/allops-and-ec2.rules.yml
sudo systemctl restart prometheus
```

Open Prometheus **Alerts** (`http://localhost:9090/alerts` through your secure access method) and confirm `PrometheusDiscordPipelineTest` is firing. Allow Alertmanager's configured `group_wait` (30 seconds) plus delivery time, then confirm the message arrives in Discord.

**Remove the temporary test rule as soon as the notification is confirmed.** It always fires and will continue to send reminders at `repeat_interval` while present. Delete the `discord-pipeline-test` group from the rule file on your computer and on the monitoring EC2, then validate and restart Prometheus:

```bash
sudo /usr/local/bin/promtool check rules \
  /etc/prometheus/rules/allops-and-ec2.rules.yml
sudo systemctl restart prometheus
```

The alert will resolve after Prometheus reloads the rules. The manual Alertmanager API test described below is an alternative if you do not want to install an always-firing rule.

Alternatively, to test delivery without a Prometheus rule, submit a temporary alert directly to Alertmanager from the monitoring EC2:

```bash
curl -fsS -X POST \
  -H 'Content-Type: application/json' \
  --data-binary '[{
    "labels": {
      "alertname": "AllOpsDiscordApiTest",
      "severity": "warning",
      "instance": "manual-test"
    },
    "annotations": {
      "summary": "Test Discord alert delivery",
      "description": "Manual Alertmanager Discord webhook test."
    }
  }]' \
  http://127.0.0.1:9093/api/v2/alerts
```

An HTTP `200` means Alertmanager accepted the alert; `curl -fsS` prints no body on success. Allow `group_wait` and delivery time, then confirm it in Discord.

## 6. Verify and troubleshoot

### Alerts are not firing

- In Prometheus, open **Status → Targets** and verify `allops-ec2` and `ec2-node-exporters` are **UP**.
- Open **Alerts** and confirm the rules loaded. Run:

  ```bash
  sudo journalctl -u prometheus -n 100 --no-pager
  ```

- The high-CPU, memory, disk, latency, and 5xx rules have `for` durations and need thresholds to remain exceeded for the configured time.
- The AllOps demo generates 200s and optional 404s, not 5xx. That alert requires actual server-error responses.

### Alerts fire but no Discord message arrives

Check Alertmanager logs and config:

```bash
sudo journalctl -u alertmanager -n 100 --no-pager
sudo /usr/local/bin/amtool check-config /etc/alertmanager/alertmanager.yml
sudo ls -l /etc/alertmanager/discord-webhook-url
```

Verify:

- The webhook URL file contains the current Discord webhook URL and is readable by the `alertmanager` user.
- The webhook is still present in Discord and points to the intended channel.
- Outbound TCP port `443` is allowed from the monitoring EC2.
- Alertmanager logs do not report HTTP `401`, `403`, `404`, `429`, or connection/TLS failures.

### Test a rule without waiting for a real incident

On the monitoring EC2, temporarily add a test rule to the rule file:

```yaml
      - alert: AlertPipelineTest
        expr: vector(1)
        for: 0s
        labels:
          severity: warning
        annotations:
          summary: "Temporary alert pipeline test"
          description: "Remove this test rule after confirming notification."
```

Validate and restart Prometheus, confirm the Discord message arrives, then remove the test rule, validate again, and restart Prometheus. Do not leave a permanently firing test alert configured.

## Security and operations

- Restrict the monitoring EC2's public security-group rules; do not expose Prometheus `9090` or Alertmanager `9093` publicly. Use your existing protected Grafana access method.
- Keep the Discord webhook URL in the protected file with mode `0600`; never commit it, put it directly in Alertmanager YAML, or print it in logs.
- Alertmanager needs outbound HTTPS access to Discord; it does not need public inbound access.
- Notification grouping and repetition are configured in `alertmanager.yml`: alerts are grouped for 30 seconds, grouped again every 5 minutes as needed, and repeated every 4 hours while firing.
- Tune thresholds and notification intervals based on your service's expected behavior to avoid noisy alerts.
