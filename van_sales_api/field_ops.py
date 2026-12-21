"""Field operations scoped to the authenticated user and ERPNext customer permissions.

Device GPS is evidence, not attestation against a compromised Android device.
All internal writes below concern the explicitly scoped operational records only.
"""

import hashlib
import hmac
import json
import math
import secrets
import time
import uuid
from datetime import date, datetime, timedelta
import frappe
from frappe import _
from frappe.utils import flt, getdate, nowdate
from van_sales_api.settings import get_settings

OPS = ("invoice", "return", "receipt")
ADMIN_FIELDS = (
    "geofence_enabled",
    "geofence_radius",
    "geofence_accuracy",
    "override_minutes",
)


def api():
    from van_sales_api import api as module

    return module


def now():
    from frappe.utils import now_datetime

    return now_datetime()


def fail(message):
    frappe.throw(_(message), frappe.PermissionError)


def manager():
    api().auth()
    if "System Manager" not in frappe.get_roles():
        fail("هذه العملية متاحة للمسؤول فقط")


def profile(user=None):
    api().require_server_ready()
    user = user or frappe.session.user
    if user != frappe.session.user:
        manager()
    doc = frappe.get_doc("Mobile Sales Settings", user)
    return doc


def policy_number(doc, field, default):
    raw = doc.get(field)
    if raw is None or raw == "":
        return default
    try:
        value = float(raw)
        if not math.isfinite(value):
            raise ValueError()
        return value
    except (TypeError, ValueError):
        frappe.throw(_("إعداد سياسة الموقع غير صالح"))


def validate_policy(doc):
    if not 1 <= policy_number(doc, "geofence_radius", 60) <= 60:
        frappe.throw(_("نصف القطر يجب أن يكون من 1 إلى 60 مترًا"))
    if not 1 <= policy_number(doc, "geofence_accuracy", 25) <= 50:
        frappe.throw(_("دقة الموقع المقبولة يجب أن تكون من 1 إلى 50 مترًا"))
    minutes = policy_number(doc, "override_minutes", 15)
    if not 1 <= minutes <= 1440 or minutes != int(minutes):
        frappe.throw(_("مدة التجاوز يجب أن تكون دقائق صحيحة من 1 إلى 1440"))


def validate_admin_document(doc):
    if id(doc) in (getattr(frappe.local, "van_sales_route_objects", None) or set()):
        return
    manager()
    config = profile(doc.user)
    if doc.company != config.company:
        frappe.throw(_("الشركة لا تطابق إعدادات المندوب"))
    doc.user = config.user or doc.user
    if doc.doctype == "Mobile Route":
        doc.route_date = getdate(doc.route_date)
        seen = set()
        for row in doc.stops:
            if row.customer in seen:
                frappe.throw(_("العميل مكرر في خط السير"))
            seen.add(row.customer)
            customer = api().read_doc("Customer", row.customer)
            # Verify the target rep's group, not the administrator's group.
            if config.get("customer_group"):
                group = frappe.get_doc("Customer Group", config.customer_group)
                child = frappe.get_doc("Customer Group", customer.customer_group)
                if not (group.lft <= child.lft and child.rgt <= group.rgt):
                    frappe.throw(_("عميل خارج مجموعة المندوب"))
        doc.route_key = hashlib.sha256(
            f"{doc.user}|{doc.company}|{doc.route_date}".encode()
        ).hexdigest()
    else:
        if (
            getdate(doc.month).day != 1
            or flt(doc.sales_target) < 0
            or flt(doc.collection_target) < 0
        ):
            frappe.throw(_("أدخل أول يوم من الشهر وأهدافًا غير سالبة"))
        doc.target_key = hashlib.sha256(
            f"{doc.user}|{doc.company}|{getdate(doc.month)}".encode()
        ).hexdigest()


def distance_meters(lat1, lon1, lat2, lon2):
    coords = [float(v) for v in (lat1, lon1, lat2, lon2)]
    if not all(math.isfinite(v) for v in coords) or any(
        abs(coords[i]) > (90 if i % 2 == 0 else 180) for i in range(4)
    ):
        raise ValueError("Invalid coordinates")
    a, b, c, d = map(math.radians, coords)
    x = (
        math.sin((c - a) / 2) ** 2
        + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2
    )
    return 6371008.8 * 2 * math.asin(min(1, math.sqrt(x)))


