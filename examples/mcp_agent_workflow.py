"""Autonomous agent workflows over MCP: (A) honest context accounting on an imported docs folder, and (B) shared memory across runs.

Two common ways teams wire an agentic CLI (`claude -p`, `codex exec`, CI jobs, or a custom runner) to a CROW wiki via MCP:

  A. **Read-only selective retrieval on an existing docs folder**: import a real folder of Markdown files (`LocalFolderSource`
     + `sync`), build the index once (`build_index`), and retrieve only the matching notes (`folders` -> `search` ->
     `read_note`) using the task's own words. The script measures BOTH the fixed MCP overhead (all 18 tool schemas vs a
     restricted 4-tool read-only set, the server instructions, and the `CLAUDE.md` / `AGENTS.md` snippet) AND the per-step
     tool replies, then reports the exact break-even document count against pasting the whole folder into context.
  B. **Shared memory across fresh and parallel runs**: Run 1 saves a settled decision with `remember(key=...)` and exits;
     Run 2 opens a fresh `Wiki` and fresh MCP session on the same bundle and immediately finds and reads that decision;
     two concurrent sessions then read and write in parallel on the same bundle with zero lost entries.

Needs NO API key and no network (classic model-free steps); requires the `mcp` extra (`pip install 'llmwiki2[mcp]'`).

    python examples/mcp_agent_workflow.py [bundle-folder]

Without a folder it uses a temporary one.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import math
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from llmw2 import Candidate, Folder, Note, NoteDraft, Route, Source, StepContext, Steps, Wiki, WikiConfig
from llmw2.sources import LocalFolderSource, sync

# Copy this block into CLAUDE.md / AGENTS.md (or a workflow's system prompt). Kept identical to docs/wiki/memory.md
# (verified by tests/wiki/test_examples_mcp_workflow.py).
AGENT_INSTRUCTIONS = """\
## Project knowledge (MCP `llm-wiki`) — Automated workflow

Do not paste full documentation folders into the prompt or guess prior decisions from memory.
Use the `llm-wiki` MCP server in stages:

1. **Discover cheaply first**: call `search(query, k=5)` with the task's keywords (or add
   `where={...}` when your importer tags notes with `fields`). Call `folders()` at most once
   if you need the taxonomy.
2. **Filter before reading**: inspect `title`, `summary`, and any returned `passages`.
   Call `read_note(path)` only for the 1-3 notes that directly apply to the task.
3. **Cross-note synthesis**: use `recall(question)` only when the answer spans several notes
   or depends on amendment/supersession history (update arcs).
4. **Stop early**: budget at most 2 `search` calls and 3 `read_note` calls per workflow step
   unless a cited note explicitly points to another required note.
