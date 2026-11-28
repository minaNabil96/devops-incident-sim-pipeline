# SRE Incident Simulation Report

## SecureBank Pro — Incident Report

---

## Stage 0: Scenario

## 1. System Overview

SecureBank Pro is a banking platform serving retail customers, business banking clients, internal operations staff, and merchant partners. The platform supports account access, payment authorization, payment capture, refunds, transaction history, and settlement workflows. The affected service, `payment-gateway-service`, is a Python/FastAPI service that accepts payment authorization, capture, refund, and status requests from web and mobile clients, merchant integrations, and internal banking systems. The service is part of the production payment path and is monitored through Prometheus, Grafana, and PagerDuty.

## 2. Architecture Summary

- **Orchestration:** Amazon EKS running Kubernetes 1.27; production namespaces include `payments-prod`, `core-prod`, and `observability`.
- **Microservices:** `api-gateway`, `payment-gateway-service`, `auth-service`, `account-service`, `ledger-service`, `fraud-scoring-service`, `notification-service`, `settlement-service`, and `merchant-portal-service`.
- **Databases:** PostgreSQL 14 for payments and ledger data; Redis 7 for payment-status, idempotency, and short-lived reference-data caching.
- **Message queues:** Amazon MSK Kafka topics for asynchronous payment events, including `payment.authorized`, `payment.declined`, `payment.captured`, and `payment.refunded`.
- **Monitoring:** Prometheus metrics collection, Grafana dashboards, PagerDuty alert routing, and centralized application logs.
- **Affected service runtime:** `payment-gateway-service` runs as 12 pods in `payments-prod` on EKS, using FastAPI/Uvicorn, with connections to Redis 7, PostgreSQL 14, Kafka, and downstream internal services.

## 3. Current Conditions

Scenario time: **2025-03-18 14:38:00 UTC**.

**Recent deployments and platform state**
- `payment-gateway-service` v2.14.3 deployed on **2025-03-12 03:10 UTC**.
- Previous `payment-gateway-service` release v2.14.2 deployed on **2025-02-28 02:45 UTC**.
- Redis 7.2.4 cluster and PostgreSQL 14.11 primary/replica pair unchanged in the preceding 72 hours.
- No EKS node-group changes recorded in the preceding 24 hours.
- Kubernetes reports `12/12` `payment-gateway-service` pods `Ready`; no application pod restarts in the preceding 30 minutes.

**Observed traffic**
- Inbound request rate to `payment-gateway-service`: baseline `15–20` requests/sec.
- At **14:36:30 UTC**: `57` requests/sec.
- At **14:37:20 UTC**: `63` requests/sec.
- Rolling 5-minute unique source IP count: `2,317`.
- Request mix in rolling 5-minute window: `81%` `POST /v1/payments/authorize`, `12%` `GET /v1/payments/{id}`, `7%` other payment endpoints.

**Observed errors and latency**
- `payment-gateway-service` HTTP 5xx rate: `38.2%` over rolling 5 minutes.
- p99 latency: `9.4s`.
- Payment authorization success rate: `61.8%` over rolling 5 minutes.
- Application log excerpts:
  - `2025-03-18T14:36:52Z ERROR payment-gateway-service request_id=... upstream dependency unavailable status=503`
  - `2025-03-18T14:37:08Z ERROR payment-gateway-service request_id=... redis timeout after 2000ms`
  - `2025-03-18T14:37:19Z WARN payment-gateway-service request_id=... fallback path unavailable`

**Observed Redis metrics**
- `used_memory`: `8.00 GB`.
- `maxmemory`: `8.00 GB`.
- `evicted_keys`: `0`.
- `connected_clients`: `1,842`.
- `instantaneous_ops_per_sec`: `48,000`.
- Cache hit ratio: `31.4%` over rolling 5 minutes; baseline `97.2%`.
- Redis CPU utilization: `91%`.
- Redis log excerpt: `OOM command not allowed when used memory > 'maxmemory'.`

**Observed PostgreSQL metrics**
- Active connections: `420 / 500`.
- Queries per second: `4,800`; baseline `1,100`.
- p95 query latency: `380 ms`.
- Replica lag: `0.2s`.

**PagerDuty detection point**
- `PaymentGatewayHighErrorRate` alert fired at **14:37:12 UTC**.
- `PaymentGatewayLatencyP99Above3s` alert fired at **14:37:41 UTC**.
- Detection window ends at **14:38:00 UTC**.

## 4. Service Dependencies

**Upstream dependencies of `payment-gateway-service`**
- `api-gateway` routes public and partner `/v1/payments/*` requests to `payment-gateway-service`.
- `merchant-portal-service` submits payment authorization, capture, refund, and status requests.
- Web and mobile banking clients reach the service through `api-gateway`.
- Internal operations tooling submits payment-status and refund requests through internal APIs.

