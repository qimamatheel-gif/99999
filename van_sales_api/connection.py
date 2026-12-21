"""Small authenticated diagnostic, independent of the business API imports."""

from pathlib import Path
import frappe
from frappe import _
from van_sales_api import API_VERSION, __version__

REQUIRED_COLUMNS = {
    "Mobile Request": (
        "request_key",
        "request_user",
        "payload_hash",
        "document_type",
        "document_name",
        "abandoned",
    ),
    "Mobile Sales Settings": (
        "user",
        "company",
        "customer_group",
        "warehouse",
        "allow_manual_discount",
        "target_warehouse",
        "price_list",
        "tax_template",
        "mode_of_payment",
        "update_stock",
        "latitude_field",
        "longitude_field",
        "settings_pin",
    ),
    "Sales Invoice": ("custom_mobile_quotation", "custom_mobile_manual_discount"),
    "Quotation": ("custom_mobile_manual_discount",),
}
REQUIRED_FILES = (
    "api.py",
    "settings.py",
    "customer_scope.py",
    "customer_pricing.py",
    "mobile_documents.py",
    "sales_features.py",
    "install.py",
    "item_batch.py",
    "validation.py",
    "mobile_reports.py",
    "thermal_data.py",
    "amount_words.py",
    "hooks.py",
    "modules.txt",
    "van_sales_api/doctype/mobile_request/mobile_request.py",
    "van_sales_api/doctype/mobile_sales_settings/mobile_sales_settings.py",
    "van_sales_api/doctype/mobile_request/mobile_request.json",
    "van_sales_api/doctype/mobile_sales_settings/mobile_sales_settings.json",
)

# New field-operation tables must be migrated before API9 is usable.
REQUIRED_COLUMNS["Mobile Sales Settings"] += (
    "geofence_enabled",
    "geofence_radius",
    "geofence_accuracy",
    "override_minutes",
    "auto_routes_enabled",
    "route_field",
    "visit_day_field",
    "route_filter",
    "route_horizon_days",
)
for dt in ("Sales Invoice", "Payment Entry"):
    REQUIRED_COLUMNS[dt] = REQUIRED_COLUMNS.get(dt, ()) + ("custom_mobile_user",)
for dt, cols in {
    "Mobile Route": (
        "user",
        "company",
        "route_date",
        "route_key",
        "sort_mode",
        "auto_generated",
    ),
    "Mobile Route Stop": ("customer", "source_route"),
    "Mobile Visit": (
        "user",
        "company",
        "event_id",
        "route",
        "customer",
        "result",
        "summary",
        "device_finished_at",
        "sold",
        "collected",
    ),
    "Mobile Geo Override": (
        "user",
        "company",
        "customer",
        "operation",
        "expires_at",
        "salt",
        "digest",
        "used",
        "allow_reuse",
        "revoked",
        "use_count",
    ),
    "Mobile Field Audit": (
        "user",
        "company",
        "customer",
        "operation",
        "override_reference",
        "issued_by",
    ),
    "Mobile Monthly Target": (
        "user",
        "company",
        "month",
        "target_key",
        "sales_target",
        "collection_target",
    ),
}.items():
    REQUIRED_COLUMNS[dt] = cols
    slug = dt.lower().replace(" ", "_")
    REQUIRED_FILES += (
        f"van_sales_api/doctype/{slug}/{slug}.json",
        f"van_sales_api/doctype/{slug}/{slug}.py",
    )
REQUIRED_FILES += (
    "routes.py",
    "visit_reports.py",
    "field_ops.py",
    "pricing.py",
    "public/js/mobile_sales_settings.js",
)

for _report in ("mobile_visit_report", "mobile_geo_exceptions"):
    REQUIRED_FILES += tuple(
        f"van_sales_api/report/{_report}/{_report}.{ext}"
        for ext in ("py", "json", "js")
    )

REQUIRED_COLUMNS["Mobile Sales Settings"] += (
    "visit_enabled_field",
    "visit_frequency_field",
    "visit_sequence_field",
)
REQUIRED_COLUMNS["Mobile Route"] += ("plan_version",)
REQUIRED_COLUMNS["Mobile Geo Override"] += (
    "access_mode",
    "activated_at",
    "grant_expires_at",
    "grant_salt",
    "grant_digest",
    "session_hash",
)
REQUIRED_FILES += (
    "geo_access.py",
    "van_sales_api/page/mobile_geo_access/mobile_geo_access.json",
    "van_sales_api/page/mobile_geo_access/mobile_geo_access.js",
)

REQUIRED_COLUMNS["Customer"] = (
    "custom_mobile_visit_enabled",
    "custom_mobile_visit_day",
    "custom_mobile_visit_frequency",
    "custom_mobile_visit_sequence",
)

REQUIRED_COLUMNS["Mobile Visit"] += (
    "location_available",
    "finish_latitude",
    "finish_longitude",
    "finish_accuracy",
    "finish_location_available",
)


def schema_readiness():
    missing = []
    unavailable = []
    for doctype, fields in REQUIRED_COLUMNS.items():
        try:
            if not frappe.db.exists("DocType", doctype):
                missing.append(doctype)
                continue
            for field in fields:
                if not frappe.db.has_column(doctype, field):
                    missing.append(doctype + "." + field)
        except Exception:
            # Inspection failure cannot grant readiness; return no SQL or private paths.
            unavailable.append(doctype)
    root = Path(__file__).resolve().parent
    files = [name for name in REQUIRED_FILES if not (root / name).is_file()]
    return {
        "ready": not missing and not files and not unavailable,
        "missing_schema": missing,
        "missing_files": files,
        "unavailable_schema": unavailable,
    }


def require_server_ready():
    if not schema_readiness()["ready"]:
        frappe.throw(
            _(
                "إضافة السيرفر غير مكتملة أو لم يكتمل Migrate. افتح فحص الاتصال لمعرفة العناصر الناقصة"
            )
        )


@frappe.whitelist(methods=["GET"])
def status():
    if frappe.session.user == "Guest":
        frappe.throw(_("يرجى تسجيل الدخول"), frappe.AuthenticationError)
    return {
        "user": frappe.session.user,
        "api_version": API_VERSION,
        "app_version": __version__,
        **schema_readiness(),
    }