def gps(context, max_accuracy=25):
    data = api().parse(context) if context else {}
    if not isinstance(data, dict):
        fail("بيانات الموقع غير صالحة")
    try:
        lat, lon, accuracy, epoch = (
            float(data[k]) for k in ("latitude", "longitude", "accuracy", "timestamp")
        )
        distance_meters(lat, lon, lat, lon)
        if not math.isfinite(accuracy) or not 0 < accuracy <= max_accuracy:
            fail("دقة GPS ضعيفة. انتظر في مكان مفتوح ثم أعد المحاولة")
        if not math.isfinite(epoch) or not -5 <= time.time() - epoch / 1000 <= 60:
            fail("الموقع قديم. اطلب موقعًا جديدًا قبل إتمام العملية")
        if data.get("mocked"):
            fail("الموقع التجريبي غير مقبول لإتمام العملية")
    except (KeyError, TypeError, ValueError):
        fail("تعذر الحصول على موقع صالح. فعّل الموقع الدقيق أو اطلب تجاوزًا مؤقتًا")
    return data


def audit(
    config,
    customer,
    operation,
    action,
    doc,
    location=None,
    reference=None,
    reason=None,
    distance=None,
    issued_by=None,
):
    location = location or {}
    entry = frappe.get_doc(
        dict(
            doctype="Mobile Field Audit",
            user=frappe.session.user,
            company=config.company,
            customer=customer,
            operation=operation,
            action=action + ":" + str(doc.flags.get("mobile_geo_stage") or "save"),
            document_type=doc.doctype,
            document_name=doc.name,
            override_reference=reference,
            issued_by=issued_by,
            reason=reason,
            latitude=location.get("latitude"),
            longitude=location.get("longitude"),
            accuracy=location.get("accuracy"),
            distance=distance,
            server_time=now(),
        )
    ).insert(ignore_permissions=True)
    doc.flags.mobile_geo_audit = entry.name
    doc.flags.mobile_geo_override = reference


def finalize_audit(doc):
    name = doc.flags.get("mobile_geo_audit")
    if name:
        frappe.db.set_value(
            "Mobile Field Audit", name, "document_name", doc.name, update_modified=False
        )
    reference = doc.flags.get("mobile_geo_override")
    if reference:
        frappe.db.set_value(
            "Mobile Geo Override",
            reference,
            "used_document",
            doc.name,
            update_modified=False,
        )


def pin_digest(salt, pin):
    from frappe.utils.password import get_encryption_key

    return hmac.new(
        get_encryption_key().encode(), f"{salt}:{pin}".encode(), hashlib.sha256
    ).hexdigest()


@frappe.whitelist(methods=["POST"])
def issue_override(user, customer=None, operation="all", reason=None, minutes=None):
    manager()
    frappe.throw(_("استخدم شاشة رمز تجاوز الموقع لإصدار رمز المستخدم من أربعة أرقام"))


def consume_override(config, customer, operation, context, doc):
    ref = str(context.get("override_reference") or "")
    from van_sales_api.settings import normalize_pin

    pin = normalize_pin(context.get("override_pin"))
    key = (
        "van-sales:geo-attempt:"
        + hashlib.sha256(f"{frappe.session.user}:{ref}".encode()).hexdigest()
    )
    with frappe.cache.lock(key, timeout=30, blocking_timeout=5):
        attempts = int(frappe.cache.get_value(key) or 0)
        if attempts >= 5:
            fail("محاولات تجاوز كثيرة. راجع المشرف لإصدار مرجع جديد")
        frappe.cache.set_value(key, attempts + 1, expires_in_sec=900)
        with frappe.cache.lock(
            "van-sales:override:" + hashlib.sha256(ref.encode()).hexdigest(),
            timeout=600,
            blocking_timeout=5,
        ):
            # SQL row lock remains held until the financial transaction commits.
            rows = frappe.db.sql(
                "select * from `tabMobile Geo Override` where name=%s for update",
                (ref,),
                as_dict=True,
            )
            if not rows:
                fail("مرجع التجاوز غير صالح")
            token = frappe.get_doc(dict(rows[0], doctype="Mobile Geo Override"))
            valid = (
                token.user == frappe.session.user
                and token.company == config.company
                and (not token.customer or token.customer == customer)
                and token.operation in (operation, "all")
                and not token.get("revoked")
                and (token.get("allow_reuse") or not token.used)
                and token.expires_at
                and now() < datetime.fromisoformat(str(token.expires_at))
            )
            if not valid or not hmac.compare_digest(
                pin_digest(token.salt, pin).encode(), str(token.digest).encode()
            ):
                fail("التجاوز غير صالح أو مستخدم أو منتهي الصلاحية")
            frappe.cache.set_value(key, 0, expires_in_sec=900)
            token.used = 1
            token.use_count = int(token.get("use_count") or 0) + 1
            token.used_at = now()
            token.used_document = doc.name
            trusted_override_write(token)
            audit(
                config,
                customer,
                operation,
                "override",
                doc,
                audit_point(context),
                ref,
                token.reason,
                issued_by=token.get("issued_by"),
            )