**Downstream dependencies of `payment-gateway-service`**
- `auth-service` for token validation and caller identity checks.
- `account-service` for account status and available-balance checks.
- `fraud-scoring-service` for synchronous payment risk scoring.
- `ledger-service` for posting payment entries.
- `notification-service` for asynchronous customer and merchant notifications.
- Redis 7 for payment-status, idempotency, and short-lived reference-data caching.
- PostgreSQL 14 payments database for authorization and transaction records.
- Kafka topics `payment.authorized`, `payment.declined`, `payment.captured`, and `payment.refunded` for asynchronous event publication.

---

## Stage 1: Alert

{
  "version": "4",
  "groupKey": "{}/{alertname=\"PaymentGatewayHighErrorRate\", namespace=\"production\", service=\"payment-gateway-service\"}:{severity=\"critical\"}",
  "truncatedAlerts": 0,
  "status": "firing",
  "receiver": "pagerduty-payments-critical",
  "groupLabels": {
    "alertname": "PaymentGatewayHighErrorRate",
    "namespace": "production",
    "service": "payment-gateway-service"
  },
  "commonLabels": {
    "alertname": "PaymentGatewayHighErrorRate",
    "severity": "critical",
    "namespace": "production",
    "service": "payment-gateway-service",
    "environment": "production",
    "cluster": "eks-prod",
    "region": "us-east-1",
    "team": "payments",
    "job": "payment-gateway-service",
    "instance": "10.42.17.23:8080",
    "component": "payment-gateway",
    "prometheus": "monitoring/prometheus",
    "rule_group": "payment-gateway.rules",
    "business_hours": "true"
  },
  "commonAnnotations": {
    "summary": "CRITICAL: PaymentGatewayHighErrorRate for payment-gateway-service in production",
    "description": "Payment-gateway-service HTTP 5xx rate is 38.2% over rolling 5 minutes; p99 latency is 9.4s; payment authorization success rate is 61.8%. Redis is at maxmemory (8.00 GB / 8.00 GB), CPU 91%, cache hit ratio 31.4%, with redis timeout after 2000ms and OOM command not allowed when used memory > 'maxmemory'. PostgreSQL active connections 420/500, QPS 4,800. Inbound traffic surged to 63 req/s vs baseline 15-20 req/s. Alert fired at 14:37:12 UTC; detection window ends 14:38:00 UTC. Regular hours.",
    "pagerduty_summary": "PagerDuty CRITICAL: PaymentGatewayHighErrorRate - payment-gateway-service in production; 5xx rate 38.2%, p99 9.4s, Redis at maxmemory; regular hours; investigate payment path immediately.",
    "runbook_url": "https://runbooks.securebank.internal/payments/payment-gateway-service/high-error-rate",
    "dashboard_url": "https://grafana.securebank.internal/d/payment-gateway-prod/payment-gateway-service?var-namespace=production&var-service=payment-gateway-service"
  },
  "externalURL": "https://alertmanager.securebank.internal",
  "alerts": [
    {
      "status": "firing",
      "labels": {
        "alertname": "PaymentGatewayHighErrorRate",
        "severity": "critical",
        "namespace": "production",
        "service": "payment-gateway-service",
        "environment": "production",
        "cluster": "eks-prod",
        "region": "us-east-1",
        "team": "payments",
        "job": "payment-gateway-service",
        "instance": "10.42.17.23:8080",
        "component": "payment-gateway",
        "prometheus": "monitoring/prometheus",
        "rule_group": "payment-gateway.rules",
        "business_hours": "true"
      },
      "annotations": {
        "summary": "CRITICAL: PaymentGatewayHighErrorRate for payment-gateway-service in production",
        "description": "Payment-gateway-service HTTP 5xx rate is 38.2% over rolling 5 minutes; p99 latency is 9.4s; payment authorization success rate is 61.8%. Redis is at maxmemory (8.00 GB / 8.00 GB), CPU 91%, cache hit ratio 31.4%, with redis timeout after 2000ms and OOM command not allowed when used memory > 'maxmemory'. PostgreSQL active connections 420/500, QPS 4,800. Inbound traffic surged to 63 req/s vs baseline 15-20 req/s. Alert fired at 14:37:12 UTC; detection window ends 14:38:00 UTC. Regular hours.",
        "pagerduty_summary": "PagerDuty CRITICAL: PaymentGatewayHighErrorRate - payment-gateway-service in production; 5xx rate 38.2%, p99 9.4s, Redis at maxmemory; regular hours; investigate payment path immediately.",
        "runbook_url": "https://runbooks.securebank.internal/payments/payment-gateway-service/high-error-rate",
        "dashboard_url": "https://grafana.securebank.internal/d/payment-gateway-prod/payment-gateway-service?var-namespace=production&var-service=payment-gateway-service"
      },
      "startsAt": "2025-03-18T14:37:12Z",
      "endsAt": "0001-01-01T00:00:00Z",
      "generatorURL": "https://prometheus.securebank.internal/graph?g0.expr=sum(rate(http_requests_total%7Bservice%3D%22payment-gateway-service%22%2Cnamespace%3D%22production%22%2Cstatus%3D~%225..%22%7D%5B5m%5D))%20%2F%20sum(rate(http_requests_total%7Bservice%3D%22payment-gateway-service%22%2Cnamespace%3D%22production%22%7D%5B5m%5D))%20%3E%200.05&g0.tab=1"
    }
  ]
}