5. **Trace and write back**: cite consulted notes as `[path.md]`. When a durable decision or
   fix is settled for later runs, store one concise note with `remember(text, title=..., key=...)`.
   Never store secrets (keys, passwords, tokens)."""

READ_ONLY_TOOLS = frozenset({"folders", "search", "read_note", "recall"})
WORKFLOW_TOOLS = READ_ONLY_TOOLS | {"remember"}
MAX_NOTES_READ = 2
TASK = "Design retry and idempotency for the billing webhook consumer."
TASK_QUERY = "retry idempotency billing webhook consumer"  # phrased strictly in the task's own words

# 12 core engineering documents (several mention retry, idempotency, or webhooks across different domains so an unfiltered
# search spans multiple domains while `where={"domain": "billing"}` genuinely narrows the result set).
CORE_DOCS: list[tuple[str, str, str, str]] = [
    (
        "billing",
        "billing-webhook-delivery-and-retry-policy.md",
        "Billing webhook delivery and retry policy",
        "Outbound billing webhooks are delivered at-least-once over HTTPS with an HMAC-SHA256 signature header "
        "(`X-Billing-Signature`) computed over the raw timestamped payload. Consumers must verify the signature using "
        "constant-time comparison and reject timestamps older than 300 seconds to block replay attacks.\n\n"
        "Every billing webhook event carries a stable `event_id` (UUIDv7) and an `Idempotency-Key` header. Consumers "
        "must persist processed `event_id` values in a unique-indexed table inside the same database transaction that "
        "updates ledger state; duplicate deliveries must return HTTP 200 without re-applying charges or refunds.\n\n"
        "Failed consumer deliveries (5xx or network timeout over 5 seconds) trigger exponential retry backoff with "
        "jitter: 10s, 30s, 2m, 10m, 30m, 2h, and 6h (7 attempts across roughly 9 hours). HTTP 4xx responses other than "
        "408 and 429 are treated as permanent failures and routed straight to `billing_webhook_dlq` for manual replay "
        "via `billing-cli replay --event-id`.",
    ),
    (
        "billing",
        "invoice-numbering-and-vat-rounding.md",
        "Invoice numbering and VAT rounding rules",
        "Invoices use a gapless per-legal-entity sequence (`EU-2026-000001`) allocated inside a serializable Postgres "
        "transaction only when an invoice transitions from `draft` to `issued`. Voided invoices are never renumbered; "
        "corrections always generate a linked credit note referencing the original invoice number.\n\n"
        "VAT is calculated per line item at 4 decimal places and rounded half-to-even to minor currency units on the "
        "invoice subtotal per tax rate. Reverse-charge EU B2B invoices require a VIES-validated VAT ID stored on the "
        "customer snapshot at issue time, never looked up live during PDF re-rendering.\n\n"
        "Monthly invoice export jobs run at 02:00 UTC on the first business day and write signed XML archives to "
        "immutable object storage with 10-year retention for statutory tax audits.",
    ),
    (
        "billing",
        "payment-gateway-failover-and-settlement.md",
        "Payment gateway failover and settlement reconciliation",
        "Card authorizations route to PrimaryPSP by default and automatically fail over to SecondaryPSP when the "
        "60-second error rate exceeds 5% or p95 latency exceeds 2.5 seconds for two consecutive windows. Failback is "
        "manual after confirming primary stability for at least 15 minutes.\n\n"
        "Settlement consumers process nightly SFTP files at 03:00 UTC and reconcile them against the internal ledger "
        "by `psp_transaction_id`. Any discrepancy above 0.01 EUR opens a P2 finance ticket automatically.\n\n"
        "Gateway capture requests use idempotency keys derived from `invoice_id` plus attempt generation so network "
        "retries never double-capture an authorization hold.",
    ),
    (
        "architecture",
        "event-bus-consumer-retry-and-idempotency.md",
        "Event bus consumer retry and idempotency conventions",
        "Internal Kafka topics are partitioned by aggregate key (`account_id` or `order_id`) so ordering holds per "
        "entity. Topic schemas are registered in Avro with `BACKWARD_TRANSITIVE` compatibility: new fields must carry "
        "defaults, and existing field types or names may never change.\n\n"
        "Every internal event consumer must be idempotent against duplicate message deliveries and out-of-order replays "
        "across partitions. Transient downstream errors retry up to 3 times with bounded backoff before publishing to "
        "the service's dead-letter topic.\n\n"
        "Offsets are committed only after durable database writes succeed; never auto-commit consumer offsets on poll "
        "intervals in services that mutate state.",
    ),
    (
        "architecture",
        "database-schema-migration-protocol.md",
        "Database schema migration protocol",
        "All Postgres migrations follow the expand-and-contract pattern so rolling deployments stay backward compatible "
        "with the previous application release. Destructive changes (dropping columns, narrowing types, renaming "
        "tables) are split across at least two releases.\n\n"
        "Lock timeouts must be set explicitly (`SET lock_timeout = '2s'`; `SET statement_timeout = '30s'`). Adding an "
        "index on a table larger than 100 MB requires `CREATE INDEX CONCURRENTLY` outside a transaction block.\n\n"
        "Data backfills execute in idempotent batches of 2,000 rows throttled to keep replica lag below 500 ms, with "
        "checkpoint progress saved after every batch so interrupted jobs resume cleanly.",
    ),
    (
        "architecture",
        "caching-tiers-and-invalidation.md",
        "Caching tiers and invalidation strategy",
        "Read-heavy catalog and entitlement lookups use a two-level cache: an in-process LRU capped at 10,000 entries "
        "with 30-second TTL backed by Redis with a 10-minute TTL and probabilistic early expiration to avoid thundering "
        "herds on hot keys.\n\n"
        "Billing balances, inventory reservations, and permission revocations are never served from stale cache; they "
        "read from the primary store or subscribe to explicit invalidation events.\n\n"
        "Cache keys carry an explicit schema version prefix (`v3:entitlement:{tenant_id}`) so breaking serializer "
        "changes never collide during rolling upgrades.",
    ),
    (
        "security",
        "webhook-signing-and-api-authentication.md",
        "Webhook signing and public API authentication",
        "External API clients authenticate with short-lived OAuth2 bearer JWTs (15-minute TTL) minted from the identity "
        "service using client credentials or refresh tokens. Signing keys rotate every 30 days via JWKS with a 7-day "
        "overlap window so cached verifiers never reject valid tokens during rotation.\n\n"
        "Inbound and outbound webhook endpoints use per-endpoint HMAC-SHA256 secrets stored in the secrets manager and "
        "rotated with dual-secret verification windows. Consumers must validate raw request bytes before JSON parsing.\n\n"
        "Static API keys are deprecated for new integrations and restricted to legacy read-only reporting endpoints; "
        "committing credentials to git or storing secrets in wiki notes is strictly prohibited.",
    ),
    (
        "security",
        "service-mtls-and-network-segmentation.md",
        "Service-to-service mTLS and network segmentation",
        "Internal gRPC and HTTP calls between microservices enforce mutual TLS using SPIFFE identities issued by the "
        "cluster CA with 24-hour leaf certificates. Services in the public ingress zone may talk only to the API "
        "gateway and cannot reach payment or database subnets directly.\n\n"
        "Emergency break-glass access to production databases requires an approved change ticket, temporary role "
        "elevation capped at 60 minutes, and full SQL session recording shipped to immutable audit storage.\n\n"
        "Egress from worker pods is allow-listed by hostname and port so compromised dependencies cannot exfiltrate "
        "data or probe cloud metadata endpoints.",
    ),
    (
        "security",
        "vulnerability-disclosure-and-patching-sla.md",
        "Vulnerability disclosure and dependency patching SLA",
        "Critical CVEs (CVSS >= 9.0) with known exploit paths in internet-facing services must be mitigated or patched "
        "within 24 hours; high-severity vulnerabilities (7.0-8.9) within 7 days; medium within 30 days.\n\n"
        "Automated dependency PRs run the full contract suite and container image scan before merge. Base images are "
        "rebuilt weekly even when application code has not changed.\n\n"
        "External researchers report issues to the security contact with PGP encryption; acknowledgements go out within "
        "one business day and remediation timelines are tracked in the security register.",
    ),
    (
        "operations",
        "webhook-consumer-alerting-and-dlq-runbook.md",
        "Webhook consumer alerting and dead-letter queue runbook",
        "Webhook consumer queues page the on-call engineer when dead-letter depth exceeds 25 messages in 10 minutes or "
        "when retry saturation stays above 20% of delivery attempts for 15 minutes.\n\n"
        "Before replaying dead-lettered webhook events, verify that downstream database locks have cleared and that "
        "consumer idempotency tables have not been truncated or purged prematurely.\n\n"
        "Every replay batch must be rate-limited to at most 50 events per second while watching Postgres CPU, "
        "connection pool wait times, and consumer error rates.",
    ),
    (
        "operations",
        "deployment-windows-and-canary-rollouts.md",
        "Production deployment windows and canary rollouts",
        "Standard production deploys run Monday through Thursday between 08:00 and 16:00 UTC. Friday afternoon and "
        "end-of-month billing close days (last two business days of each month) are frozen except for P0/P1 fixes "
        "approved by the on-call lead.\n\n"
        "Every release rolls out to 5% canary traffic for 15 minutes with automated rollback if 5xx error rate rises "
        "above 0.5%, p99 latency regresses by more than 25%, or container OOM kills occur.\n\n"
        "Feature flags decouple code deployment from customer exposure; flags older than 60 days after 100% rollout "
        "are flagged by CI for cleanup.",
    ),
    (
        "operations",
        "incident-response-and-postmortems.md",
        "Incident response severity levels and postmortems",
        "P0 incidents (total outage or active data loss) page the primary on-call immediately with a 5-minute response "
        "target and status page updates every 15 minutes. P1 incidents (major degraded feature or billing delay) have a "
        "15-minute response target.\n\n"
        "During an active incident, the incident commander owns communications and task delegation while responders "
        "post timestamped findings in the incident channel so the timeline is captured automatically.\n\n"
        "Every P0 and P1 incident requires a blameless postmortem published within 48 hours of resolution, listing root "
        "cause, detection gap, timeline, and tracked preventive action items with owners and due dates.",
    ),
]

# Additional realistic service specs and ADRs to build a 48-document engineering folder (~55 KB on disk), large enough
# to show real-world break-even economics honestly even when every MCP tool schema is loaded up front.
EXTRA_TOPICS: list[tuple[str, str, str]] = [
    ("architecture", "adr-001-postgres-primary-store", "relational storage, ACID isolation, and read replica routing"),
    ("architecture", "adr-002-id-generation-uuidv7", "time-ordered identifiers for B-tree locality and log correlation"),
    ("architecture", "adr-003-grpc-internal-contracts", "protobuf field evolution, deadlines, and status code mapping"),
    ("architecture", "adr-004-object-storage-lifecycle", "cold archival tiers, checksums, and bucket encryption defaults"),
    ("architecture", "adr-005-background-job-queues", "worker concurrency, visibility timeouts, and queue isolation"),
    ("architecture", "adr-006-multi-tenant-isolation", "tenant_id scoping, row-level checks, and noisy-neighbor quotas"),
    ("architecture", "adr-007-api-versioning-policy", "date-stamped API versions, deprecation headers, and sunset windows"),
    ("architecture", "adr-008-search-index-refresh", "incremental document indexing, stop words, and shard rebalancing"),
    ("architecture", "adr-009-pdf-rendering-workers", "sandboxed Chromium workers, font pinning, and memory caps"),
    ("billing", "proration-mid-cycle-upgrades", "daily seat proration, credit carryover, and immediate charge thresholds"),
    ("billing", "dunning-schedule-failed-cards", "smart retry windows, customer email cadence, and grace period suspension"),
    ("billing", "multi-currency-fx-snapshots", "ECB daily exchange rates frozen on invoice issue and ledger posting"),
    ("billing", "usage-metering-aggregation", "hourly rollup buckets, late-arriving usage records, and cutoff rules"),
    ("billing", "enterprise-po-and-net30-terms", "purchase order validation, manual wire matching, and aging reminders"),
    ("billing", "refund-and-chargeback-handling", "partial refund limits, dispute evidence packets, and ledger reversals"),
    ("billing", "tax-exemption-certificates", "certificate expiry alerts, regional nexus tracking, and audit exports"),
    ("billing", "coupon-and-discount-stacking", "single-coupon precedence, percentage caps, and recurring expiry rules"),
    ("billing", "revenue-recognition-schedules", "deferred revenue amortization across subscription service periods"),
    ("operations", "runbook-postgres-failover", "replica promotion checks, pgbouncer drain, and read-only guardrails"),
    ("operations", "runbook-redis-memory-pressure", "eviction policy checks, big-key inspection, and cluster resharding"),
    ("operations", "runbook-kafka-lag-recovery", "consumer group scaling, partition skew inspection, and pause/resume"),
    ("operations", "runbook-tls-certificate-renewal", "ACME renewal checks, ingress secret reload, and expiry alerts"),
    ("operations", "runbook-dns-traffic-shift", "weighted DNS TTL lowering, health-check thresholds, and regional drain"),
    ("operations", "runbook-ci-runner-capacity", "ephemeral runner autoscaling, artifact cache pruning, and queue SLOs"),
    ("operations", "runbook-backup-restore-drill", "quarterly point-in-time recovery drills and checksum verification"),
    ("operations", "runbook-log-pipeline-backpressure", "collector buffer limits, sampling overrides, and retention caps"),
    ("operations", "runbook-oncall-handoff-checklist", "open alert review, ongoing silences, and scheduled maintenance notes"),
    ("security", "secrets-rotation-schedule", "90-day credential rotation, dual-key overlap, and revocation audit"),
    ("security", "rbac-permission-matrix", "least-privilege role definitions, admin MFA, and quarterly access review"),
    ("security", "pii-redaction-and-erasure", "GDPR erasure pipeline, log scrubbing rules, and backup exclusion windows"),
    ("security", "container-hardening-baseline", "non-root distroless images, read-only rootfs, and seccomp profiles"),
    ("security", "ci-supply-chain-provenance", "pinned action SHAs, SBOM generation, and signed release artifacts"),
    ("security", "ssrf-and-egress-filtering", "metadata IP blocking, DNS rebinding protection, and proxy allow-lists"),
    ("security", "audit-log-integrity", "append-only audit stream, hash chaining, and SIEM export verification"),
    ("security", "customer-data-export-controls", "signed expiring download URLs, rate limits, and requester verification"),
    ("security", "third-party-vendor-review", "SOC 2 verification, data processing agreements, and subprocessor registry"),
]


def write_docs_folder(docs_dir: Path) -> int:
    """Create a realistic 48-file Markdown documentation tree on disk; return total characters across all files."""
    total_chars = 0
    for domain, filename, title, body in CORE_DOCS:
        path = docs_dir / domain / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        content = f"# {title}\n\n{body}\n"
        path.write_text(content, encoding="utf-8")
        total_chars += len(content)
    for domain, slug, focus in EXTRA_TOPICS:
        path = docs_dir / domain / f"{slug}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        title = slug.replace("-", " ").title()
        content = (
            f"# {title}\n\n"
            f"This {domain} engineering specification defines standard practices for {focus}. "
            f"Teams owning services in the {domain} area review this document during design reviews and quarterly "
            f"operational readiness checks to keep production behavior predictable across releases.\n\n"
            f"Implementation requirements: every service adopting {focus} must emit structured telemetry, validate "
            f"configuration at startup, document failure modes in its service catalog entry, and keep automated "
            f"regression tests covering boundary conditions and rollback paths.\n\n"
            f"Operational ownership: changes to defaults in this specification require sign-off from the {domain} "
            f"staff engineer and an entry in the release notes before rolling out past the 5% canary stage.\n"
        )
        path.write_text(content, encoding="utf-8")
        total_chars += len(content)
    return total_chars


def make_steps() -> Steps:
    """Model-free steps (classic mode). Keeps the first two paragraphs in the note body while the full original
    document stays in `/raw/`, so `search` can also surface matching source passages from the third paragraph."""

    def summarize(ctx: StepContext, source: Source) -> Candidate:
        raw_lines = source.text.strip().splitlines()
        title = source.title or raw_lines[0].lstrip("# ").strip()
        body_text = "\n".join(raw_lines[1:]).strip() if raw_lines and raw_lines[0].startswith("# ") else source.text.strip()
        paragraphs = [p.strip() for p in body_text.split("\n\n") if p.strip()]
        summary = paragraphs[0].split(". ")[0].rstrip(".") + "." if paragraphs else title
        note_body = "\n\n".join(paragraphs[:2]) if len(paragraphs) > 2 else body_text
        return Candidate(title, summary, [], note_body, fields=dict(source.fields))

    def route(ctx: StepContext, root: Folder, cand: Candidate) -> Route:
        domain = (ctx.source.fields.get("domain") if ctx.source else None) or "decisions"
        existing = root.subfolder(domain)
        if existing is not None:
            return Route(existing, False, [])
        return Route(root, False, [], create=[(domain, f"Engineering guidelines and decisions for {domain}.")])

    def match(ctx: StepContext, pool: list[Note], cand: Candidate) -> Note | None:
        return next((n for n in pool if n.title == cand.title), None)

    def consolidate(ctx: StepContext, note: Note, cand: Candidate) -> bool:
        return True

    def merge(ctx: StepContext, note: Note, source: Source) -> NoteDraft:
        first_sentence = source.text.strip().split(". ")[0].rstrip(".") + "."
        return NoteDraft(title=note.title, summary=first_sentence, body=source.text.strip())

    def relate(ctx: StepContext, note: Note, others: list[Note]) -> list[Note]:
        return []

    return Steps(name="mcp-workflow", summarize=summarize, route=route, match=match, consolidate=consolidate, merge=merge, relate=relate)


@dataclass
class WorkflowReport:
    """Measured outputs for Scenario A (read-only context accounting) and Scenario B (shared memory across runs)."""

    # Scenario A: imported folder + honest fixed/variable context accounting
    docs_count: int
    full_docs_chars: int
    avg_doc_chars: int
    folders_seen: list[str]
    unfiltered_hits: list[str]
    unfiltered_domains: list[str]
    filtered_hits: list[str]
    search_passages_count: int
    notes_read: list[str]
    tool_count_all: int
    all_tools_schema_chars: int
    read_only_schema_chars: int
    workflow_schema_chars: int
    server_instructions_chars: int
    agent_instructions_chars: int
    step_reply_chars: int
    total_all_tools_chars: int
    total_restricted_chars: int
    saved_all_tools_pct: float
    saved_restricted_pct: float
    saved_marginal_step_pct: float
    breakeven_all_tools_docs: int
    breakeven_restricted_docs: int

    # Scenario B: shared memory across fresh runs and concurrent agents on the same bundle
    run1_remembered_key: str
    run2_found_run1_decision: bool
    run2_read_run1_text: bool
    run2_remembered_key: str
    parallel_keys_found: list[str]
    check_problems: list[Any] = field(default_factory=list)
    model_calls: int = 0


def _tool_text(result: Any) -> str:
    return "".join(getattr(block, "text", "") for block in result.content)


async def run_scenario_a_readonly(wiki: Wiki, docs_count: int, full_docs_chars: int) -> dict[str, Any]:
    """Scenario A: read-only selective retrieval over MCP using the task's own words, with full overhead accounting."""
    from mcp import Client

    from llmw2.memory import Memory

    memory = Memory(lambda: wiki)
    try:
        async with Client(memory.server) as client:
            tools_res = await client.list_tools()
            tools = tools_res.tools
            all_schema = json.dumps([t.model_dump(exclude_none=True) for t in tools], separators=(",", ":"))
            read_only_schema = json.dumps(
                [t.model_dump(exclude_none=True) for t in tools if t.name in READ_ONLY_TOOLS], separators=(",", ":")
            )
            workflow_schema = json.dumps(
                [t.model_dump(exclude_none=True) for t in tools if t.name in WORKFLOW_TOOLS], separators=(",", ":")
            )
            server_instructions = memory.server.instructions or ""

            # 1. Discover taxonomy once.
            folders_res = await client.call_tool("folders", {})
            assert not folders_res.is_error, _tool_text(folders_res)
            folders_payload = _tool_text(folders_res)
            folders_seen = [f["folder"] for f in folders_res.structured_content["result"]]

            # 2. Unfiltered search using ONLY the task's own words: hits span multiple domains.
            unfiltered_res = await client.call_tool("search", {"query": TASK_QUERY, "k": 5})
            assert not unfiltered_res.is_error, _tool_text(unfiltered_res)
            unfiltered_data = unfiltered_res.structured_content["result"]
            unfiltered_hits = [h["path"] for h in unfiltered_data]
            unfiltered_domains = sorted({p.split("/")[0] for p in unfiltered_hits if "/" in p})

            # 3. Filtered search with `where={"domain": "billing"}` (populated by LocalFolderSource's `fields` callback).
            filtered_res = await client.call_tool("search", {"query": TASK_QUERY, "k": 5, "where": {"domain": "billing"}})
            assert not filtered_res.is_error, _tool_text(filtered_res)
            search_payload = _tool_text(filtered_res)
            filtered_data = filtered_res.structured_content["result"]
            filtered_hits = [h["path"] for h in filtered_data]
            search_passages_count = sum(len(h.get("passages", [])) for h in filtered_data)

            # 4. Read only the top note(s) that match the task, capped by MAX_NOTES_READ.
            notes_read: list[str] = []
            read_payloads: list[str] = []
            for hit in filtered_data[:MAX_NOTES_READ]:
                preview = f"{hit.get('title', '')} {hit.get('summary', '')}".lower()
                if "webhook" not in preview:
                    continue
                note_res = await client.call_tool("read_note", {"path": hit["path"]})
                assert not note_res.is_error, _tool_text(note_res)
                notes_read.append(hit["path"])
                read_payloads.append(_tool_text(note_res))
    finally:
        memory.close()

    step_reply_chars = len(folders_payload) + len(search_payload) + sum(len(p) for p in read_payloads)
    fixed_all = len(all_schema) + len(server_instructions) + len(AGENT_INSTRUCTIONS)
    fixed_restricted = len(read_only_schema) + len(server_instructions) + len(AGENT_INSTRUCTIONS)
    total_all = fixed_all + step_reply_chars
    total_restricted = fixed_restricted + step_reply_chars
    avg_doc = max(1, round(full_docs_chars / max(1, docs_count)))

    return {
        "folders_seen": folders_seen,
        "unfiltered_hits": unfiltered_hits,
        "unfiltered_domains": unfiltered_domains,
        "filtered_hits": filtered_hits,
        "search_passages_count": search_passages_count,
        "notes_read": notes_read,
        "tool_count_all": len(tools),
        "all_tools_schema_chars": len(all_schema),
        "read_only_schema_chars": len(read_only_schema),
        "workflow_schema_chars": len(workflow_schema),
        "server_instructions_chars": len(server_instructions),
        "agent_instructions_chars": len(AGENT_INSTRUCTIONS),
        "step_reply_chars": step_reply_chars,
        "total_all_tools_chars": total_all,
        "total_restricted_chars": total_restricted,
        "saved_all_tools_pct": round(100.0 * (1.0 - total_all / max(1, full_docs_chars)), 1),
        "saved_restricted_pct": round(100.0 * (1.0 - total_restricted / max(1, full_docs_chars)), 1),
        "saved_marginal_step_pct": round(100.0 * (1.0 - step_reply_chars / max(1, full_docs_chars)), 1),
        "breakeven_all_tools_docs": math.ceil(total_all / avg_doc),
        "breakeven_restricted_docs": math.ceil(total_restricted / avg_doc),
        "avg_doc_chars": avg_doc,
    }