def guard(doc, context=None, stage="save"):
    """Called after an idempotency hit check, inside the financial DB transaction."""
    if doc.doctype not in ("Sales Invoice", "Payment Entry", "Mobile Visit"):
        return
    doc.flags.mobile_geo_stage = stage
    operation = (
        "visit"
        if doc.doctype == "Mobile Visit"
        else (
            "receipt"
            if doc.doctype == "Payment Entry"
            else "return" if doc.get("is_return") else "invoice"
        )
    )
    customer = doc.get("party") if operation == "receipt" else doc.get("customer")
    if operation == "receipt" and (
        doc.payment_type != "Receive" or doc.party_type != "Customer"
    ):
        return
    api().read_doc("Customer", customer)
    config = get_settings()
    if not config or not config.get("geofence_enabled"):
        checked_mobile(doc)
        return
    if config.company != doc.company:
        fail("شركة العملية لا تطابق إعداد المندوب")
    validate_policy(config)
    raw = api().parse(context) if context else {}
    if not isinstance(raw, dict):
        fail("بيانات الموقع غير صالحة")
    if raw.get("access_token"):
        from van_sales_api.geo_access import authorize

        authorize(config, customer, operation, raw, doc, record=stage != "preflight")
        checked_mobile(doc)
        return
    location = gps(raw, flt(config.get("geofence_accuracy")) or 25)
    point = customer_point(customer, config)
    if point.get("latitude") is None or point.get("longitude") is None:
        fail("لم يسجل المسؤول موقعًا صالحًا للعميل. راجع الموقع أو اطلب تجاوزًا مؤقتًا")
    distance = distance_meters(
        location["latitude"],
        location["longitude"],
        point["latitude"],
        point["longitude"],
    )
    radius = flt(config.get("geofence_radius")) or 60
    if not 1 <= radius <= 60:
        fail("إعداد النطاق الجغرافي غير صالح. راجع المسؤول")
    # Accuracy is checked separately; the requested radius is the measured distance.
    if distance > radius:
        fail(
            f'موقع العميل غير صحيح يرجى اجراء العملية من موقع العميل. المسافة {distance:.1f}م، النطاق {radius:.0f}م، دقة GPS ±{float(location["accuracy"]):.1f}م'
        )
    if stage != "preflight":
        audit(config, customer, operation, "inside", doc, location, distance=distance)
    checked_mobile(doc)


@frappe.whitelist()
def day_route(day=None):
    api().auth()
    config = profile()
    day = str(getdate(day or nowdate()))
    names = frappe.get_all(
        "Mobile Route",
        filters={
            "user": frappe.session.user,
            "company": config.company,
            "route_date": day,
        },
        pluck="name",
        limit_page_length=1,
    )
    if not names or getdate(day) > getdate(nowdate()):
        return {
            "company": config.company,
            "date": day,
            "route": None,
            "stops": [],
            "visits": [],
            "synced_at": str(now()),
        }
    route = frappe.get_doc("Mobile Route", names[0])
    stops = []
    for row in route.stops:
        try:
            details = api().customer_details(
                row.customer, config.company, include_balance=False
            )
        except frappe.PermissionError:
            continue
        point = customer_point(row.customer, config)
        stops.append(
            {
                "customer": details["name"],
                "customer_name": details["customer_name"],
                "idx": row.idx,
                "source_route": row.get("source_route"),
                "latitude": point.get("latitude"),
                "longitude": point.get("longitude"),
            }
        )
    visits = frappe.get_all(
        "Mobile Visit",
        filters={
            "user": frappe.session.user,
            "company": config.company,
            "route": route.name,
        },
        fields=[
            "name",
            "customer",
            "started_at",
            "finished_at",
            "result",
            "notes",
            "event_id",
            "route",
            "device_started_at",
            "device_finished_at",
            "summary",
            "sold",
            "collected",
        ],
        limit_page_length=0,
    )
    permitted = {row["customer"] for row in stops}
    visits = [v for v in visits if v.customer in permitted]
    return {
        "company": config.company,
        "date": day,
        "route": route.name,
        "sort_mode": route.sort_mode,
        "route_label": ", ".join(
            sorted({r.get("source_route") for r in stops if r.get("source_route")})
        ),
        "stops": stops,
        "visits": visits,
        "synced_at": str(now()),
    }