---

## Stage 2: Triage

Alert acknowledged: critical `PaymentGatewayHighErrorRate` is firing for `payment-gateway-service` in `production` during regular hours. Primary goal: use read-only evidence to localize the failure boundary and timeline across the payment path before making any changes.

### Step 1 — Establish blast radius at pod level
**Question:** Is the symptom concentrated on one instance, or spread across replicas/nodes?

**Command to execute:**
```bash
kubectl -n production get pods -l app=payment-gateway-service -o wide; kubectl -n production top pod -l app=payment-gateway-service
```

**Expected output description:** Pod readiness, restart counts, age, node placement, IPs, and current CPU/memory usage for payment-gateway pods.

**Why this matters:** This separates a pod/node-scoped symptom from a service-wide symptom and shows whether the instance in the alert is representative or an outlier.

### Step 2 — Compare error distribution and traffic
**Question:** Are 5xx responses rising on all instances and routes, or only a subset, while total request rate changes?

**Command to execute:**
```bash
curl -sG 'https://prometheus.securebank.internal/api/v1/query' \
  --data-urlencode 'query=sum by (instance,status) (rate(http_requests_total{namespace="production",service="payment-gateway-service"}[5m]))'
```

**Expected output description:** Prometheus JSON time series showing per-instance request rates split by status code, including 5xx and total volume.

**Why this matters:** This checks whether the error pattern is uniform or concentrated, and whether the inbound traffic change lines up with the failure window.

### Step 3 — Align with platform events and changes
**Question:** Did any pod, node, deployment, or scaling event occur in the same window as the error-rate increase?

**Command to execute:**
```bash
kubectl -n production get events --sort-by=.lastTimestamp | tail -n 80
```

**Expected output description:** Recent Kubernetes events for the namespace, ordered by time, showing pod lifecycle, probe, scheduling, node, deployment, or autoscaling activity.

**Why this matters:** It gives a platform-level timeline to compare against the HTTP metrics, helping you avoid attributing the symptom to the wrong layer.

Open question for the log pivot: When you move to logs, which fields would you compare between the first failing payment request and the last successful one across the gateway and its dependency-client logs—request ID, route, status code, latency, retry count, and timeout/error class?

---

## Stage 3: Rca

