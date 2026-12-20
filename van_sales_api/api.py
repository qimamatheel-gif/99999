"""All user documents use normal ERPNext permissions and validation.
The private request ledger and explicitly authorized, user-scoped settings
use ignore_permissions; business documents retain normal ERPNext permissions.
No offline accounting, hard-coded VAT or client-selected ledger accounts.
"""

import hashlib
from datetime import timedelta

import frappe
from frappe import _
from frappe.utils import getdate, nowdate, flt
from frappe.sessions import get_csrf_token
from van_sales_api.settings import get_settings, public_settings, transaction_defaults
from van_sales_api.validation import clean_lines, positive, request_identity
from van_sales_api.item_batch import item_documents
from van_sales_api import API_VERSION, __version__
from van_sales_api.connection import require_server_ready


def auth():
    if frappe.session.user == "Guest":
        frappe.throw(_("يرجى تسجيل الدخول"), frappe.AuthenticationError)


def read_doc(doctype, name):
    doc = frappe.get_doc(doctype, name)
    doc.check_permission("read")
    from van_sales_api.customer_scope import check_customer

    if doctype == "Customer":
        check_customer(doc)
    elif doctype == "Quotation":
        if doc.quotation_to != "Customer":
            frappe.throw(
                _("هذه النسخة تدعم عروض أسعار العملاء فقط"), frappe.PermissionError
            )
        read_doc("Customer", doc.party_name)
    elif doctype == "Sales Invoice":
        read_doc("Customer", doc.customer)
    elif doctype == "Payment Entry" and doc.party_type == "Customer":
        read_doc("Customer", doc.party)
    return doc


def company_doc(name):
    return read_doc("Company", name)


def parse(value):
    return frappe.parse_json(value) if isinstance(value, str) else value


def visible(doctype, fields, filters=None, start=0, length=200):
    filters = dict(filters or {})
    if doctype in ("Sales Invoice", "Payment Entry", "Quotation"):
        from van_sales_api.customer_scope import customer_names

        names = customer_names()
        if names is not None:
            field = (
                "customer"
                if doctype == "Sales Invoice"
                else "party_name" if doctype == "Quotation" else "party"
            )
            requested = filters.get(field)
            if isinstance(requested, str) and requested not in names:
                frappe.throw(_("العميل خارج مجموعتك"), frappe.PermissionError)
            if not requested:
                filters[field] = ["in", names or ["__NO_CUSTOMERS__"]]
    return frappe.get_list(
        doctype,
        fields=fields,
        filters=filters,
        order_by="name asc",
        limit_start=int(start),
        limit_page_length=int(length),
    )


@frappe.whitelist()
def bootstrap():
    auth()
    from van_sales_api.connection import schema_readiness

    readiness = schema_readiness()
    if not readiness["ready"]:
        # A valid login must remain usable for diagnosis; never pretend the site is configured.
        return {
            "user": frappe.session.user,
            "api_version": API_VERSION,
            "app_version": __version__,
            "server_status": readiness,
            "csrf_token": get_csrf_token(),
            "configured": False,
            "can_initialize": False,
            "companies": [],
            "settings": {},
            "setup_error": _(
                "أكمل رفع إضافة السيرفر ونشر الموقع وتنفيذ Migrate. افتح فحص الاتصال لعرض العناصر الناقصة"
            ),
        }
    companies = visible("Company", ["name", "default_currency"], length=1000)
    config = get_settings()
    manager = "System Manager" in frappe.get_roles()
    from van_sales_api.customer_scope import customer_names

    allowed = (
        customer_names() if (config and config.get("customer_group")) or manager else []
    )
    # Scope IDs also prune previously cached customers when membership changes.
    return {
        "user": frappe.session.user,
        "app_version": __version__,
        "server_status": readiness,
        "companies": companies,
        "customer_scope": allowed,
        "full_name": frappe.get_cached_value("User", frappe.session.user, "full_name")
        or frappe.session.user,
        "email": frappe.get_cached_value("User", frappe.session.user, "email")
        or frappe.session.user,
        "is_system_manager": manager,
        "api_version": API_VERSION,
        "csrf_token": get_csrf_token(),
        "posting_date": nowdate(),
        "settings": public_settings(),
        "configured": bool(get_settings()),
        "can_initialize": "System Manager" in frappe.get_roles(),
    }


