"""Supervisor reports. Financial amounts are submitted customer/day totals, never rep estimates."""
from collections import defaultdict
import frappe
from frappe import _
from frappe.utils import getdate, nowdate, flt


def enrich_visits(visits, sales, receipts, route_dates):
    amounts = defaultdict(lambda: [0.0, 0.0])
    for row in sales:
        amounts[(str(row.posting_date), row.customer)][0] += flt(row.grand_total)
    for row in receipts:
        amounts[(str(row.posting_date), row.party)][1] += flt(row.paid_amount)
    for visit in visits:
        day = route_dates.get(visit.route)
        visit.update(sales_amount=amounts[(day, visit.customer)][0],
                     collection_amount=amounts[(day, visit.customer)][1])


def report_filters(filters):
    from van_sales_api.field_ops import manager
    manager()
    values = frappe._dict(filters or {})
    first, last = getdate(values.get("from_date") or nowdate()), getdate(values.get("to_date") or nowdate())
    if last < first or (last-first).days > 366:
        frappe.throw(_("حدد فترة صحيحة لا تتجاوز سنة"))
    result = {"company": values.get("company")}
    if not result["company"]:
        frappe.throw(_("اختر الشركة"))
    frappe.get_doc("Company", result["company"]).check_permission("read")
    if values.get("user"):
        result["user"] = values.user
    return first, last, result, values


def bounded(doctype, **kwargs):
    rows = frappe.get_all(doctype, limit_page_length=10001, **kwargs)
    if len(rows) > 10000:
        frappe.throw(_("التقرير كبير، قلل الفترة أو اختر مندوبًا واحدًا"))
    return rows


def col(field, label, kind="Data", **kwargs):
    return dict(fieldname=field, label=_(label), fieldtype=kind, width=140, **kwargs)


def visit_report(filters=None):
    first, last, base, values = report_filters(filters)
    routes = bounded("Mobile Route", filters={**base, "route_date": ["between", [str(first), str(last)]]},
        fields=["name", "user", "company", "route_date"], order_by="route_date asc,name asc")
    visits = bounded("Mobile Visit", filters={**base, "route": ["in", [r.name for r in routes] or ["__none__"]]},
        fields=["route", "customer", "result", "notes", "summary", "device_started_at", "device_finished_at", "started_at", "finished_at", "sold", "collected"],
        order_by="creation asc")
    grouped = defaultdict(list)
    for v in visits:
        grouped[(v.route, v.customer)].append(v)
    financial = {"company": base["company"], "docstatus": 1, "posting_date": ["between", [str(first), str(last)]]}
    if base.get("user"):
        financial["custom_mobile_user"] = base["user"]
    sales = bounded("Sales Invoice", filters=financial,
        fields=["posting_date", "customer", "grand_total", "currency", "custom_mobile_user"])
    receipts = bounded("Payment Entry", filters={**financial, "payment_type": "Receive", "party_type": "Customer"},
        fields=["posting_date", "party", "paid_amount", "paid_to_account_currency", "custom_mobile_user"])
    currency = frappe.get_cached_value("Company", base["company"], "default_currency")
    amounts = defaultdict(lambda: [0.0, 0.0])
    for row in sales:
        if row.currency != currency:
            frappe.throw(_("توجد مستندات بعملة مختلفة؛ لا يمكن جمع التقرير"))
        amounts[(row.custom_mobile_user, str(row.posting_date), row.customer)][0] += flt(row.grand_total)
    for row in receipts:
        if row.paid_to_account_currency != currency:
            frappe.throw(_("توجد تحصيلات بعملة مختلفة"))
        amounts[(row.custom_mobile_user, str(row.posting_date), row.party)][1] += flt(row.paid_amount)
    data = []
    for route in routes:
        for stop in frappe.get_doc("Mobile Route", route.name).stops:
            if values.get("route") and stop.get("source_route") != values.route:
                continue
            events = grouped[(route.name, stop.customer)]
            closed = [v for v in events if v.result in ("Positive", "Negative")]
            total_sales, total_paid = amounts[(route.user, str(route.route_date), stop.customer)]
            data.append(dict(user=route.user, route=stop.get("source_route") or route.name,
                plan=route.name, date=str(route.route_date), customer=stop.customer,
                planned=1, visited=int(bool(closed)), remaining=int(not closed),
                positive=sum(v.result == "Positive" for v in closed), negative=sum(v.result == "Negative" for v in closed),
                started_at=str(events[0].device_started_at or events[0].started_at or "") if events else "",
                finished_at=str(closed[-1].device_finished_at or closed[-1].finished_at or "") if closed else "",
                notes="\n".join(v.notes or "" for v in events), summary="\n".join(v.summary or "" for v in events),
                sold=int(total_sales > 0), collected=int(total_paid > 0), sales_amount=total_sales, collection_amount=total_paid,
                reported_sold=int(any(v.sold for v in events)), reported_collected=int(any(v.collected for v in events)), currency=currency))
    columns = [col("date","التاريخ","Date"), col("user","المندوب","Link",options="User"),
        col("route","خط العميل"), col("plan","الخطة اليومية","Link",options="Mobile Route"),
        col("customer","العميل","Link",options="Customer")]
    columns += [col(k,t,"Int") for k,t in [("planned","المخطط"),("visited","تمت الزيارة"),("remaining","المتبقي"),("positive","إيجابية"),("negative","سلبية")]]
    columns += [col("started_at","فتح الزيارة","Datetime"), col("finished_at","إغلاق الزيارة","Datetime"),
        col("summary","ملخص الإنجاز","Small Text"), col("notes","الملاحظات","Small Text"),
        col("sold","بيع معتمد في اليوم","Check"),col("collected","تحصيل معتمد في اليوم","Check"),
        col("sales_amount","صافي مبيعات العميل اليومية","Currency",options="currency"),
        col("collection_amount","تحصيل العميل اليومي","Currency",options="currency"),
        col("reported_sold","إفادة المندوب بالبيع","Check"),col("reported_collected","إفادة المندوب بالتحصيل","Check")]
    planned=len(data); visited=sum(r["visited"] for r in data)
    summary=[dict(label=_("المخطط"), value=planned, datatype="Int"),dict(label=_("تمت الزيارة"), value=visited, datatype="Int"),
        dict(label=_("المتبقي"),value=planned-visited,datatype="Int"),dict(label=_("الإنجاز %"),value=round(100*visited/planned,1) if planned else 0,datatype="Percent")]
    return columns, data, _("المبالغ من مستندات ERPNext المعتمدة في يوم الخطة، وليست مبالغ منسوبة إلى جلسة زيارة محددة. أوقات الجهاز منفصلة عن وقت استلام السيرفر."), None, summary