@frappe.whitelist(methods=["POST"])
def record_visit(event, location_context=None):
    redact_location_context()
    api().auth()
    event = api().parse(event)
    if not isinstance(event, dict):
        frappe.throw(_("زيارة غير صالحة"))
    try:
        identifier = str(uuid.UUID(str(event.get("event_id"))))
    except (ValueError, TypeError):
        frappe.throw(_("معرف زيارة غير صالح"))
    result = event.get("result")
    notes = str(event.get("notes") or "").strip()
    summary = str(event.get("summary") or "").strip()
    if result and (result not in ("Positive", "Negative") or not notes or not summary):
        frappe.throw(
            _("لإغلاق الزيارة اختر النتيجة واكتب الملاحظات وملخص ما تم تحقيقه")
        )
    if len(notes) > 2000 or len(summary) > 2000:
        frappe.throw(_("ملاحظات الزيارة أو ملخصها أطول من الحد المسموح"))
    config = profile()
    customer = event.get("customer")
    api().read_doc("Customer", customer)
    route = frappe.get_doc("Mobile Route", event.get("route"))
    if (
        route.user != frappe.session.user
        or route.company != config.company
        or customer not in [r.customer for r in route.stops]
    ):
        fail("الزيارة ليست ضمن خط السير المخصص لك")
    key = hashlib.sha256(f"{frappe.session.user}|{identifier}".encode()).hexdigest()
    with frappe.cache.lock("van-sales:visit:" + key, timeout=600, blocking_timeout=5):
        exists = frappe.db.exists("Mobile Visit", key)
        if exists:
            visit = frappe.get_doc("Mobile Visit", key)
            if visit.customer != customer or visit.route != route.name:
                fail("معرف الزيارة مستخدم لعملية مختلفة")
        else:
            point = event.get("location") or {}
            if config.get("geofence_enabled"):
                point = audit_point(
                    api().parse(location_context) if location_context else {}
                )
            if not isinstance(point, dict):
                frappe.throw(_("إحداثيات زيارة غير صالحة"))
            # Visits may be reported offline/without a fix; never count as financial GPS authorization.
            if point:
                try:
                    distance_meters(
                        point["latitude"],
                        point["longitude"],
                        point["latitude"],
                        point["longitude"],
                    )
                except (ValueError, KeyError, TypeError):
                    frappe.throw(_("إحداثيات زيارة غير صالحة"))
            visit = frappe.get_doc(
                dict(
                    doctype="Mobile Visit",
                    name=key,
                    event_id=identifier,
                    user=frappe.session.user,
                    company=config.company,
                    customer=customer,
                    route=route.name,
                    started_at=now(),
                    device_started_at=visit_time(event.get("device_started_at")),
                    offline=bool(event.get("offline")),
                    latitude=point.get("latitude"),
                    longitude=point.get("longitude"),
                    accuracy=point.get("accuracy"),
                    location_available=bool(point),
                )
            )
            visit.flags = getattr(visit, "flags", None) or frappe._dict()
            guard(visit, location_context, stage="visit_start")
            visit.insert(ignore_permissions=True, set_name=key)
            finalize_audit(visit)
        result = event.get("result")
        if result:
            if result not in ("Positive", "Negative"):
                frappe.throw(_("نتيجة الزيارة غير صالحة"))
            if visit.result and (
                visit.result != result
                or visit.notes != notes
                or visit.get("summary") != summary
            ):
                fail("انتهت الزيارة بالفعل؛ لا يمكن تغيير نتيجتها بنفس المعرف")
            if not visit.result:
                visit.flags = getattr(visit, "flags", None) or frappe._dict()
                guard(visit, location_context, stage="visit_finish")
                finish = (
                    audit_point(
                        api().parse(location_context) if location_context else {}
                    )
                    if config.get("geofence_enabled")
                    else {}
                )
                visit.finish_latitude = finish.get("latitude")
                visit.finish_longitude = finish.get("longitude")
                visit.finish_accuracy = finish.get("accuracy")
                visit.finish_location_available = bool(finish)
                visit.result = result
                visit.notes = notes
                visit.summary = summary
                visit.sold = 1 if event.get("sold") in (1, True) else 0
                visit.collected = 1 if event.get("collected") in (1, True) else 0
                visit.device_finished_at = (
                    visit_time(event.get("device_finished_at")) or now()
                )
                start = visit.get("device_started_at")
                if start and visit.device_finished_at < datetime.fromisoformat(
                    str(start)
                ):
                    frappe.throw(_("وقت إغلاق الزيارة يسبق وقت بدئها"))
                visit.finished_at = now()
                visit.save(ignore_permissions=True)
        return {
            "name": visit.name,
            "event_id": identifier,
            "result": visit.result,
            "finished_at": str(visit.finished_at or ""),
        }