async def run_scenario_b_shared_memory(bundle: Path, cited_notes: list[str]) -> dict[str, Any]:
    """Scenario B: multi-step and concurrent agents sharing one wiki across fresh runs via MCP."""
    from mcp import Client

    from llmw2.memory import Memory

    run1_key = "decision-billing-webhook-consumer"
    run2_key = "decision-webhook-dlq-alerting"
    cited = ", ".join(f"[{p}]" for p in cited_notes)

    # Run 1 (Agent A): fresh session writes a durable decision via MCP `remember` and exits.
    with Wiki(WikiConfig(bundle=bundle, mode="classic", mcp=True), steps=make_steps(), author="agent-a") as wiki_a:
        mem_a = Memory(lambda: wiki_a)
        try:
            async with Client(mem_a.server) as client_a:
                res1 = await client_a.call_tool(
                    "remember",
                    {
                        "title": "Billing webhook consumer plan",
                        "key": run1_key,
                        "text": (
                            f"Billing webhook consumer plan (from {cited}): verify X-Billing-Signature with "
                            "constant-time HMAC-SHA256 and 300s timestamp window; store event_id in a unique-indexed "
                            "table inside the ledger transaction to return HTTP 200 on duplicates."
                        ),
                    },
                )
                assert not res1.is_error, _tool_text(res1)
        finally:
            mem_a.close()

    # Run 2 (Agent B): brand-new Wiki + fresh MCP session starts with zero chat history, finds Agent A's decision
    # immediately via `search`, reads it with `read_note`, and saves a follow-up decision.
    with Wiki(WikiConfig(bundle=bundle, mode="classic", mcp=True), steps=make_steps(), author="agent-b") as wiki_b:
        mem_b = Memory(lambda: wiki_b)
        try:
            async with Client(mem_b.server) as client_b:
                found_res = await client_b.call_tool("search", {"query": "Billing webhook consumer plan", "k": 3})
                assert not found_res.is_error, _tool_text(found_res)
                found_hits = found_res.structured_content["result"]
                run2_found = bool(found_hits) and any("webhook consumer" in h.get("title", "").lower() for h in found_hits)
                target_path = next(h["path"] for h in found_hits if "webhook consumer" in h.get("title", "").lower())

                read_res = await client_b.call_tool("read_note", {"path": target_path})
                assert not read_res.is_error, _tool_text(read_res)
                run2_read_ok = "X-Billing-Signature" in _tool_text(read_res) and "event_id" in _tool_text(read_res)

                res2 = await client_b.call_tool(
                    "remember",
                    {
                        "title": "Webhook DLQ alert thresholds",
                        "key": run2_key,
                        "text": (
                            "Follow-up to Billing webhook consumer plan: page on-call when billing_webhook_dlq "
                            "exceeds 25 events in 10 minutes and cap manual replay batches at 50 events/s."
                        ),
                    },
                )
                assert not res2.is_error, _tool_text(res2)
        finally:
            mem_b.close()

    # Concurrent agents (Agent C and Agent D) reading and writing in parallel on the same bundle.
    async def concurrent_worker(agent_name: str, key: str, title: str, text: str) -> None:
        with Wiki(WikiConfig(bundle=bundle, mode="classic", mcp=True), steps=make_steps(), author=agent_name) as w:
            mem = Memory(lambda: w)
            try:
                async with Client(mem.server) as client:
                    s = await client.call_tool("search", {"query": "webhook consumer", "k": 3})
                    assert not s.is_error, _tool_text(s)
                    r = await client.call_tool("remember", {"title": title, "key": key, "text": text})
                    assert not r.is_error, _tool_text(r)
            finally:
                mem.close()

    p1 = ("decision-parallel-canary", "Webhook canary rollout guard", "Enable webhook consumer canary at 5% traffic for 15 minutes.")
    p2 = ("decision-parallel-metrics", "Webhook consumer RED metrics", "Export webhook_delivery_duration_ms and duplicate_event_total.")
    await asyncio.gather(
        concurrent_worker("agent-c", *p1),
        concurrent_worker("agent-d", *p2),
    )

    # Final verification pass: drain every queued decision and check integrity.
    with Wiki(WikiConfig(bundle=bundle, mode="classic", mcp=True), steps=make_steps()) as verifier:
        verifier.drain(timeout=30)
        parallel_found = [
            key
            for key, query in (
                (run1_key, "Billing webhook consumer plan"),
                (run2_key, "Webhook DLQ alert thresholds"),
                (p1[0], "Webhook canary rollout guard"),
                (p2[0], "Webhook consumer RED metrics"),
            )
            if verifier.search(query, k=1)
        ]
        problems = verifier.check()
        model_calls = verifier.usage.llm.calls + verifier.usage.classifier.calls

    return {
        "run1_remembered_key": run1_key,
        "run2_found_run1_decision": run2_found,
        "run2_read_run1_text": run2_read_ok,
        "run2_remembered_key": run2_key,
        "parallel_keys_found": parallel_found,
        "check_problems": problems,
        "model_calls": model_calls,
    }