@frappe.whitelist()
def catalog(kind, company=None, start=0, price_list=None):
    auth()
    if company:
        company_doc(company)
    allowed_lists = []
    if kind == "prices":
        from van_sales_api.customer_pricing import permitted_price_lists

        allowed_lists = permitted_price_lists()
        # Android 0.8.2 serializes an absent GET value as the literal "null".
        # Treat that transport sentinel as omitted; keep real allowed lists
        # named "null" and continue rejecting every other unauthorized name.
        if price_list == "null" and price_list not in allowed_lists:
            price_list = None
        if price_list and price_list not in allowed_lists:
            frappe.throw(_("قائمة الأسعار ليست مرتبطة بعملائك"), frappe.PermissionError)
        if price_list:
            read_doc("Price List", price_list)
        else:
            for name in allowed_lists:
                read_doc("Price List", name)
    if int(start) < 0:
        frappe.throw(_("رقم صفحة غير صالح"))
    definitions = {
        "customer_groups": ("Customer Group", ["name"], {}),
        "customers": (
            "Customer",
            ["name", "customer_name", "tax_id", "default_price_list"],
            {"disabled": 0},
        ),
        "items": (
            "Item",
            ["name", "item_name", "stock_uom"],
            {"disabled": 0, "is_sales_item": 1},
        ),
        "warehouses": (
            "Warehouse",
            ["name"],
            {"company": company, "is_group": 0, "disabled": 0},
        ),
        "price_lists": (
            "Price List",
            ["name", "currency"],
            {"enabled": 1, "selling": 1},
        ),
        "payment_modes": ("Mode of Payment", ["name", "type"], {"enabled": 1}),
        "prices": (
            "Item Price",
            [
                "name",
                "price_list",
                "item_code",
                "uom",
                "price_list_rate",
                "currency",
                "valid_from",
                "valid_upto",
                "customer",
            ],
            {
                "price_list": price_list
                or ["in", allowed_lists or ["__NO_PRICE_LISTS__"]],
                "selling": 1,
            },
        ),
        "tax_templates": (
            "Sales Taxes and Charges Template",
            ["name"],
            {"company": company, "disabled": 0},
        ),
    }
    if kind not in definitions:
        frappe.throw(_("نوع بيانات غير صالح"))
    if kind == "customer_groups" and "System Manager" not in frappe.get_roles():
        return {"rows": [], "next_start": None}
    dt, fields, filters = definitions[kind]
    if kind == "customers":
        from van_sales_api.customer_scope import customer_filters

        filters.update(customer_filters())
    rows = visible(dt, fields, filters, start)
    has_more = len(rows) == 200
    if kind == "prices":
        from van_sales_api.customer_scope import customer_names

        allowed = customer_names()
        if allowed is not None:
            rows = [r for r in rows if not r.customer or r.customer in allowed]
    if kind == "items":
        items = item_documents([row.name for row in rows])
        for row in rows:
            item = items[row.name]
            row["barcodes"] = [
                {"barcode": b.barcode, "uom": b.uom} for b in item.barcodes
            ]
            row["units"] = item_unit_rows(item)
    return {"rows": rows, "next_start": int(start) + 200 if has_more else None}


@frappe.whitelist()
def item_units(item_code):
    auth()
    doc = read_doc("Item", item_code)
    return [{"uom": r.uom, "conversion_factor": r.conversion_factor} for r in doc.uoms]


def validate_settings(p):
    company = company_doc(p.get("company"))
    warehouse = p.get("warehouse")
    if warehouse:
        wh = read_doc("Warehouse", warehouse)
        if wh.company != company.name or wh.is_group or wh.disabled:
            frappe.throw(_("المستودع غير صالح للشركة"))
    return company


def lines(p, warehouse=None):
    try:
        rows = clean_lines(p.get("items"))
    except (ValueError, TypeError) as exc:
        frappe.throw(str(exc))
    for row in rows:
        item = read_doc("Item", row["item_code"])
        if item.disabled:
            frappe.throw(_("الصنف موقوف"))
        units = {u.uom: flt(u.conversion_factor) for u in item.uoms}
        units.setdefault(item.stock_uom, 1)
        factor = units.get(row["uom"])
        if not factor or factor <= 0:
            frappe.throw(_("وحدة البيع غير معرفة لهذا الصنف"))
        row.update(conversion_factor=factor, stock_uom=item.stock_uom)
        if warehouse:
            row["warehouse"] = warehouse
    return rows