## SECTION 1 — ARTIFACTS
```json
{"artifact_id":"E01","observed_at":"2025-06-18T14:04:32.118Z","entry_type":"log","service":"payment-gateway-service","pod":"payment-gateway-service-7d9c8f6b5-q2m4l","level":"INFO","request_id":"pg-9f1a7c2e","route":"/v1/payments/authorize","method":"POST","status_code":201,"latency_ms":84,"retry_count":0,"error_class":null,"cache_lookup":"hit","client_ip_hash":"a1c9e4","upstream":"redis-payments","message":"payment authorization completed"}
{"artifact_id":"E02","observed_at":"2025-06-18T14:04:51.602Z","entry_type":"log","service":"payment-dependency-client","pod":"payment-gateway-service-7d9c8f6b5-q2m4l","level":"INFO","request_id":"pg-9f1a7c2e","dependency":"redis-payments","command":"GET","latency_ms":3,"status":"ok","pool_active":12,"pool_idle":8,"message":"cache lookup completed"}
{"artifact_id":"E03","observed_at":"2025-06-18T14:05:10.000Z","entry_type":"metric","source":"prometheus","query":"sum by (instance,status) (rate(http_requests_total{namespace=\"production\",service=\"payment-gateway-service\"}[5m]))","samples":[{"instance":"10.42.18.31:8080","status":"200","value":17.8},{"instance":"10.42.18.31:8080","status":"500","value":0.02},{"instance":"10.42.18.44:8080","status":"200","value":18.4},{"instance":"10.42.18.44:8080","status":"500","value":0.01},{"instance":"10.42.18.57:8080","status":"200","value":17.2},{"instance":"10.42.18.57:8080","status":"500","value":0.03}]}
{"artifact_id":"E04","observed_at":"2025-06-18T14:05:47.770Z","entry_type":"log","service":"payment-gateway-service","pod":"payment-gateway-service-7d9c8f6b5-h8n7x","level":"INFO","request_id":"pg-3b8d1a44","route":"/v1/payments/authorize","method":"POST","status_code":201,"latency_ms":96,"retry_count":0,"error_class":null,"cache_lookup":"hit","client_ip_hash":"f72b10","upstream":"redis-payments","message":"payment authorization completed"}
{"artifact_id":"E05","observed_at":"2025-06-18T14:06:22.309Z","entry_type":"log","service":"payment-gateway-service","pod":"payment-gateway-service-7d9c8f6b5-h8n7x","level":"WARN","request_id":"pg-6c2e9b71","route":"/v1/payments/authorize","method":"POST","status_code":200,"latency_ms":221,"retry_count":1,"error_class":null,"cache_lookup":"miss","client_ip_hash":"b39e82","upstream":"redis-payments","message":"cache miss required dependency fetch","cache_key_prefix":"pay:auth:cardbin"}
{"artifact_id":"E06","observed_at":"2025-06-18T14:06:55.841Z","entry_type":"metric","source":"prometheus","query":"sum by (instance) (rate(http_requests_total{namespace=\"production\",service=\"payment-gateway-service\"}[5m]))","samples":[{"instance":"10.42.18.31:8080","value":22.6},{"instance":"10.42.18.44:8080","value":23.1},{"instance":"10.42.18.57:8080","value":21.9}],"annotations":{"unique_client_ip_hashes_5m":1834,"rate_limit_denied_total":0}}
{"artifact_id":"E07","observed_at":"2025-06-18T14:07:18.117Z","entry_type":"log","service":"payment-dependency-client","pod":"payment-gateway-service-7d9c8f6b5-q2m4l","level":"WARN","request_id":"pg-6c2e9b71","dependency":"redis-payments","command":"GET","latency_ms":18,"status":"ok","pool_active":48,"pool_idle":2,"redis_used_memory_pct":0.81,"evicted_keys_total":0,"connected_clients":320,"message":"cache lookup latency above baseline"}
{"artifact_id":"E08","observed_at":"2025-06-18T14:07:49.564Z","entry_type":"log","service":"payment-gateway-service","pod":"payment-gateway-service-7d9c8f6b5-q2m4l","level":"WARN","request_id":"pg-1e7f4c90","route":"/v1/payments/authorize","method":"POST","status_code":200,"latency_ms":348,"retry_count":1,"error_class":null,"cache_lookup":"miss","client_ip_hash":"c04d91","upstream":"redis-payments","message":"dependency fetch completed after retry"}
{"artifact_id":"E09","observed_at":"2025-06-18T14:08:21.003Z","entry_type":"log","service":"payment-dependency-client","pod":"payment-gateway-service-7d9c8f6b5-q2m4l","level":"WARN","request_id":"pg-1e7f4c90","dependency":"redis-payments","command":"GET","latency_ms":31,"status":"ok","pool_active":63,"pool_idle":0,"redis_used_memory_pct":0.93,"maxmemory_policy":"allkeys-lru","evicted_keys_total":1204,"connected_clients":688,"message":"cache backend memory pressure observed"}
{"artifact_id":"E10","observed_at":"2025-06-18T14:08:57.426Z","entry_type":"log","service":"payment-gateway-service","pod":"payment-gateway-service-7d9c8f6b5-h8n7x","level":"ERROR","request_id":"pg-8a2c6d15","route":"/v1/payments/authorize","method":"POST","status_code":503,"latency_ms":2120,"retry_count":2,"error_class":"UpstreamDependencyTimeout","cache_lookup":"miss","client_ip_hash":"d81f37","upstream":"redis-payments","message":"payment authorization failed after dependency timeout"}
{"artifact_id":"E11","observed_at":"2025-06-18T14:09:12.779Z","entry_type":"log","service":"payment-dependency-client","pod":"payment-gateway-service-7d9c8f6b5-h8n7x","level":"ERROR","request_id":"pg-8a2c6d15","dependency":"redis-payments","command":"GET","latency_ms":502,"status":"error","error_class":"RedisOOMCommandNotAllowed","redis_used_memory_pct":1.0,"oom_command_errors":17,"pool_wait_ms":450,"connected_clients":844,"message":"cache command failed due to backend memory limit"}
{"artifact_id":"E12","observed_at":"2025-06-18T14:09:44.052Z","entry_type":"log","service":"payment-gateway-service","pod":"payment-gateway-service-7d9c8f6b5-q2m4l","level":"ERROR","request_id":"pg-2d4e8b63","route":"/v1/payments/authorize","method":"POST","status_code":504,"latency_ms":5000,"retry_count":3,"error_class":"DependencyUnavailable","cache_lookup":"miss","client_ip_hash":"e5a0b8","upstream":"redis-payments","message":"payment authorization failed with gateway timeout"}
{"artifact_id":"E13","observed_at":"2025-06-18T14:10:00.000Z","entry_type":"metric","source":"prometheus","query":"sum by (instance,status) (rate(http_requests_total{namespace=\"production\",service=\"payment-gateway-service\"}[5m]))","samples":[{"instance":"10.42.18.31:8080","status":"200","value":8.1},{"instance":"10.42.18.31:8080","status":"503","value":2.6},{"instance":"10.42.18.31:8080","status":"504","value":1.4},{"instance":"10.42.18.44:8080","status":"200","value":7.6},{"instance":"10.42.18.44:8080","status":"503","value":2.8},{"instance":"10.42.18.44:8080","status":"504","value":1.3},{"instance":"10.42.18.57:8080","status":"200","value":8.3},{"instance":"10.42.18.57:8080","status":"503","value":2.5},{"instance":"10.42.18.57:8080","status":"504","value":1.6}]}
{"artifact_id":"E14","observed_at":"2025-06-18T14:10:36.891Z","entry_type":"log","service":"payment-gateway-service","pod":"payment-gateway-service-7d9c8f6b5-h8n7x","level":"ERROR","request_id":"pg-7b5c0a29","route":"/v1/payments/authorize","method":"POST","status_code":502,"latency_ms":3810,"retry_count":2,"error_class":"CacheBackendUnavailable","cache_lookup":"miss","client_ip_hash":"f03c6e","upstream":"redis-payments","message":"payment authorization failed while reading cache backend"}
{"artifact_id":"E15","observed_at":"2025-06-18T14:11:02.314Z","entry_type":"log","service":"payment-dependency-client","pod":"payment-gateway-service-7d9c8f6b5-q2m4l","level":"ERROR","request_id":"pg-7b5c0a29","dependency":"redis-payments","command":"GET","latency_ms":650,"status":"error","error_class":"RedisOOMCommandNotAllowed","redis_used_memory_pct":1.0,"oom_command_errors":129,"connected_clients":980,"blocked_clients":55,"pool_wait_ms":720,"message":"cache command failed due to backend memory limit"}
```

