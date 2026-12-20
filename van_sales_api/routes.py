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
    return {i for token in tokens for i, aliases in enumerate(DAY_NAMES)
            if str(token).strip().lower() in aliases}


def validate_route_settings(config):
    if not config.get("auto_routes_enabled"):
        return
    meta = frappe.get_meta("Customer")
    for key in ("route_field", "visit_day_field"):
        name = config.get(key)
        if not name or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or not meta.has_field(name):
            frappe.throw(_("حدد اسم حقل العميل الموجود فعليًا في إعدادات خطوط السير: ") + key)
        field = meta.get_field(name)
        if field.fieldtype not in ("Data", "Select", "Link", "Small Text", "Text", "Long Text", "Autocomplete"):
            frappe.throw(_("حقل خط السير أو يوم الزيارة يجب أن يكون نصًا أو اختيارًا أو رابطًا"))
    try:
        days = float(config.get("route_horizon_days") or 30)
        if days != int(days) or not 1 <= days <= 90:
            raise ValueError()
    except (ValueError, TypeError):
        frappe.throw(_("أفق التخطيط يجب أن يكون من يوم إلى 90 يومًا"))


def check_assigned_customer(config, customer):
    # Customer-group boundary belongs to the target rep, not the current administrator.
    group_name = config.get("customer_group")
    if not group_name:
        frappe.throw(_("حدد مجموعة عملاء المندوب قبل توليد خطة أو إصدار تجاوز"))
    group = frappe.get_doc("Customer Group", group_name)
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
    groups = frappe.get_all("Customer Group", filters={"lft": [">=", group.lft], "rgt": ["<=", group.rgt]}, pluck="name", limit_page_length=0)
    rows = frappe.get_all("Customer", filters={"customer_group": ["in", groups], "disabled": 0},
        fields=list(dict.fromkeys(["name", "customer_name", "customer_group", config.route_field, config.visit_day_field])),
        order_by="name asc", limit_page_length=10001)
    if len(rows) > 10000:
        frappe.throw(_("مجموعة العملاء كبيرة؛ قسمها إلى مجموعات مندوبي المبيعات"))
    selected = []
    for row in rows:
        if config.get("route_filter") and row.get(config.route_field) != config.route_filter:
            continue
        if frappe.has_permission("Customer", "read", doc=frappe.get_doc("Customer", row.name), user=config.user):
            if row.get(config.visit_day_field) and not weekdays(row.get(config.visit_day_field)):
                frappe.throw(_("قيمة يوم الزيارة غير معروفة على العميل: ") + row.name)
            selected.append(row)
    return selected


def route_key(config, day):
    return hashlib.sha256(f"{config.user}|{config.company}|{day}".encode()).hexdigest()


def refresh_plans(config, first=None, last=None, existing_only=False):
    if not config.get("auto_routes_enabled"):
        return 0
    today = getdate(nowdate())
    first = max(getdate(first or today), today)
    last = getdate(last or (today + timedelta(days=int(config.get("route_horizon_days") or 30))))
    if (last-first).days > 90:
        frappe.throw(_("فترة التخطيط تتجاوز 90 يومًا"))
    if first == last:
        names = frappe.get_all("Mobile Route", filters={"route_key": route_key(config, first)}, pluck="name", limit_page_length=1)
        if names:
            route = frappe.get_doc("Mobile Route", names[0])
            if first <= today or not route.get("auto_generated") or frappe.db.exists("Mobile Visit", {"route": route.name}):
                return 0
    rows = assigned_customers(config)
    changed = 0
    for offset in range(max(0, (last-first).days+1)):
        day = first + timedelta(days=offset)
        key = route_key(config, day)
        with frappe.cache.lock("van-sales:route:"+key, timeout=600, blocking_timeout=10):
            names = frappe.get_all("Mobile Route", filters={"route_key": key}, pluck="name", limit_page_length=1)
            if names:
                route = frappe.get_doc("Mobile Route", names[0])
                if not route.get("auto_generated") or day <= today:
                    continue
                if frappe.db.exists("Mobile Visit", {"route": route.name}):
                    continue
            elif existing_only:
                continue
            else:
                route = frappe.get_doc(dict(doctype="Mobile Route", user=config.user, company=config.company,
                    route_date=day, route_key=key, auto_generated=1, sort_mode="System"))
            stops = [dict(customer=row.name, source_route=row.get(config.route_field) or "") for row in rows
                     if day.weekday() in weekdays(row.get(config.visit_day_field))]
            stops.sort(key=lambda row: (row["source_route"], row["customer"]))
            previous = [(row.customer, row.get("source_route") or "") for row in (route.get("stops") or [])]
            if names and previous == [(row["customer"], row["source_route"]) for row in stops]:
                continue
            route.set("stops", stops)
            # Python object identity cannot be supplied through REST document flags.
            trusted = getattr(frappe.local, "van_sales_route_objects", None) or set()
            trusted.add(id(route)); frappe.local.van_sales_route_objects = trusted
            try:
                route.save(ignore_permissions=True)
            finally:
                trusted.discard(id(route))
            changed += 1
    return changed


@frappe.whitelist(methods=["POST"])
def prepare_day_route(day=None):
    from van_sales_api.field_ops import profile, api
    api().auth()
    config = profile()
    target = getdate(day or nowdate())
    if target < getdate(nowdate()) or target > getdate(nowdate()) + timedelta(days=90):
        return {"changed": 0}
    return {"changed": refresh_plans(config, target, target)}


def scheduled_routes():
    for name in frappe.get_all("Mobile Sales Settings", filters={"auto_routes_enabled": 1}, pluck="name", limit_page_length=0):
        try:
            refresh_plans(frappe.get_doc("Mobile Sales Settings", name))
            frappe.db.commit()
        except Exception:
            frappe.db.rollback()
            frappe.log_error(title="Van Sales daily routes")


def customer_updated(doc, method=None):
    previous = doc.get_doc_before_save()
    for name in frappe.get_all("Mobile Sales Settings", filters={"auto_routes_enabled": 1}, pluck="name", limit_page_length=0):
        config = frappe.get_doc("Mobile Sales Settings", name)
        keys = (config.get("route_field"), config.get("visit_day_field"), "customer_group", "disabled")
        if not previous or any(key and doc.get(key) != previous.get(key) for key in keys):
            # Transactional: customer edit and regenerated future plans succeed together.
            tomorrow = getdate(nowdate()) + timedelta(days=1)
            refresh_plans(config, tomorrow)


def settings_updated(doc, method=None):
    if doc.get("auto_routes_enabled"):
        refresh_plans(doc, getdate(nowdate()) + timedelta(days=1))