def invoice(p, as_quotation=False):
    p = transaction_defaults(dict(p, kind="quotation" if as_quotation else "invoice"))
    company = validate_settings(p)
    customer = read_doc("Customer", p.get("customer"))
    from van_sales_api.customer_pricing import customer_price_list

    price_list = read_doc("Price List", customer_price_list(customer))
    if customer.disabled or not price_list.enabled or not price_list.selling:
        frappe.throw(_("العميل أو قائمة الأسعار غير مفعّل"))
    if price_list.currency != company.default_currency:
        frappe.throw(_("هذه النسخة تدعم قائمة أسعار بعملة الشركة فقط"))
    tax = p.get("tax_template")
    if tax:
        template = read_doc("Sales Taxes and Charges Template", tax)
        if template.company != company.name or template.disabled:
            frappe.throw(_("قالب الضريبة غير صالح"))
    doc = frappe.new_doc("Quotation" if as_quotation else "Sales Invoice")
    values = {
        "company": company.name,
        "selling_price_list": price_list.name,
        "currency": company.default_currency,
        "price_list_currency": company.default_currency,
        "conversion_rate": 1,
        "plc_conversion_rate": 1,
        "taxes_and_charges": tax,
        "items": lines(p, p.get("warehouse")),
    }
    if as_quotation:
        valid_till = p.get("valid_till") or str(getdate(nowdate()) + timedelta(days=30))
        if getdate(valid_till) < getdate(nowdate()):
            frappe.throw(_("صلاحية عرض السعر لا يمكن أن تسبق اليوم"))
        values.update(
            quotation_to="Customer",
            party_name=customer.name,
            transaction_date=nowdate(),
            valid_till=valid_till,
            order_type="Sales",
        )
    else:
        values.update(
            customer=customer.name,
            posting_date=nowdate(),
            due_date=p.get("due_date") or nowdate(),
            update_stock=1 if p.get("update_stock") else 0,
            set_warehouse=p.get("warehouse"),
        )
    doc.update(values)
    if not as_quotation and doc.update_stock and not p.get("warehouse"):
        frappe.throw(_("اختر مستودعًا لتحديث المخزون"))
    doc.check_permission("create")
    doc.set_missing_values()
    if doc.selling_price_list != price_list.name:
        frappe.throw(_("غيّرت قواعد ERPNext قائمة العميل. راجع إعداد التسعير"))
    if tax:
        doc.set("taxes", [])
        for row in template.taxes:
            values = row.as_dict()
            for field in (
                "name",
                "parent",
                "parenttype",
                "parentfield",
                "doctype",
                "idx",
                "owner",
                "creation",
                "modified",
                "modified_by",
            ):
                values.pop(field, None)
            doc.append("taxes", values)
    from van_sales_api.sales_features import apply_discounts, verify_discounts

    manual = apply_discounts(doc, p["items"])
    from van_sales_api.pricing import finish_pricing, validate_prices

    finish_pricing(doc)
    if manual:
        if (
            flt(doc.get("additional_discount_percentage"))
            or flt(doc.get("discount_amount"))
            or any(r.get("is_free_item") for r in doc.items)
        ):
            frappe.throw(
                _(
                    "توجد قاعدة خصم أو هدية على المستند. اترك الخصم اليدوي تلقائيًا ثم راجع نتيجة ERPNext"
                )
            )
        doc.validate_max_discount()
        verify_discounts(doc)
    validate_prices(doc)
    return doc


def sales_return(p):
    from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

    original = read_doc("Sales Invoice", p.get("invoice"))
    if original.docstatus != 1 or original.is_return:
        frappe.throw(_("اختر فاتورة مبيعات معتمدة"))
    if original.company != p.get("company"):
        frappe.throw(_("الفاتورة ليست للشركة المختارة"))
    if p.get("customer") and original.customer != p.get("customer"):
        frappe.throw(_("الفاتورة لا تخص العميل المختار"))
    doc = make_sales_return(original.name)
    doc.check_permission("create")
    selected = p.get("return_items") or []
    if (
        not isinstance(selected, list)
        or not 1 <= len(selected) <= 200
        or not all(isinstance(r, dict) for r in selected)
    ):
        frappe.throw(_("قائمة أصناف المرتجع غير صالحة"))
    amounts = {}
    for row in selected:
        key = row.get("row_name")
        if key in amounts:
            frappe.throw(_("سطر مرتجع مكرر"))
        amounts[key] = row
    if not amounts:
        frappe.throw(_("حدد كمية واحدة على الأقل للإرجاع"))
    keep = []
    for row in doc.items:
        source = row.sales_invoice_item
        if source in amounts:
            chosen = amounts.pop(source)
            item = read_doc("Item", row.item_code)
            units = {u.uom: flt(u.conversion_factor) for u in item.uoms}
            units.setdefault(item.stock_uom, 1)
            # Keep original invoice UOM/rate, convert entered UOM to its exact equivalent.
            # ERPNext also validates previous returns using stock_qty.
            from van_sales_api.validation import return_quantity

            try:
                qty = return_quantity(
                    chosen.get("qty"),
                    (
                        row.conversion_factor
                        if not chosen.get("uom") or chosen.get("uom") == row.uom
                        else units.get(chosen.get("uom"))
                    ),
                    row.conversion_factor,
                    abs(flt(row.qty)),
                )
            except (ValueError, TypeError) as exc:
                frappe.throw(str(exc))
            row.qty = -qty
            keep.append(row)
    if amounts:
        frappe.throw(_("سطر المرتجع غير موجود في الفاتورة"))
    doc.set("items", keep)
    doc.posting_date = nowdate()
    doc.calculate_taxes_and_totals()
    # Save/submit also enforces quantities already returned, serials and batches in ERPNext.
    return doc