@frappe.whitelist()
def performance(from_date=None, to_date=None):
    api().auth()
    config = profile()
    first = getdate(from_date or nowdate())
    last = getdate(to_date or nowdate())
    if last < first or (last - first).days > 366:
        frappe.throw(_("اختر فترة صحيحة لا تتجاوز سنة"))
    base = {
        "company": config.company,
        "docstatus": 1,
        "custom_mobile_user": frappe.session.user,
        "posting_date": ["between", [str(first), str(last)]],
    }
    sales = frappe.get_list(
        "Sales Invoice",
        fields=[
            "name",
            "posting_date",
            "customer",
            "grand_total",
            "net_total",
            "is_return",
            "currency",
        ],
        filters=base,
        limit_page_length=10001,
        order_by="posting_date asc,name asc",
    )
    receipts = frappe.get_list(
        "Payment Entry",
        fields=[
            "name",
            "posting_date",
            "party",
            "paid_amount",
            "paid_to_account_currency",
        ],
        filters={**base, "payment_type": "Receive", "party_type": "Customer"},
        limit_page_length=10001,
        order_by="posting_date asc,name asc",
    )
    if len(sales) > 10000 or len(receipts) > 10000:
        frappe.throw(_("التقرير كبير؛ اختر فترة أصغر"))
    # Normal ERP permission filtering plus customer group boundary on every result.
    from van_sales_api.customer_scope import customer_names

    allowed = customer_names()
    if allowed is not None:
        sales = [r for r in sales if r.customer in allowed]
        receipts = [r for r in receipts if r.party in allowed]
    company = api().company_doc(config.company)
    currency = company.default_currency
    if any(r.currency != currency for r in sales) or any(
        r.paid_to_account_currency != currency for r in receipts
    ):
        frappe.throw(_("لا يمكن جمع عملات مختلفة في لوحة الأداء"))

    routes = frappe.get_all(
        "Mobile Route",
        filters={
            "user": frappe.session.user,
            "company": config.company,
            "route_date": ["between", [str(first), str(last)]],
        },
        fields=["name", "route_date"],
        limit_page_length=0,
    )
    visits = frappe.get_all(
        "Mobile Visit",
        filters={
            "user": frappe.session.user,
            "company": config.company,
            "route": ["in", [r.name for r in routes] or ["__NO_ROUTES__"]],
        },
        fields=[
            "name",
            "route",
            "customer",
            "result",
            "notes",
            "started_at",
            "finished_at",
            "device_started_at",
            "device_finished_at",
            "summary",
            "sold",
            "collected",
        ],
        limit_page_length=0,
    )
    route_dates = {r.name: str(r.route_date) for r in routes}
    planned = set()
    for r in routes:
        for stop in frappe.get_doc("Mobile Route", r.name).stops:
            if allowed is None or stop.customer in allowed:
                planned.add((r.name, stop.customer))
    visits = [v for v in visits if (v.route, v.customer) in planned]
    from van_sales_api.visit_reports import enrich_visits

    enrich_visits(visits, sales, receipts, route_dates)
    completed = {
        (v.route, v.customer) for v in visits if v.result in ("Positive", "Negative")
    }
    # Monthly goals are shown only for a single complete/partial calendar month; actuals always full month.
    target = None
    if first.year == last.year and first.month == last.month:
        month = date(first.year, first.month, 1)
        next_month = (month.replace(day=28) + timedelta(days=4)).replace(day=1)
        names = frappe.get_all(
            "Mobile Monthly Target",
            filters={
                "user": frappe.session.user,
                "company": config.company,
                "month": str(month),
            },
            fields=["sales_target", "collection_target"],
            limit_page_length=1,
        )
        if names:
            monthly = performance_month(
                config,
                str(month),
                str(next_month - timedelta(days=1)),
                allowed,
                currency,
            )
            target = {"month": str(month), **dict(names[0]), **monthly}
    return {
        "from_date": str(first),
        "to_date": str(last),
        "company": config.company,
        "user": frappe.session.user,
        "full_name": frappe.get_cached_value("User", frappe.session.user, "full_name")
        or frappe.session.user,
        "currency": currency,
        "sales": sum(flt(r.grand_total) for r in sales if not r.is_return),
        "returns": sum(abs(flt(r.grand_total)) for r in sales if r.is_return),
        "collections": sum(flt(r.paid_amount) for r in receipts),
        "planned": len(planned),
        "visited": len(completed),
        "remaining": len(planned - completed),
        "visit_percent": 100 * len(completed) / len(planned) if planned else 0,
        "positive_visits": sum(v.result == "Positive" for v in visits),
        "negative_visits": sum(v.result == "Negative" for v in visits),
        "target": target,
        "invoices": sales,
        "receipts": receipts,
        "visits": visits,
        "remaining_customers": [
            {"date": route_dates[r], "customer": c}
            for r, c in sorted(planned - completed)
        ],
        "synced_at": str(now()),
        "attribution": "المستندات المعتمدة المرتبطة بحساب المندوب عبر custom_mobile_user؛ لا تتضمن المستندات التاريخية غير المرتبطة",
    }