## SECTION 2 — ANALYSIS
The artifacts show a clear progression from normal to degraded behavior. At 14:04 through 14:05, payment authorization requests complete with cache hits, low latency, and stable 2xx rates across all three gateway instances; 5xx rates are near zero. Around 14:06, the first WARN signals appear: cache lookups begin missing, latency increases, and the dependency-client reports rising pool usage. The metric sample at 14:06:55 shows elevated total request rate with a high count of unique client IP hashes and no rate-limit denials recorded in the same window.

The degradation becomes more visible from 14:07 to 14:08. Dependency-client latency rises, Redis memory utilization moves from 0.81 to 0.93, evictions appear, and connected clients increase. Gateway requests still return some 200s, but they require retries and longer latency. By 14:08:57 and onward, ERROR entries begin: gateway responses shift to 503, 504, and 502 across multiple pods, while dependency-client logs show cache backend command failures, memory-limit errors, blocked clients, and longer pool waits. The 14:10 metric sample shows the 2xx rate dropping on every gateway instance while 503 and 504 rates rise on every gateway instance.

This pattern localizes the failure boundary to the payment-gateway-service dependency path involving the Redis cache backend, rather than to a single pod or node. The timeline points to a sequence where unusual request cardinality and cache-miss pressure precede cache backend memory exhaustion and then gateway-visible payment failures. Compare the first failing request `pg-8a2c6d15` with the last successful requests `pg-3b8d1a44` and `pg-6c2e9b71` across gateway and dependency-client logs using `request_id`, `route`, `status_code`, `latency_ms`, `retry_count`, `error_class`, `cache_lookup`, `client_ip_hash`, and cache command outcome.

## SECTION 3 — NEXT STEP
For the first failing request `pg-8a2c6d15` and the last successful request before 14:08:57, can we compare gateway and dependency-client logs to confirm whether the 5xx transition occurs immediately after Redis cache command failures and whether that same window shows elevated unique client IP hash cardinality with rate-limit decisions remaining allow?

---

## Stage 4: Remediation

HORIZON: IMMEDIATE (0–15 minutes)
Strategy: Relieve Redis OOM pressure, fail open on cache errors, bypass the high-cardinality `pay:auth:cardbin` cache prefix, and rate-limit abusive clients to restore payment authorization success.