def main(bundle: Path | None = None) -> WorkflowReport:
    if importlib.util.find_spec("mcp") is None:
        sys.exit("this example needs the mcp extra: pip install 'llmwiki2[mcp]'")
    root = bundle or Path(tempfile.mkdtemp(prefix="llmw2-mcp-workflow-"))
    docs_dir = root / "source-docs"
    wiki_dir = root / "wiki"

    # Build a real folder of 48 Markdown files and import it via LocalFolderSource + sync.
    full_docs_chars = write_docs_folder(docs_dir)
    docs_count = len(CORE_DOCS) + len(EXTRA_TOPICS)
    # LocalFolderSource's `fields` callback tags each file with its top-level subfolder so `where={"domain": ...}` works.
    source = LocalFolderSource(docs_dir, fields=lambda rel: {"domain": rel.parts[0]} if len(rel.parts) > 1 else {})

    with Wiki(WikiConfig(bundle=wiki_dir, mode="classic", mcp=True), steps=make_steps(), author="docs-sync") as wiki:
        wiki.init()
        sync(wiki, source, concurrency=1)
        wiki.build_index()
        part_a = asyncio.run(run_scenario_a_readonly(wiki, docs_count, full_docs_chars))

    part_b = asyncio.run(run_scenario_b_shared_memory(wiki_dir, part_a["notes_read"]))

    report = WorkflowReport(
        docs_count=docs_count,
        full_docs_chars=full_docs_chars,
        **part_a,
        **part_b,
    )

    print("== Scenario A: Read-only selective retrieval on an imported docs folder ==")
    print(f"Task:               {TASK}")
    print(f"Query (task words): {TASK_QUERY!r}")
    print(f"Source folder:      {report.docs_count} Markdown files ({report.full_docs_chars:,} chars, avg {report.avg_doc_chars:,}/file)")
    print(f"Unfiltered search:  {len(report.unfiltered_hits)} hits across domains {report.unfiltered_domains}")
    print(f"Filtered (billing): {report.filtered_hits} ({report.search_passages_count} source passage(s) returned)")
    print(f"Notes read:         {report.notes_read} (cap: {MAX_NOTES_READ})")
    print("\nHonest context accounting (characters):")
    print(f"  Full source folder pasted into prompt:             {report.full_docs_chars:7,}")
    print(
        f"  MCP step replies (folders + search + read_note):   "
        f"{report.step_reply_chars:7,}  ({report.saved_marginal_step_pct}% less per step)"
    )
    print(f"  Fixed: server instructions + CLAUDE.md block:      {report.server_instructions_chars + report.agent_instructions_chars:7,}")
    print(f"  Fixed: {report.tool_count_all} tool schemas (all tools preloaded):     {report.all_tools_schema_chars:7,}")
    print(f"  Fixed: 4 read-only tool schemas (restricted):      {report.read_only_schema_chars:7,}")
    print(
        f"  Turn 1 total (all {report.tool_count_all} tools preloaded):             "
        f"{report.total_all_tools_chars:7,}  ({report.saved_all_tools_pct}% less; break-even ~{report.breakeven_all_tools_docs} docs)"
    )
    print(
        f"  Turn 1 total (4 read-only tools / deferred):       "
        f"{report.total_restricted_chars:7,}  ({report.saved_restricted_pct}% less; break-even ~{report.breakeven_restricted_docs} docs)"
    )

    print("\n== Scenario B: Shared memory across fresh and parallel runs ==")
    print(f"  Run 1 (agent-a):  saved {report.run1_remembered_key!r} and exited")
    print(
        f"  Run 2 (agent-b):  found Run 1 decision={report.run2_found_run1_decision}, "
        f"read={report.run2_read_run1_text}, saved {report.run2_remembered_key!r}"
    )
    print(f"  Parallel + drain: {len(report.parallel_keys_found)}/4 decisions verified ({report.parallel_keys_found})")
    print(f"  Integrity:        wiki.check() = {report.check_problems} | model calls: {report.model_calls}")

    print("\n== Wire an agentic CLI or shared CI server ==")
    print(f"  llmwiki2 --bundle {wiki_dir} index")
    print(f"  claude mcp add --scope project llm-wiki -- llmwiki2 --bundle {wiki_dir} mcp   # defers tool schemas by default")
    print(f"  OKF_MCP=1 OKF_MCP_MODELS=wiki llmwiki2 --bundle {wiki_dir} serve              # shared HTTP server at /mcp")
    return report


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else None)