def receipt(p):
    p = transaction_defaults(dict(p, kind="receipt"))
    from erpnext.accounts.party import get_party_account

    company = validate_settings(p)
    customer = read_doc("Customer", p.get("customer"))
    mode = read_doc("Mode of Payment", p.get("mode_of_payment"))
    amount = positive(p.get("amount"))
    account_name = next(
        (r.default_account for r in mode.accounts if r.company == company.name), None
    )
    if not account_name:
        frappe.throw(_("حدد الحساب الافتراضي لطريقة الدفع داخل ERPNext"))
    paid_to = read_doc("Account", account_name)
    allocations = p.get("references") or []
    if not isinstance(allocations, list) or len(allocations) > 100:
        frappe.throw(_("قائمة الفواتير المسددة غير صالحة"))
    checked, seen = [], set()
    allocated = 0
    for entry in allocations:
        name = entry.get("reference_name")
        if name in seen:
            frappe.throw(_("فاتورة مسددة مكررة"))
        seen.add(name)
        inv = read_doc("Sales Invoice", name)
        value = positive(entry.get("allocated_amount"))
        if (
            inv.docstatus != 1
            or inv.is_return
            or inv.customer != customer.name
            or inv.company != company.name
            or inv.currency != company.default_currency
        ):
            frappe.throw(_("مرجع الفاتورة غير صالح لهذا العميل والشركة والعملة"))
        if value > flt(inv.outstanding_amount) + 0.000001:
            frappe.throw(_("المبلغ أكبر من المتبقي على الفاتورة {0}").format(inv.name))
        checked.append((inv, value))
        allocated += value
    if allocated > amount + 0.000001:
        frappe.throw(_("إجمالي توزيع التحصيل أكبر من مبلغ السند"))
    party_account_name = (
        checked[0][0].debit_to
        if checked
        else get_party_account("Customer", customer.name, company.name)
    )
    if any(inv.debit_to != party_account_name for inv, value in checked):
        frappe.throw(_("اختر فواتير على نفس حساب الذمم المدينة"))
    paid_from = read_doc("Account", party_account_name)
    if (
        paid_to.company != company.name
        or paid_to.is_group
        or paid_to.disabled
        or paid_to.account_type not in ("Bank", "Cash")
    ):
        frappe.throw(_("حساب التحصيل يجب أن يكون حساب بنك أو نقدية صالحًا للشركة"))
    for account in (paid_to, paid_from):
        if account.account_currency != company.default_currency:
            frappe.throw(_("هذه النسخة تدعم التحصيل بعملة الشركة فقط"))
    doc = frappe.new_doc("Payment Entry")
    doc.update(
        {
            "payment_type": "Receive",
            "company": company.name,
            "posting_date": nowdate(),
            "party_type": "Customer",
            "party": customer.name,
            "mode_of_payment": mode.name,
            "paid_from": paid_from.name,
            "paid_to": paid_to.name,
            "paid_from_account_currency": company.default_currency,
            "paid_to_account_currency": company.default_currency,
            "paid_amount": amount,
            "received_amount": amount,
            "source_exchange_rate": 1,
            "target_exchange_rate": 1,
            "reference_no": p.get("reference_no"),
            "reference_date": nowdate(),
        }
    )
    if mode.type == "Bank" and not p.get("reference_no"):
        frappe.throw(_("رقم مرجع العملية البنكية مطلوب"))
    for inv, value in checked:
        doc.append(
            "references",
            {
                "reference_doctype": "Sales Invoice",
                "reference_name": inv.name,
                "due_date": inv.due_date,
                "total_amount": inv.grand_total,
                "outstanding_amount": inv.outstanding_amount,
                "allocated_amount": value,
            },
        )
    doc.check_permission("create")
    doc.setup_party_account_field()
    doc.set_missing_values()
    doc.set_missing_ref_details()
    doc.set_exchange_rate()
    doc.set_amounts()
    return doc


def transfer(p):
    p = transaction_defaults(dict(p, kind="transfer"))
    company = validate_settings(p)
    source = read_doc("Warehouse", p.get("source"))
    target = read_doc("Warehouse", p.get("target"))
    for wh in (source, target):
        if wh.company != company.name or wh.disabled or wh.is_group:
            frappe.throw(_("المستودع غير صالح للشركة"))
    if source.name == target.name:
        frappe.throw(_("اختر مستودعين مختلفين"))
    doc = frappe.new_doc("Stock Entry")
    doc.update(
        {
            "company": company.name,
            "stock_entry_type": "Material Transfer",
            "purpose": "Material Transfer",
            "posting_date": nowdate(),
            "from_warehouse": source.name,
            "to_warehouse": target.name,
        }
    )
    for row in lines(p):
        row.update(s_warehouse=source.name, t_warehouse=target.name)
        doc.append("items", row)
    doc.check_permission("create")
    doc.set_missing_values()
    return doc