def geo_report(filters=None):
    first,last,base,values=report_filters(filters)
    rows=bounded("Mobile Field Audit", filters={**base, "server_time": ["between", [str(first)+" 00:00:00", str(last)+" 23:59:59.999999"]],
        "action":["in",["blocked:preflight","visit_outside:visit","override:save","override:edit","override:submit","override:convert","override:visit_start","override:visit_finish"]]},
        fields=["user","customer","issued_by","action","operation","override_reference","document_name","server_time","latitude","longitude","distance","reason"],order_by="server_time desc")
    groups=defaultdict(int)
    for row in rows:groups[(row.user,row.customer,row.issued_by or "",row.action)] += 1
    for row in rows:row["occurrences"]=groups[(row.user,row.customer,row.issued_by or "",row.action)]
    columns=[col("server_time","وقت السيرفر","Datetime"),col("user","المستخدم","Link",options="User"),
        col("customer","العميل","Link",options="Customer"),col("action","الحالة"),col("operation","العملية"),
        col("issued_by","مصدر الرمز","Link",options="User"),col("override_reference","مرجع التجاوز","Link",options="Mobile Geo Override"),
        col("document_name","المستند"),col("occurrences","عدد نفس الحالة للمستخدم والعميل","Int"),
        col("distance","المسافة بالمتر","Float"),col("latitude","Latitude","Float"),col("longitude","Longitude","Float"),col("reason","السبب","Small Text")]
    return columns,rows,_("كل صف إجراء موقع مسجل؛ الحفظ والتعديل والاعتماد إجراءات منفصلة. عدد التكرارات مؤشر للمجموعة ولا يُجمع بين الصفوف. محاولات الرفض تسجلها خطوة التحقق المسبق، ويعيد الخادم التحقق عند الإجراء المالي.")