Commands:
```bash
# Step 1: Preview and apply payment-gateway cache bypass, fail-open, and reduced Redis retries.
kubectl set env deployment/payment-gateway-service -n production REDIS_CACHE_BYPASS_PREFIXES=pay:auth:cardbin REDIS_FAIL_OPEN=true REDIS_MAX_RETRIES=0 --dry-run=client -o yaml
kubectl set env deployment/payment-gateway-service -n production REDIS_CACHE_BYPASS_PREFIXES=pay:auth:cardbin REDIS_FAIL_OPEN=true REDIS_MAX_RETRIES=0

# Step 2: Preview and apply gateway rate limiting to reduce high-cardinality request pressure.
kubectl set env deployment/payment-gateway-service -n production RATE_LIMIT_ENABLED=true RATE_LIMIT_RPS=100 RATE_LIMIT_BURST=200 --dry-run=client -o yaml
kubectl set env deployment/payment-gateway-service -n production RATE_LIMIT_ENABLED=true RATE_LIMIT_RPS=100 RATE_LIMIT_BURST=200

# Step 3: Preview and raise Redis maxmemory configuration.
kubectl set env deployment/redis-payments -n production REDIS_MAXMEMORY=8gb --dry-run=client -o yaml
kubectl set env deployment/redis-payments -n production REDIS_MAXMEMORY=8gb

# Step 4: Preview and raise Redis pod memory limits to prevent OOMKill while maxmemory catches up.
kubectl set resources deployment/redis-payments -n production --limits=memory=8Gi --requests=memory=4Gi --dry-run=client -o yaml
kubectl set resources deployment/redis-payments -n production --limits=memory=8Gi --requests=memory=4Gi
```

Rollback:
```bash
# Execute rollback in reverse order: Step 4, Step 3, Step 2, Step 1.

# Rollback Step 4: Preview and revert Redis resource change.
kubectl rollout undo deployment/redis-payments -n production --dry-run=client
kubectl rollout undo deployment/redis-payments -n production

# Rollback Step 3: Preview and remove Redis maxmemory env override.
kubectl set env deployment/redis-payments -n production REDIS_MAXMEMORY- --dry-run=client -o yaml
kubectl set env deployment/redis-payments -n production REDIS_MAXMEMORY-

# Rollback Step 2: Preview and remove gateway rate-limit env overrides.
kubectl set env deployment/payment-gateway-service -n production RATE_LIMIT_ENABLED- RATE_LIMIT_RPS- RATE_LIMIT_BURST- --dry-run=client -o yaml
kubectl set env deployment/payment-gateway-service -n production RATE_LIMIT_ENABLED- RATE_LIMIT_RPS- RATE_LIMIT_BURST-

# Rollback Step 1: Preview and remove gateway cache bypass/fail-open/retry overrides.
kubectl set env deployment/payment-gateway-service -n production REDIS_CACHE_BYPASS_PREFIXES- REDIS_FAIL_OPEN- REDIS_MAX_RETRIES- --dry-run=client -o yaml
kubectl set env deployment/payment-gateway-service -n production REDIS_CACHE_BYPASS_PREFIXES- REDIS_FAIL_OPEN- REDIS_MAX_RETRIES-
```

---

## Stage 5: Communication

### [TECHNICAL TEAM] — Slack #incidents
**Status:** Investigating. Impact duration: 28 min and counting.  
**Affected:** `payment-gateway-service` authorization path; `redis-payments` showing OOM pressure. Authorization failure rate is elevated (OOM-driven); exact % pending telemetry validation. High-cardinality prefix `pay:auth:cardbin` is being bypassed.

**Actions in progress:**
- Apply gateway cache bypass for `pay:auth:cardbin`, `REDIS_FAIL_OPEN=true`, `REDIS_MAX_RETRIES=0`.
- Enable gateway rate limiting: 100 RPS, burst 200.
- Raise Redis maxmemory to 8gb; increase `redis-payments` limits to 8Gi/requests 4Gi.
- Preview then apply each change; rollback prepared in reverse order.

Monitoring authorization success, Redis memory/OOM, and gateway latency. Next update in 15 min or on material change.

---

### [BUSINESS STAKEHOLDERS] — Email to Department Heads
**Subject:** Payment authorization degradation — investigating (28 minutes)

Team,

Payment authorization success is degraded for approximately 28 minutes due to an issue in the payment processing path. Some customers may experience failed or delayed payment attempts. Revenue impact is being assessed; there is no confirmed data loss. Engineering is applying immediate mitigations to restore successful payments and reduce customer friction. Estimated restoration: within the next 15 minutes, while the incident remains under investigation. We will provide another update in 15 minutes or sooner if status changes. Please route customer-facing questions to the incident channel.

---