def performance_month(config, first, last, allowed, currency):
    # Same normal document permissions; use an independent bounded read, no recursive report.
    base = {
        "company": config.company,
        "docstatus": 1,
        "custom_mobile_user": frappe.session.user,
        "posting_date": ["between", [first, last]],
    }
    rows = frappe.get_list(
        "Sales Invoice",
        fields=["customer", "grand_total", "currency"],
        filters=base,
        limit_page_length=10001,
    )
    paid = frappe.get_list(
        "Payment Entry",
        fields=["party", "paid_amount", "paid_to_account_currency"],
        filters={**base, "payment_type": "Receive", "party_type": "Customer"},
        limit_page_length=10001,
    )
    if len(rows) > 10000 or len(paid) > 10000:
        frappe.throw(_("بيانات الشهر أكبر من حد التقرير"))
    if any(r.currency != currency for r in rows) or any(
        r.paid_to_account_currency != currency for r in paid
    ):
        frappe.throw(_("عملة الشهر غير متجانسة"))
    return {
        "sales_actual": sum(
            flt(r.grand_total) for r in rows if allowed is None or r.customer in allowed
        ),
        "collection_actual": sum(
            flt(r.paid_amount) for r in paid if allowed is None or r.party in allowed
        ),
    }


@frappe.whitelist()
def daily_pdf(day=None):
    from html import escape
    from frappe.utils.pdf import get_pdf

    data = performance(day or nowdate(), day or nowdate())
    for row in data["invoices"]:
        api().read_doc("Sales Invoice", row.name).check_permission("print")
        row["kind"] = "مرتجع" if row.is_return else "مبيعات"
    for row in data["receipts"]:
        api().read_doc("Payment Entry", row.name).check_permission("print")

    # The report is not a financial document; it has no ERP voucher number.
    def cell(v):
        return "<td>" + escape(str(v if v is not None else "")) + "</td>"

    sections = []
    for title, rows, fields in [
        (
            "الفواتير والمرتجعات",
            data["invoices"],
            ["posting_date", "name", "kind", "customer", "grand_total"],
        ),
        (
            "التحصيلات",
            data["receipts"],
            ["posting_date", "name", "party", "paid_amount"],
        ),
        (
            "الزيارات",
            data["visits"],
            [
                "customer",
                "route",
                "result",
                "device_started_at",
                "device_finished_at",
                "summary",
                "notes",
                "sales_amount",
                "collection_amount",
            ],
        ),
        ("المتبقي", data["remaining_customers"], ["date", "customer"]),
    ]:
        labels = {
            "kind": "النوع",
            "posting_date": "التاريخ",
            "name": "رقم المستند",
            "customer": "العميل",
            "party": "العميل",
            "grand_total": "الإجمالي",
            "paid_amount": "التحصيل",
            "result": "النتيجة",
            "started_at": "وقت التسجيل",
            "notes": "الملاحظات",
            "date": "التاريخ",
            "route": "خط السير",
            "device_started_at": "فتح الزيارة (الجهاز)",
            "device_finished_at": "إغلاق الزيارة (الجهاز)",
            "summary": "ملخص الإنجاز",
            "sales_amount": "مبيعات العميل في اليوم",
            "collection_amount": "تحصيل العميل في اليوم",
        }
        header = "<tr>" + "".join(cell(labels[f]) for f in fields) + "</tr>"
        body = "".join(
            "<tr>"
            + "".join(
                cell(
                    {"Positive": "إيجابية", "Negative": "سلبية"}.get(r.get(f), r.get(f))
                    if f == "result"
                    else r.get(f)
                )
                for f in fields
            )
            + "</tr>"
            for r in rows
        )
        sections.append("<h2>" + title + "</h2><table>" + header + body + "</table>")
    html = '<html dir="rtl" lang="ar"><meta charset="utf-8"><style>body{font-family:Arial;font-size:12px}table{border-collapse:collapse;width:100%;margin-bottom:16px}td{border:1px solid #888;padding:7px;white-space:pre-wrap}h1{font-size:22px}tr{page-break-inside:avoid}</style><h1>ملخص المندوب اليومي</h1>'
    html += (
        "<p>"
        + escape(
            f'{data["full_name"]} | {data["company"]} | {data["from_date"]} | {data["currency"]}'
        )
        + "</p>"
    )
    html += (
        "<p>"
        + escape(
            f'المبيعات {data["sales"]:.2f} | المرتجعات {data["returns"]:.2f} | التحصيل {data["collections"]:.2f} | المخطط {data["planned"]} | المزورون {data["visited"]} | المتبقي {data["remaining"]} | إيجابية {data["positive_visits"]} | سلبية {data["negative_visits"]}'
        )
        + "</p>"
    )
    html += "".join(sections) + "<p>" + escape(data["attribution"]) + "</p></html>"
    frappe.local.response.filename = "Daily-" + data["from_date"] + ".pdf"
    frappe.local.response.filecontent = get_pdf(html)
    frappe.local.response.type = "pdf"


