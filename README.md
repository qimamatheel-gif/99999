> الإصدار الحالي0.10.0 / API11: راجع UPDATE_0.10.0_AR.md في جذر المشروع أو مجلد server. الوثائق الأقدم سجل تاريخي.

> تحديث 0.9.1 / API10: راجع GEO_UPDATE_0.9.1_AR.md في جذر المشروع أو مجلد server للإعداد والاختبارات وحدود التسليم.

# Development server 0.9.0-dev.1 / API9

Additive field operations, geofence/overrides, ERP pricing delegation and protected attribution. Deploy on a test site only, migrate, and use the matching development client. See ../docs/development/DEV_REVIEW_AR.md in the full source archive. Earlier release notes below are historical.

# Van Sales API 0.8.4 — API8

Paired with Android 0.8.4 (versionCode9). Maintain the existing app name van_sales_api.

Authenticated diagnostic: /api/method/van_sales_api.connection.status. This module does not import the business API. It reports deployed app/API versions, missing package files/columns, and schema inspection failures without exposing SQL, passwords, CSRF or session tokens.

Incomplete bootstrap returns configured=false and a server_status report without querying business data. Financial save/submit/update routes enforce server readiness before mutation. There is no automatic DDL, data deletion, permission bypass, TLS bypass or CSRF bypass in the request path. The existing installation/migration hooks remain the only additive schema mechanism.

Upload the complete source tree. pyproject.toml belongs at repository root; preserve van_sales_api/van_sales_api/doctype and the controller/JSON files. Deploy the selected commit and migrate the site. Install the new APK first for partial-bootstrap cache protection. See GITHUB_UPLOAD_AR.md for Arabic recovery instructions and limits.

Existing features retained: per-user admin-controlled manual discount; Customer.default_price_list; quotations; encrypted local Android SQLite with UUID-preserving draft queue; print/barcode integrations.

راجع HOTFIX_0.8.4_AR.md لإصلاح bootstrap. التطبيق المتوافق: 0.8.2 / API 8.

راجع HOTFIX_0.8.4_AR.md لإصلاح نقل قيمة GET الفارغة من تطبيق 0.8.2.

## Server 0.8.5 / API 8
See THERMAL_QR_0.8.5_AR.md for registered Phase 1 QR provider support. Android 0.8.2 remains compatible.