def summary(doc):
    return {
        "doctype": doc.doctype,
        "name": doc.name,
        "docstatus": doc.docstatus,
        "currency": doc.get("currency") or doc.get("paid_to_account_currency"),
        "net_total": doc.get("net_total"),
        "tax_total": doc.get("total_taxes_and_charges"),
        "grand_total": doc.get("grand_total"),
        "amount": doc.get("paid_amount"),
        "modified": str(doc.get("modified") or ""),
        "company": doc.get("company"),
        "is_return": bool(doc.get("is_return")),
        "posting_date": doc.get("posting_date") or doc.get("transaction_date"),
        "customer": doc.get("customer") or doc.get("party") or doc.get("party_name"),
        "selling_price_list": doc.get("selling_price_list"),
        "source_quotation": doc.get("custom_mobile_quotation"),
        "valid_till": doc.get("valid_till"),
        "customer_name": doc.get("customer_name") or doc.get("party_name"),
        "tax_id": doc.get("tax_id"),
        "references": [
            {"reference_name": r.reference_name, "allocated_amount": r.allocated_amount}
            for r in (doc.get("references") or [])
        ],
        "items": [
            {
                "item_code": r.item_code,
                "item_name": r.get("item_name"),
                "qty": r.qty,
                "uom": r.uom,
                "rate": r.get("rate"),
                "amount": r.get("amount"),
                "is_free_item": bool(r.get("is_free_item")),
                "pricing_rules": r.get("pricing_rules"),
                "discount_percentage": r.get("discount_percentage"),
                "price_list_rate": r.get("price_list_rate"),
                "before_discount_rate": r.get("rate_with_margin")
                or r.get("price_list_rate")
                or r.get("rate"),
            }
            for r in (doc.get("items") or [])
        ],
    }


@frappe.whitelist(methods=["POST"])
def save_document(request_id, payload, location_context=None):
    from van_sales_api.field_ops import redact_location_context

    redact_location_context()
    auth()
    require_server_ready()
    p = parse(payload)
    if not isinstance(p, dict):
        frappe.throw(_("بيانات غير صالحة"))
    from van_sales_api.sales_features import quotation, convert_quotation

    builders = {
        "quotation": quotation,
        "quotation_invoice": None,
        "invoice": invoice,
        "return": sales_return,
        "receipt": receipt,
        "transfer": transfer,
    }
    if p.get("kind") not in builders:
        frappe.throw(_("عملية غير مدعومة"))
    try:
        key, fingerprint = request_identity(frappe.session.user, request_id, p)
    except (ValueError, TypeError):
        frappe.throw(_("معرف طلب أو بيانات غير صالحة"))
    # Lock + committed ledger form one transactional boundary, including the document.
    # TTL is longer than normal web request timeouts; retain ledger permanently.
    lock_name = "van-sales:" + key
    with frappe.cache.lock(lock_name, timeout=600, blocking_timeout=5):
        try:
            previous = frappe.db.get_value(
                "Mobile Request",
                key,
                ["payload_hash", "document_type", "document_name", "abandoned"],
                as_dict=True,
            )
            if previous:
                if previous.payload_hash != fingerprint:
                    frappe.throw(_("لا يمكن تغيير بيانات طلب تم إرساله سابقًا"))
                if previous.abandoned:
                    frappe.throw(_("أُلغي هذا الطلب للتعديل. استخدم الطلب الجديد"))
                return summary(read_doc(previous.document_type, previous.document_name))
            if p["kind"] == "quotation_invoice":
                return convert_quotation(p, key, fingerprint, location_context)
            doc = builders[p["kind"]](p)
            if doc.doctype in ("Sales Invoice", "Payment Entry"):
                from van_sales_api.field_ops import mark_mobile

                mark_mobile(doc)
            from van_sales_api.field_ops import guard

            guard(doc, location_context)
            doc.insert()  # normal permissions and validations; draft only
            from van_sales_api.field_ops import finalize_audit

            finalize_audit(doc)
            from van_sales_api.sales_features import verify_discounts

            verify_discounts(doc)
            from van_sales_api.customer_pricing import validate_sale_policy

            validate_sale_policy(doc)
            frappe.get_doc(
                {
                    "doctype": "Mobile Request",
                    "request_key": key,
                    "request_user": frappe.session.user,
                    "payload_hash": fingerprint,
                    "document_type": doc.doctype,
                    "document_name": doc.name,
                }
            ).insert(ignore_permissions=True)
            frappe.db.commit()
            return summary(doc)
        except (frappe.ValidationError, frappe.PermissionError):
            frappe.db.rollback()
            raise
        except Exception:
            frappe.db.rollback()
            incident = frappe.generate_hash(length=10)
            frappe.log_error(
                title="Van Sales " + incident, message=frappe.get_traceback()
            )
            frappe.throw(
                _("تعذر تنفيذ العملية. راجع سجل الأخطاء في ERPNext برقم {0}").format(
                    incident
                )
            )


