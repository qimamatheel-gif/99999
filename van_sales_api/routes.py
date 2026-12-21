"""Materialized daily plans; history and any plan that has started are immutable to regeneration."""

import hashlib
import json
import re
from datetime import timedelta
import frappe
from frappe import _
from frappe.utils import getdate, nowdate

DAY_NAMES = [
    ("monday", "الاثنين", "الإثنين", "اثنين"),
    ("tuesday", "الثلاثاء", "ثلاثاء"),
    ("wednesday", "الأربعاء", "الاربعاء", "اربعاء"),
    ("thursday", "الخميس", "خميس"),
    ("friday", "الجمعة", "الجمعه", "جمعة"),
    ("saturday", "السبت", "سبت"),
    ("sunday", "الأحد", "الاحد", "احد"),
]


def weekdays(value):
    """Named weekdays only; ambiguous numeric encodings must not schedule the wrong day."""
    if not value:
        return set()
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
            value = parsed if isinstance(parsed, list) else value
        except ValueError:
            pass
    tokens = value if isinstance(value, list) else re.split(r"[,،;؛\n|/]+", str(value))
    return {
        i
        for token in tokens
        for i, aliases in enumerate(DAY_NAMES)
        if str(token).strip().lower() in aliases
    }


DEFAULT_FIELDS = {
    "visit_day_field": "custom_mobile_visit_day",
    "visit_enabled_field": "custom_mobile_visit_enabled",
    "visit_frequency_field": "custom_mobile_visit_frequency",
    "visit_sequence_field": "custom_mobile_visit_sequence",
}


def source_fields(config):
    return {key: config.get(key) or value for key, value in DEFAULT_FIELDS.items()}


def validate_route_settings(config):
    if not config.get("auto_routes_enabled"):
        return
    meta = frappe.get_meta("Customer")
    values = source_fields(config)
    if config.get("route_field"):
        values["route_field"] = config.route_field
    for key, name in values.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or not meta.has_field(
            name
        ):
            frappe.throw(_("اسم حقل العميل غير موجود في إعدادات الزيارات: ") + name)
        field = meta.get_field(name)
        allowed = (
            ("Check",)
            if key == "visit_enabled_field"
            else (
                "Data",
                "Select",
                "Link",
                "Small Text",
                "Text",
                "Long Text",
                "Autocomplete",
            )
        )
        if field.fieldtype not in allowed:
            frappe.throw(_("نوع حقل العميل غير متوافق مع إعداد الزيارات: ") + name)


def check_assigned_customer(config, customer):
    if not config.get("customer_group"):
        frappe.throw(_("حدد مجموعة عملاء المندوب"))
    group = frappe.get_doc("Customer Group", config.customer_group)
    child = frappe.get_doc("Customer Group", customer.customer_group)
    if not (group.lft <= child.lft and child.rgt <= group.rgt):
        frappe.throw(_("عميل خارج مجموعة المندوب"), frappe.PermissionError)
    if not frappe.has_permission("Customer", "read", doc=customer, user=config.user):
        frappe.throw(_("المندوب لا يملك صلاحية قراءة العميل"), frappe.PermissionError)


def assigned_customers(config):
    validate_route_settings(config)
    if not config.get("customer_group"):
        frappe.throw(_("حدد مجموعة عملاء المندوب"))
    group = frappe.get_doc("Customer Group", config.customer_group)
    groups = frappe.get_all(
        "Customer Group",
        filters={"lft": [">=", group.lft], "rgt": ["<=", group.rgt]},
        pluck="name",
        limit_page_length=0,
    )
    groups = list(dict.fromkeys([config.customer_group] + groups))
    fields = source_fields(config)
    selected = list(fields.values())
    if config.get("route_field"):
        selected.append(config.route_field)
    meta = frappe.get_meta("Customer")
    for name in (
        config.get("latitude_field") or "latitude",
        config.get("longitude_field") or "longitude",
    ):
        if meta.has_field(name):
            selected.append(name)
    rows = frappe.get_all(
        "Customer",
        filters={
            "customer_group": ["in", groups],
            "disabled": 0,
            fields["visit_enabled_field"]: 1,
        },
        fields=list(
            dict.fromkeys(["name", "customer_name", "customer_group"] + selected)
        ),
        order_by="name asc",
        limit_page_length=10001,
    )
    if len(rows) > 10000:
        frappe.throw(_("قسم مجموعة المندوب إلى نطاق أصغر قبل إنشاء الخطة"))
    permitted = []
    for row in rows:
        if (
            config.get("route_filter")
            and config.get("route_field")
            and row.get(config.route_field) != config.route_filter
        ):
            continue
        if frappe.has_permission(
            "Customer",
            "read",
            doc=frappe.get_doc("Customer", row.name),
            user=config.user,
        ):
            if not weekdays(row.get(fields["visit_day_field"])):
                frappe.throw(_("أدخل يوم زيارة معروف للعميل: ") + row.name)
            permitted.append(row)
    return permitted