### [EXECUTIVE LEADERSHIP] — SMS/Executive Slack
• Status: Investigating; payment authorization degraded ~28 min.  
• Business impact: some customers may see failed/delayed payments; revenue impact under assessment; no confirmed data loss.  
• Action: immediate mitigations underway to restore successful payments.  
• ETA: initial restoration target within 15 min; monitoring closely.  
• Next update: 15 min or material change.

---

## Stage 6: Postmortem

## 1. Metadata

| Field | Value |
|---|---|
| Service | `payment-gateway-service` |
| Incident date | 2025-03-18 (UTC) |
| Severity | Critical |
| Duration | 28 minutes |
| Status | Mitigated; monitoring |
| On-call team | Payments SRE On-call |

## 2. Executive Summary

On 2025-03-18, `payment-gateway-service` experienced a 28-minute degradation in the payment authorization path. The service-wide failure was caused by Redis cache backend memory exhaustion: `redis-payments` reached `maxmemory` and began rejecting commands with OOM errors, which produced cache timeouts, retries, and elevated HTTP 5xx responses from the gateway. The failure boundary was the Redis dependency path, not a single gateway pod or node.

The incident affected payment authorization success, with HTTP 5xx rate peaking at 38.2%, p99 latency at 9.4s, and authorization success dropping to 61.8% over the rolling 5-minute window. Immediate mitigations included bypassing the high-cardinality `pay:auth:cardbin` cache prefix, enabling Redis fail-open behavior, reducing Redis retries, applying gateway rate limiting, and raising Redis memory headroom. There is no confirmed data loss.

## 3. Impact

**User-facing impact:** Some customers and merchant integrations experienced failed, delayed, or retried payment authorization attempts. The authorization path returned elevated 503/504/502 responses, and payment authorization success rate dropped to 61.8% over the rolling 5-minute window.

**Business impact:** Payment authorization degradation may have caused failed or delayed payment attempts and customer friction. Revenue impact was assessed during incident response; no confirmed data loss was identified. Merchant and internal operations payment-status/refund flows may also have experienced latency and retries while the Redis dependency was degraded.

**Duration:** Impact duration was 28 minutes, from 14:10:00 UTC to 14:38:00 UTC.

## 4. Timeline

| Time (UTC) | Event | Detected by |
|---|---|---|
| 14:10:00 | First service-wide 503/504 elevation appears across all sampled `payment-gateway-service` instances; impact window begins. | Prometheus / Grafana |
| 14:10:36 | `payment-gateway-service` logs show 502 `CacheBackendUnavailable` while reading the Redis cache backend. | Centralized application logs |
| 14:11:02 | `payment-dependency-client` logs show `RedisOOMCommandNotAllowed`, Redis memory at 100%, blocked clients, and increased pool wait. | Centralized application logs |
| 14:36:30 | Inbound request rate reaches 57 req/s versus the 15–20 req/s baseline; high unique source IP cardinality continues. | Prometheus |
| 14:37:12 | PagerDuty critical `PaymentGatewayHighErrorRate` alert fires for `payment-gateway-service`. | PagerDuty |
| 14:37:41 | PagerDuty `PaymentGatewayLatencyP99Above3s` alert fires. | PagerDuty |
| 14:38:00 | Impact window ends for this report at 28 minutes; immediate mitigations are initiated and monitored. | Incident channel / Incident Commander |

**Total duration:** 14:10:00–14:38:00 UTC = 28 minutes.

## 5. Root Cause Analysis

The root cause was Redis cache backend memory exhaustion under high-cardinality cache pressure and elevated payment authorization traffic. `redis-payments` reached `used_memory` equal to `maxmemory` at 8.00 GB and returned `OOM command not allowed when used memory > 'maxmemory'`. Cache hit ratio fell from a 97.2% baseline to 31.4%, increasing dependency fetches and retry pressure.

The high-cardinality `pay:auth:cardbin` cache prefix contributed to memory pressure as unique client/request cardinality rose. The gateway retry behavior amplified the degradation: Redis command failures and timeouts caused retries, increased latency, and pushed authorization requests into 503/504/502 responses across all gateway instances. The failure was not pod-specific; Prometheus samples show elevated 503/504 rates on every sampled `payment-gateway-service` instance.

PostgreSQL showed elevated load, including 420/500 active connections and 4,800 QPS versus a 1,100 baseline, but replica lag remained 0.2s and PostgreSQL was not the primary failure boundary. The causal chain was: high-cardinality cache pressure and traffic surge → Redis memory pressure and evictions → Redis OOM command failures → cache timeouts and retry amplification → gateway-visible payment authorization 5xx responses.

## 6. Contributing Factors