@frappe.whitelist(methods=["POST"])
def submit_document(doctype, name, modified=None, location_context=None):
    from van_sales_api.field_ops import redact_location_context

    redact_location_context()
    auth()
    require_server_ready()
    if doctype not in ("Sales Invoice", "Payment Entry", "Stock Entry", "Quotation"):
        frappe.throw(_("نوع مستند غير مسموح"))
    key = hashlib.sha256(f"{doctype}:{name}".encode()).hexdigest()
    with frappe.cache.lock("van-sales:submit:" + key, timeout=600, blocking_timeout=5):
        try:
            doc = read_doc(doctype, name)
            doc.check_permission("submit")
            if doc.docstatus == 0:
                if modified is not None and str(doc.modified) != str(modified):
                    frappe.throw(
                        _(
                            "تغير المستند بعد المراجعة. أعد فتحه وراجع أحدث نسخة قبل الاعتماد"
                        )
                    )
                from van_sales_api.sales_features import validate_quotation_link

                validate_quotation_link(doc)
                from van_sales_api.customer_pricing import validate_sale_policy

                validate_sale_policy(doc)
                from van_sales_api.pricing import verify_current_pricing

                verify_current_pricing(doc)
                from van_sales_api.field_ops import guard

                guard(doc, location_context, stage="submit")
                from van_sales_api.pricing import commercial_snapshot

                reviewed = (
                    commercial_snapshot(doc)
                    if doc.doctype in ("Sales Invoice", "Quotation")
                    else None
                )
                doc.submit()
                if reviewed is not None and commercial_snapshot(doc) != reviewed:
                    frappe.throw(
                        _(
                            "غيّر تحقق ERPNext الأسعار أو الهدايا أثناء الاعتماد. أعد فتح المسودة وحفظها للمراجعة"
                        )
                    )
                frappe.db.commit()
            elif doc.docstatus != 1:
                frappe.throw(_("المستند ملغي"))
            return summary(doc)
        except (frappe.ValidationError, frappe.PermissionError):
            frappe.db.rollback()
            raise
        except Exception:
            frappe.db.rollback()
            incident = frappe.generate_hash(length=10)
            frappe.log_error(
                title="Van Sales " + incident, message=frappe.get_traceback()
            )
            frappe.throw(
                _("تعذر تنفيذ العملية. راجع سجل الأخطاء في ERPNext برقم {0}").format(
                    incident
                )
            )


@frappe.whitelist()
def invoices(company, customer=None, start=0):
    auth()
    company_doc(company)
    filters = {"company": company, "docstatus": 1, "is_return": 0}
    if customer:
        read_doc("Customer", customer)
        filters["customer"] = customer
    return visible(
        "Sales Invoice",
        ["name", "customer", "posting_date", "grand_total", "currency"],
        filters,
        start,
    )


def invoice_unit_rows(row):
    units = item_unit_rows(read_doc("Item", row.item_code))
    # Historical invoice factor remains authoritative if the Item master changes.
    units = [u for u in units if u["uom"] != row.uom]
    units.insert(0, {"uom": row.uom, "conversion_factor": row.conversion_factor})
    return units


@frappe.whitelist()
def invoice_details(name):
    auth()
    doc = read_doc("Sales Invoice", name)
    return {
        "name": doc.name,
        "customer": doc.customer,
        "items": [
            {
                "row_name": r.name,
                "item_code": r.item_code,
                "item_name": r.item_name,
                "qty": r.qty,
                "uom": r.uom,
                "conversion_factor": r.conversion_factor,
                "rate": r.rate,
                "units": invoice_unit_rows(r),
            }
            for r in doc.items
        ],
    }


@frappe.whitelist()
def statement(company, customer, from_date, to_date, start=0):
    auth()
    co = company_doc(company)
    read_doc("Customer", customer)
    if getdate(from_date) > getdate(to_date):
        frappe.throw(_("تاريخ البداية يجب أن يسبق تاريخ النهاية"))
    # ORM get_list respects GL Entry roles, document permissions and User Permissions.
    # No raw SQL bypass and no fallback to get_all. Currency is company currency.
    filters = {
        "company": company,
        "party_type": "Customer",
        "party": customer,
        "is_cancelled": 0,
    }
    before = dict(filters, posting_date=["<", from_date])
    period = dict(filters, posting_date=["between", [from_date, to_date]])
    opening = frappe.get_list(
        "GL Entry",
        fields=[
            "party",
            {"SUM": "debit", "as": "debit"},
            {"SUM": "credit", "as": "credit"},
        ],
        filters=before,
        group_by="party",
        order_by="party",
        limit_page_length=1,
    )
    total = frappe.get_list(
        "GL Entry",
        fields=[
            "party",
            {"SUM": "debit", "as": "debit"},
            {"SUM": "credit", "as": "credit"},
        ],
        filters=period,
        group_by="party",
        order_by="party",
        limit_page_length=1,
    )
    opening_balance = flt(opening[0].debit) - flt(opening[0].credit) if opening else 0
    debit = flt(total[0].debit) if total else 0
    credit = flt(total[0].credit) if total else 0
    # Group by the filtered party, compatible with ONLY_FULL_GROUP_BY.
    rows = frappe.get_list(
        "GL Entry",
        fields=[
            "voucher_type",
            "voucher_no",
            {"MIN": "posting_date", "as": "posting_date"},
            {"SUM": "debit", "as": "debit"},
            {"SUM": "credit", "as": "credit"},
        ],
        filters=period,
        group_by="voucher_type, voucher_no",
        order_by="posting_date asc, voucher_type asc, voucher_no asc",
        limit_start=int(start),
        limit_page_length=200,
    )
    return {
        "opening": opening_balance,
        "debit": debit,
        "credit": credit,
        "closing": opening_balance + debit - credit,
        "currency": co.default_currency,
        "rows": rows,
        "next_start": int(start) + 200 if len(rows) == 200 else None,
    }


