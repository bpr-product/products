# Private feature extraction — authorization required

Do not publish, distribute or treat this as an open-source project. The original source contains explicit proprietary and copyright notices, which are retained. No new license or ownership claim is made.

## Scope
- AI assistant: React chat screens, navigation client, session context, Java chat API and credential adapter. The separate live navigation-agent implementation is not in these archives.
- QuickBooks: React integration workspace, callback, API clients, Python OAuth, import/export, sync jobs, accounting and time service modules, Java credential adapters and focused mapping classes.
- EagleView: measurement API, report/order service, product configs and UI client, measurement resolution helper and a focused adapted order/status/report panel. General asset and bid screens are intentionally excluded because they contain other product features.
- ABC Supply: React connection/catalog screens, Python OAuth/catalog/import API and optional POC ordering files. The POC is not mounted by default.

## Snapshot and changes
The main source snapshot is dated 2026-09-22; the separate 2026-09-21 POC-only additions are retained without replacing the main snapshot. No source-control history is available to verify individual authorship or latest commits.

Company-specific names were generalized in paths, identifiers, and non-legal text; original legal notices are unchanged. Renaming serialized keys, environment variable names and Java namespaces is a compatibility change. Do not deploy against an existing database or API until contracts are reviewed.

SQL dumps, real environment files, unrelated integrations, full application shells, internal documentation, deployment manifests, binary assets and caches are excluded. Literal tenant-like IDs and non-example email addresses were replaced. The gateway was trimmed to exclude unrelated calendar, reset and webhook routes.

## Validation and limitations
This is a source review collection, not an independently runnable application. The React code references omitted host UI/session/config/API dependencies and the Java code references omitted platform modules. The Python code requires service/customer databases and provider credentials, and is not verified against live endpoints. No actual client credentials are supplied. A targeted credential-pattern scan and Python AST parse were performed; they do not establish that the source is free of sensitive information. A manual legal, security and dependency review is required before any release.

Optional payroll/project diagnostic routes and one test were removed because their underlying implementations are absent from the input archives.

Python parse errors: none