def is_due(row, config, day):
    fields = source_fields(config)
    if not row.get(fields["visit_enabled_field"]):
        return False
    if day.weekday() not in weekdays(row.get(fields["visit_day_field"])):
        return False
    frequency = (
        str(row.get(fields["visit_frequency_field"]) or "Weekly").strip().lower()
    )
    occurrence = (day.day - 1) // 7 + 1
    if frequency in ("weekly", "أسبوعي", "اسبوعي", "أسبوعياً", "اسبوعيا"):
        return True
    if frequency in (
        "twice monthly",
        "twice a month",
        "مرتين شهريًا",
        "مرتين شهريا",
        "مرتين في الشهر",
    ):
        cycle = str(row.get(fields["visit_sequence_field"]) or "").strip().upper()
        if cycle not in ("A", "B"):
            frappe.throw(
                _("اختر Visit Sequence بالقيمة A أو B للعميل ذي الزيارتين الشهريتين: ")
                + row.name
            )
        return occurrence in ((1, 3) if cycle == "A" else (2, 4))

    if frequency in ("monthly", "شهري", "شهريًا", "شهريا"):
        return occurrence == 1
    frappe.throw(_("تكرار زيارة غير معروف للعميل: ") + row.name)


def geographic_order(rows, config):
    from van_sales_api.field_ops import distance_meters

    lat = config.get("latitude_field") or "latitude"
    lon = config.get("longitude_field") or "longitude"

    def point(row):
        try:
            a, b = float(row.get(lat)), float(row.get(lon))
            distance_meters(a, b, a, b)
            return a, b
        except (ValueError, TypeError):
            return None

    # Visit Sequence is the A/B month cycle, never a numeric stop priority.
    points = {row.name: point(row) for row in rows}
    groups = {}
    for row in rows:
        groups.setdefault(row.customer_group, []).append(row)
    result = []
    previous = None
    for key in sorted(groups):
        pending = sorted(groups[key], key=lambda row: row.name)
        while pending:
            if previous is None:
                chosen = min(
                    pending,
                    key=lambda row: (
                        points[row.name] is None,
                        points[row.name] or (0, 0),
                        row.name,
                    ),
                )
            else:
                chosen = min(
                    pending,
                    key=lambda row: (
                        (
                            distance_meters(*previous, *points[row.name])
                            if points[row.name]
                            else float("inf")
                        ),
                        row.name,
                    ),
                )
            result.append(chosen)
            pending.remove(chosen)
            previous = points[chosen.name] or previous

    return result


def route_key(config, day):
    return hashlib.sha256(f"{config.user}|{config.company}|{day}".encode()).hexdigest()


def refresh_plans(config, first=None, last=None, existing_only=False):
    """One immutable snapshot for today. Never materialize future dates."""
    if not config.get("auto_routes_enabled"):
        return 0
    today = getdate(nowdate())
    if (first is not None and getdate(first) != today) or (
        last is not None and getdate(last) != today
    ):
        frappe.throw(_("يتم إنشاء خطة اليوم فقط عند بداية اليوم"))
    key = route_key(config, today)
    with frappe.cache.lock("van-sales:route:" + key, timeout=600, blocking_timeout=10):
        # Hold this SQL lock to commit so concurrent workers cannot race uncommitted snapshots.
        frappe.db.sql(
            "select name from `tabMobile Sales Settings` where name=%s for update",
            (config.user,),
        )
        names = frappe.get_all(
            "Mobile Route",
            filters={"route_key": key},
            pluck="name",
            limit_page_length=1,
        )
        if names:
            route = frappe.get_doc("Mobile Route", names[0])
            if (
                not route.get("auto_generated")
                or int(route.get("plan_version") or 0) >= 11
                or frappe.db.exists("Mobile Visit", {"route": route.name})
            ):
                return 0
        elif existing_only:
            return 0
        else:
            route = frappe.get_doc(
                dict(
                    doctype="Mobile Route",
                    user=config.user,
                    company=config.company,
                    route_date=today,
                    route_key=key,
                    auto_generated=1,
                    sort_mode="System",
                )
            )
        rows = [r for r in assigned_customers(config) if is_due(r, config, today)]
        fields = source_fields(config)
        route.set(
            "stops",
            [
                dict(
                    customer=r.name,
                    source_route=r.get(config.get("route_field")) or r.customer_group,
                    visit_sequence=r.get(fields["visit_sequence_field"]) or "",
                    customer_group=r.customer_group,
                )
                for r in geographic_order(rows, config)
            ],
        )
        route.plan_version = 11
        trusted = getattr(frappe.local, "van_sales_route_objects", None) or set()
        trusted.add(id(route))
        frappe.local.van_sales_route_objects = trusted
        try:
            route.save(ignore_permissions=True)
        finally:
            trusted.discard(id(route))
        return 1


@frappe.whitelist(methods=["POST"])
def prepare_day_route(day=None):
    # Compatibility read-only endpoint; opening a phone screen never creates a plan.
    from van_sales_api.field_ops import api, profile

    api().auth()
    profile()
    return {"changed": 0}


def scheduled_routes():
    for name in frappe.get_all(
        "Mobile Sales Settings",
        filters={"auto_routes_enabled": 1},
        pluck="name",
        limit_page_length=0,
    ):
        try:
            refresh_plans(frappe.get_doc("Mobile Sales Settings", name))
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title="Van Sales midnight routes")