@frappe.whitelist(methods=["POST"])
def request_status(request_id, payload):
    """Check under the same lock before discarding a failed client request."""
    auth()
    p = parse(payload)
    key, fingerprint = request_identity(frappe.session.user, request_id, p)
    with frappe.cache.lock("van-sales:" + key, timeout=600, blocking_timeout=5):
        previous = frappe.db.get_value(
            "Mobile Request",
            key,
            ["payload_hash", "document_type", "document_name", "abandoned"],
            as_dict=True,
        )
        if not previous:
            return {"saved": False}
        if previous.payload_hash != fingerprint:
            frappe.throw(_("بيانات الطلب مختلفة"))
        if previous.abandoned:
            return {"saved": False, "retired": True}
        return {
            "saved": True,
            "document": summary(
                read_doc(previous.document_type, previous.document_name)
            ),
        }


@frappe.whitelist(methods=["POST"])
def unlock_settings(pin):
    auth()
    from van_sales_api.settings import unlock

    return {"token": unlock(pin)}


@frappe.whitelist(methods=["POST"])
def save_settings(values, token=None, pin=None):
    auth()
    from van_sales_api.settings import save

    return {"settings": save(parse(values), token, pin)}


@frappe.whitelist(methods=["POST"])
def preview_invoice(payload):
    auth()
    p = parse(payload)
    if not isinstance(p, dict):
        frappe.throw(_("بيانات المعاينة غير صالحة"))
    from van_sales_api.sales_features import quotation

    return summary(
        quotation(p) if p.get("kind") == "quotation" else invoice(p)
    )  # preview only


@frappe.whitelist()
def outstanding_invoices(company, customer, start=0):
    auth()
    company_doc(company)
    read_doc("Customer", customer)
    rows = visible(
        "Sales Invoice",
        [
            "name",
            "customer",
            "posting_date",
            "due_date",
            "grand_total",
            "outstanding_amount",
            "currency",
        ],
        {
            "company": company,
            "customer": customer,
            "docstatus": 1,
            "is_return": 0,
            "outstanding_amount": [">", 0],
        },
        start,
    )
    return {"rows": rows, "next_start": int(start) + 200 if len(rows) == 200 else None}


def readable_field(doc, field):
    meta = doc.meta.get_field(field)
    if not meta:
        return None
    if meta.permlevel and meta.permlevel not in doc.get_permlevel_access("read"):
        return None
    return doc.get(field)


@frappe.whitelist()
def customer_details(customer, company, include_balance=True):
    auth()
    company_info = company_doc(company)
    doc = read_doc("Customer", customer)
    result = {
        "name": doc.name,
        "customer_name": doc.customer_name,
        "tax_id": doc.tax_id,
        "phone": readable_field(doc, "mobile_no") or readable_field(doc, "phone"),
        "email": readable_field(doc, "email_id"),
        "address": "",
        "latitude": None,
        "longitude": None,
        "currency": company_info.default_currency,
        "balance": None,
    }
    sources = [doc]
    for doctype, link in (
        ("Contact", doc.get("customer_primary_contact")),
        ("Address", doc.get("customer_primary_address")),
    ):
        if not link:
            continue
        try:
            linked = read_doc(doctype, link)
        except frappe.PermissionError:
            continue
        sources.append(linked)
        if doctype == "Contact":
            result["phone"] = (
                linked.get("mobile_no") or linked.get("phone") or result["phone"]
            )
            result["email"] = linked.get("email_id") or result["email"]
        else:
            result["address"] = ", ".join(
                str(linked.get(f))
                for f in ("address_line1", "address_line2", "city", "state", "country")
                if linked.get(f)
            )
    config = public_settings()
    pairs = [
        (config.get("latitude_field"), config.get("longitude_field")),
        ("latitude", "longitude"),
        ("custom_latitude", "custom_longitude"),
    ]
    # Explicit configured pair has priority across all permitted sources.
    for lat, lng in pairs:
        for source in sources:
            a = readable_field(source, lat) if lat else None
            b = readable_field(source, lng) if lng else None
            if a is not None and b is not None:
                try:
                    a, b = float(a), float(b)
                    if -90 <= a <= 90 and -180 <= b <= 180:
                        result.update(latitude=a, longitude=b)
                        break
                except (ValueError, TypeError):
                    pass
        if result["latitude"] is not None:
            break
    if result["latitude"] is None:
        for source in sources:
            for field in ("custom_location", "location", "geolocation"):
                raw = readable_field(source, field)
                if not raw:
                    continue
                try:
                    geo = parse(raw)
                    if geo.get("type") == "FeatureCollection":
                        geo = geo["features"][0]["geometry"]
                    if geo.get("type") == "Point":
                        lng, lat = geo["coordinates"][:2]
                        if -90 <= float(lat) <= 90 and -180 <= float(lng) <= 180:
                            result.update(latitude=float(lat), longitude=float(lng))
                            break
                except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                    pass
            if result["latitude"] is not None:
                break
    if include_balance is False or str(include_balance).lower() in ("0", "false"):
        return result
    try:
        values = frappe.get_list(
            "GL Entry",
            fields=[
                "party",
                {"SUM": "debit", "as": "debit"},
                {"SUM": "credit", "as": "credit"},
            ],
            filters={
                "company": company,
                "party_type": "Customer",
                "party": customer,
                "is_cancelled": 0,
            },
            group_by="party",
            order_by="party",
            limit_page_length=1,
        )
        result["balance"] = (
            flt(values[0].get("debit")) - flt(values[0].get("credit")) if values else 0
        )
    except frappe.PermissionError:
        pass
    return result


