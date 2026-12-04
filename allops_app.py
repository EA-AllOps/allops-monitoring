
"""Small AllOps demo service with Prometheus application metrics."""

import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import Counter, Gauge, Histogram, start_http_server


HTTP_REQUESTS = Counter(
    "allops_http_requests_total",
    "Total HTTP requests handled by the AllOps demo",
    ["method", "route", "status"],
)
HTTP_REQUEST_DURATION = Histogram(
    "allops_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "route"],
)
JOBS_PROCESSED = Counter(
    "allops_jobs_processed_total",
    "Total demo jobs processed by AllOps",
)
JOBS_IN_PROGRESS = Gauge(
    "allops_jobs_in_progress",
    "Number of demo jobs currently being processed",
)


class AllOpsHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        started = time.perf_counter()
        path = self.path.partition("?")[0]
        route = path if path in {"/", "/health", "/work"} else "not_found"
        status = 200

        try:
            if path == "/":
                body = b"AllOps demo service is running\n"
            elif path == "/health":
                body = b"ok\n"
            elif path == "/work":
                JOBS_IN_PROGRESS.inc()
                try:
                    time.sleep(0.1)
                    JOBS_PROCESSED.inc()
                    body = b"AllOps job completed\n"
                finally:
                    JOBS_IN_PROGRESS.dec()
            else:
                status = 404
                body = b"not found\n"

            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        finally:
            HTTP_REQUESTS.labels("GET", route, str(status)).inc()
            HTTP_REQUEST_DURATION.labels("GET", route).observe(
                time.perf_counter() - started
            )

    def log_message(self, format_string, *args):
        print("%s - %s" % (self.address_string(), format_string % args))


def main():
    app_host = os.environ.get("ALLOPS_APP_ADDR", "127.0.0.1")
    app_port = int(os.environ.get("ALLOPS_APP_PORT", "8080"))
    metrics_host = os.environ.get("ALLOPS_METRICS_ADDR", "127.0.0.1")
    metrics_port = int(os.environ.get("ALLOPS_METRICS_PORT", "8000"))

    start_http_server(metrics_port, addr=metrics_host)
    server = ThreadingHTTPServer((app_host, app_port), AllOpsHandler)
    print(
        f"AllOps app listening on {app_host}:{app_port}; "
        f"Prometheus metrics listening on {metrics_host}:{metrics_port}"
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