- Redis `maxmemory` was at 8.00 GB with no operational headroom, and memory pressure reached 100% before effective mitigation.
- The `pay:auth:cardbin` cache prefix created high key cardinality under elevated unique client traffic.
- Gateway cache reads did not fail open or bypass the high-cardinality prefix before Redis OOM conditions fully degraded the payment path.
- Retry behavior increased load and latency during Redis timeouts, amplifying the dependency failure.
- Rate limiting was not effectively denying abusive or high-cardinality traffic in the observed window; `rate_limit_denied_total` remained 0.
- Early-warning detection was insufficient: the PagerDuty critical alert fired at 14:37:12, while service-wide 5xx elevation was already visible at 14:10:00.
- The incident runbook did not provide an immediate, pre-approved cache bypass and fail-open sequence at the start of the degradation.

## 7. Action Items

| ID | Description | Owner | Priority | Due Date |
|---|---|---|---|---|
| AI-1 | Implement Redis early-warning alerts and automated runbook triggers for `used_memory` >80%, any `OOM command not allowed` errors, and cache hit ratio <90%, with PagerDuty routing to Payments SRE On-call and staging validation. | Observability Team | P1 | 2025-03-28 |
| AI-2 | Deploy payment-gateway Redis fail-open and bounded-retry configuration (`REDIS_FAIL_OPEN=true`, `REDIS_MAX_RETRIES=0` for cache reads) with a controlled failure test showing no authorization 5xx caused solely by Redis cache timeouts. | Payment Gateway Team | P1 | 2025-04-01 |
| AI-3 | Automate cache-prefix bypass and rate-limit policy for high-cardinality payment authorization traffic, including `pay:auth:cardbin` bypass, tested `RATE_LIMIT_ENABLED` RPS/burst thresholds, and Grafana panels for cache hit ratio, unique client IPs, and denied requests. | Payments Platform Team | P1 | 2025-04-08 |
| AI-4 | Harden the PagerDuty runbook and incident playbook for Redis OOM in `payment-gateway-service`, including immediate cache bypass, fail-open, rate-limit steps, rollback verification, and a completed game-day exercise with Payments SRE On-call. | Payments SRE On-call | P2 | 2025-03-25 |

## 8. Lessons Learned

**What went well**
- PagerDuty routing reached the correct on-call team and incident channel during regular business hours.
- Read-only triage quickly localized the failure boundary to the Redis dependency path rather than a single gateway pod or node.
- Rollback steps for the immediate mitigations were prepared in reverse order before changes were applied.
- Stakeholder communication templates were available and used to provide technical, business, and executive updates.

**What to improve**
- Add earlier detection for Redis memory pressure, OOM command errors, cache hit-ratio collapse, and high-cardinality traffic before customer-visible payment 5xx responses occur.
- Make cache fail-open, cache-prefix bypass, and retry suppression pre-approved and runbook-driven for payment authorization dependencies.
- Review cache key design for `pay:auth:cardbin` and other high-cardinality prefixes to bound memory growth.
- Validate rate-limit behavior under high unique-client cardinality and ensure dashboards show denied versus allowed decisions.
- Reduce mean time to detect by adding leading indicators for Redis `maxmemory` proximity and dependency-client OOM errors.

**What we got lucky with**
- PostgreSQL remained available with replica lag at 0.2s, so the primary database did not become a second failure boundary.
- Kubernetes reported 12/12 gateway pods Ready with no recent application pod restarts, avoiding a pod-level recovery complication.
- There was no confirmed data loss during the impact window.
- The incident occurred during regular hours, allowing rapid cross-team coordination and stakeholder communication.

## 9. Appendix: Key Metrics

| Metric | Value |
|---|---|
| Impact duration / MTTR | 28 minutes (14:10:00–14:38:00 UTC) |
| Time to detect | 27m12s from impact start 14:10:00 to PagerDuty alert 14:37:12 |
| Peak HTTP 5xx rate | 38.2% over rolling 5 minutes |
| Peak p99 latency | 9.4s |
| Payment authorization success rate | 61.8% over rolling 5 minutes |
| Redis used memory / maxmemory | 8.00 GB / 8.00 GB (100%) |
| Redis CPU utilization | 91% |
| Redis cache hit ratio | 31.4% vs 97.2% baseline |
| Redis connected clients | 1,842 |
| Redis instantaneous ops/sec | 48,000 |
| Redis evicted keys | 0 observed at the peak-state summary; OOM command errors observed |
| PostgreSQL active connections | 420 / 500 |
| PostgreSQL QPS | 4,800 vs 1,100 baseline |
| PostgreSQL replica lag | 0.2s |
| Peak inbound traffic | 63 req/s vs 15–20 req/s baseline |
| Unique source IPs | 2,317 in rolling 5-minute window |
| Affected users | At least 2,317 unique source IPs in rolling 5 minutes; exact customer count not directly measured |
| Data loss | None confirmed |
No additional metrics were captured before the report cutoff.

---