def mark_mobile(doc):
    """Request-local Python identities cannot be forged through Document.flags JSON."""
    doc.custom_mobile_user = frappe.session.user
    if hasattr(frappe, "local"):
        trusted = getattr(frappe.local, "van_sales_objects", None) or set()
        trusted.add(id(doc))
        frappe.local.van_sales_objects = trusted


def checked_mobile(doc):
    if hasattr(frappe, "local"):
        checked = getattr(frappe.local, "van_sales_geo_checked", None) or set()
        checked.add(id(doc))
        frappe.local.van_sales_geo_checked = checked


def protect_attribution(doc, method=None):
    user = doc.get("custom_mobile_user")
    if doc.is_new():
        trusted = getattr(frappe.local, "van_sales_objects", None) or set()
        if user and id(doc) not in trusted:
            fail("حقل مندوب التطبيق يحدد من واجهته المعتمدة فقط")
    else:
        previous = doc.get_doc_before_save()
        if previous and user != previous.get("custom_mobile_user"):
            fail("لا يمكن تغيير المندوب المرتبط بالمستند")


def protect_mobile_submission(doc, method=None):
    config = get_settings() if not doc.get("custom_mobile_user") else None
    if not doc.get("custom_mobile_user") and not (
        config and config.get("geofence_enabled")
    ):
        return  # no mobile attribution and no enabled user policy
    if doc.get("custom_mobile_user") and doc.custom_mobile_user != frappe.session.user:
        origin = frappe.get_doc("Mobile Sales Settings", doc.custom_mobile_user)
        if origin.get("geofence_enabled"):
            fail("سياسة موقع المندوب مفعلة؛ يجب أن يعتمد المندوب عمليته من حسابه")
        return
    checked = getattr(frappe.local, "van_sales_geo_checked", None) or set()
    if id(doc) not in checked:
        # Standard ERP/REST submission cannot bypass mobile policy.
        from van_sales_api.pricing import verify_current_pricing

        verify_current_pricing(doc)
        guard(doc, None)


def protect_customer_location(doc, method=None):
    config = get_settings()
    if (
        not config
        or not config.get("geofence_enabled")
        or "System Manager" in frappe.get_roles()
    ):
        return
    fields = {
        config.get("latitude_field"),
        config.get("longitude_field"),
        "custom_latitude",
        "custom_longitude",
        "latitude",
        "longitude",
        "custom_location",
        "location",
        "geolocation",
    }
    if doc.doctype == "Customer":
        fields.update(("customer_primary_address", "customer_primary_contact"))
    previous = doc.get_doc_before_save()
    for field in fields:
        if not field or not doc.meta.has_field(field):
            continue
        old = previous.get(field) if previous else None
        if str(old or "") != str(doc.get(field) or ""):
            fail("تغيير موقع العميل أو مصدر عنوانه متاح للمسؤول عند تفعيل سياسة الموقع")


def redact_location_context():
    """Do not leave the temporary PIN in Frappe's diagnostic form_dict."""
    if hasattr(frappe, "local"):
        values = getattr(frappe.local, "form_dict", None)
        if isinstance(values, dict) and "location_context" in values:
            values["location_context"] = "[redacted temporary location authorization]"