@frappe.whitelist()
def stock(company, warehouse=None, start=0):
    auth()
    company_doc(company)
    warehouse = warehouse or public_settings().get("warehouse")
    wh = read_doc("Warehouse", warehouse)
    if wh.company != company or wh.is_group:
        frappe.throw(_("المستودع غير صالح"))
    rows = visible(
        "Bin",
        [
            "name",
            "item_code",
            "actual_qty",
            "reserved_qty",
            "projected_qty",
            "stock_uom",
        ],
        {"warehouse": warehouse},
        start,
    )
    items = item_documents([row.item_code for row in rows])
    for row in rows:
        item = items[row.item_code]
        row["item_name"] = item.item_name
        row["barcodes"] = [{"barcode": b.barcode, "uom": b.uom} for b in item.barcodes]
        row["available_qty"] = flt(row.actual_qty) - flt(row.reserved_qty)
        row["units"] = [
            dict(
                u,
                actual_qty=flt(row.actual_qty) / u["conversion_factor"],
                available_qty=row["available_qty"] / u["conversion_factor"],
                reserved_qty=flt(row.reserved_qty) / u["conversion_factor"],
            )
            for u in item_unit_rows(item)
        ]
    return {
        "rows": rows,
        "warehouse": warehouse,
        "next_start": int(start) + 200 if len(rows) == 200 else None,
    }


def item_unit_rows(item):
    units = [
        {"uom": u.uom, "conversion_factor": flt(u.conversion_factor)}
        for u in item.uoms
        if flt(u.conversion_factor) > 0
    ]
    if not any(u["uom"] == item.stock_uom for u in units):
        units.append({"uom": item.stock_uom, "conversion_factor": 1})
    return units


@frappe.whitelist(methods=["POST"])
def item_prices(customer, items):
    auth()
    read_doc("Customer", customer)
    codes = parse(items)
    if not isinstance(codes, list) or len(codes) > 20:
        frappe.throw(_("طلب الأسعار يدعم 20 صنفًا في الصفحة"))
    result = []
    # One ERPNext quote per UOM avoids duplicate-line quantity pricing distortions.
    for code in dict.fromkeys(codes):
        item = read_doc("Item", code)
        quotes = []
        for unit in item_unit_rows(item):
            try:
                doc = invoice(
                    {
                        "customer": customer,
                        "items": [{"item_code": code, "uom": unit["uom"], "qty": 1}],
                    }
                )
                quotes.append(
                    dict(
                        unit,
                        before_tax=doc.net_total,
                        after_tax=doc.grand_total,
                        tax=doc.total_taxes_and_charges,
                        currency=doc.currency,
                    )
                )
            except frappe.ValidationError as exc:
                quotes.append(dict(unit, error=str(exc)))
        default = next((q for q in quotes if q["uom"] == item.stock_uom), {})
        result.append(dict(default, item_code=code, units=quotes))
    return result


@frappe.whitelist()
def document_pdf(doctype, name):
    auth()
    if doctype not in ("Sales Invoice", "Payment Entry", "Stock Entry", "Quotation"):
        frappe.throw(_("تصدير هذا المستند غير متاح"))
    doc = read_doc(doctype, name)
    doc.check_permission("print")
    # Standard ERPNext print permissions, letterhead and draft-print settings are retained.
    data = frappe.get_print(doctype, name, as_pdf=True)
    frappe.local.response.filename = name.replace("/", "_").replace("\\", "_") + ".pdf"
    frappe.local.response.filecontent = data
    frappe.local.response.type = "pdf"


from van_sales_api.mobile_documents import (
    get_document,
    drafts,
    prepare_pending_edit,
    update_document,
    print_data,
    statement_print_data,
    statement_pdf,
)
from van_sales_api.mobile_reports import document_history, stock_print_data, stock_pdf

from van_sales_api.sales_features import quotation_history

from van_sales_api.field_ops import daily_pdf