def customer_point(customer, config):
    """Financial gate uses the configured Customer fields only, never a fallback Address."""
    doc = api().read_doc("Customer", customer)
    fields = (
        config.get("latitude_field") or "latitude",
        config.get("longitude_field") or "longitude",
    )
    a, b = (api().readable_field(doc, field) for field in fields)
    try:
        distance_meters(a, b, a, b)
        return {"latitude": float(a), "longitude": float(b)}
    except (TypeError, ValueError):
        return {"latitude": None, "longitude": None}


def visit_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
        if parsed.tzinfo is not None or parsed > now() + timedelta(minutes=5):
            raise ValueError()
        return parsed
    except (ValueError, TypeError):
        frappe.throw(_("وقت الزيارة غير صالح؛ فعّل الوقت التلقائي على الهاتف"))


@frappe.whitelist(methods=["POST"])
def check_operation_location(location_context, payload=None, doctype=None, name=None):
    """Committed non-financial preflight records denied attempts without committing a failed invoice.
    The actual financial endpoint still rechecks the fresh fix and consumes the authorization.
    """
    redact_location_context()
    api().auth()
    config = profile()
    raw = api().parse(location_context)
    if not isinstance(raw, dict):
        fail("بيانات الموقع غير صالحة")
    if payload:
        values = api().parse(payload)
        if not isinstance(values, dict):
            fail("طلب العملية غير صالح")
        operation = values.get("kind")
        customer = values.get("customer")
    else:
        if doctype not in ("Sales Invoice", "Payment Entry"):
            fail("نوع مستند غير صالح")
        source = api().read_doc(doctype, name)
        operation = (
            "receipt"
            if doctype == "Payment Entry"
            else "return" if source.is_return else "invoice"
        )
        customer = source.party if operation == "receipt" else source.customer
    if operation == "quotation_invoice":
        source = api().read_doc("Quotation", values.get("quotation"))
        if source.company != config.company or source.quotation_to != "Customer":
            fail("عرض السعر لا يطابق الشركة أو العميل")
        customer = source.party_name
        operation = "invoice"
    if operation not in (*OPS, "visit"):
        fail("نوع عملية غير صالح")
    api().read_doc("Customer", customer)
    if not config.get("geofence_enabled"):
        return {"allowed": True}  # No PIN consumption in preflight.
    from types import SimpleNamespace

    doc = SimpleNamespace(
        doctype=(
            "Mobile Visit"
            if operation == "visit"
            else "Payment Entry" if operation == "receipt" else "Sales Invoice"
        ),
        name=name or "",
        company=config.company,
        flags=frappe._dict(),
        payment_type="Receive",
        party_type="Customer",
        get=lambda key: {
            "customer": customer,
            "party": customer,
            "is_return": operation == "return",
        }.get(key),
    )
    try:
        guard(doc, raw, stage="preflight")
        return {"allowed": True}
    except frappe.PermissionError as exc:
        # Return a normal successful response so Frappe commits this audit only.
        point = {}
        try:
            point = gps(raw, flt(config.get("geofence_accuracy")) or 25)
        except frappe.PermissionError:
            pass
        distance = None
        target = customer_point(customer, config)
        if point and target.get("latitude") is not None:
            distance = distance_meters(
                point["latitude"],
                point["longitude"],
                target["latitude"],
                target["longitude"],
            )
        audit(
            config,
            customer,
            operation,
            "blocked",
            doc,
            point,
            reason=str(exc),
            distance=distance,
        )
        return {
            "allowed": False,
            "message": str(exc),
            "distance": distance,
            "needs_override": True,
        }


def trusted_override_write(doc, insert=False):
    trusted = getattr(frappe.local, "van_sales_override_objects", None) or set()
    trusted.add(id(doc))
    frappe.local.van_sales_override_objects = trusted
    try:
        return (
            doc.insert(ignore_permissions=True)
            if insert
            else doc.save(ignore_permissions=True)
        )
    finally:
        trusted.discard(id(doc))


def audit_point(context):
    # An override permits a missing fix; it does not make invalid floats valid audit evidence.
    try:
        lat, lon = float(context["latitude"]), float(context["longitude"])
        accuracy = float(context.get("accuracy") or 0)
        distance_meters(lat, lon, lat, lon)
        if not math.isfinite(accuracy) or accuracy < 0:
            return {}
        return {"latitude": lat, "longitude": lon, "accuracy": accuracy}
    except (KeyError, ValueError, TypeError):
        return {}
