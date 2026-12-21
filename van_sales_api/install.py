"""Install only the additive quotation link, without overwriting existing customization."""

import frappe


def ensure_quotation_link():
    field = frappe.get_meta("Sales Invoice").get_field("custom_mobile_quotation")
    if field:
        if field.fieldtype != "Link" or field.options != "Quotation":
            frappe.throw(
                "custom_mobile_quotation already exists with an incompatible definition"
            )
        return
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    create_custom_fields(
        {
            "Sales Invoice": [
                {
                    "fieldname": "custom_mobile_quotation",
                    "label": "عرض السعر / Quotation",
                    "fieldtype": "Link",
                    "options": "Quotation",
                    "insert_after": "customer",
                    "read_only": 1,
                    "no_copy": 1,
                }
            ]
        },
        update=False,
    )


def ensure_mobile_policy():
    ensure_quotation_link()
    ensure_customer_visit_fields()
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
    from van_sales_api.customer_pricing import MANUAL_FIELD

    pending = {}
    for doctype in ("Sales Invoice", "Quotation"):
        field = frappe.get_meta(doctype).get_field(MANUAL_FIELD)
        if field and field.fieldtype != "Check":
            frappe.throw(
                MANUAL_FIELD + " already exists with an incompatible definition"
            )
        if not field:
            pending[doctype] = [
                {
                    "fieldname": MANUAL_FIELD,
                    "label": "خصم يدوي من تطبيق المندوب",
                    "fieldtype": "Check",
                    "default": "0",
                    "read_only": 1,
                    "no_copy": 1,
                }
            ]
    if pending:
        create_custom_fields(pending, update=False)

    # Additive attribution: leave historical documents untouched.
    pending = {}
    for dt in ("Sales Invoice", "Payment Entry"):
        old = frappe.get_meta(dt).get_field("custom_mobile_user")
        if old and (old.fieldtype != "Link" or old.options != "User"):
            frappe.throw("custom_mobile_user has an incompatible definition")
        if not old:
            pending[dt] = [
                dict(
                    fieldname="custom_mobile_user",
                    fieldtype="Link",
                    options="User",
                    label="Mobile Sales User",
                    read_only=1,
                    no_copy=1,
                )
            ]
    if pending:
        create_custom_fields(pending, update=False)


def ensure_customer_visit_fields():
    from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

    definitions = [
        dict(
            fieldname="custom_mobile_visit_enabled",
            fieldtype="Check",
            label="تفعيل زيارة المندوب",
            default="0",
        ),
        dict(
            fieldname="custom_mobile_visit_day",
            fieldtype="Select",
            label="يوم الزيارة",
            options="\nSaturday\nSunday\nMonday\nTuesday\nWednesday\nThursday\nFriday",
        ),
        dict(
            fieldname="custom_mobile_visit_frequency",
            fieldtype="Select",
            label="تكرار الزيارة",
            options="Weekly\nTwice Monthly\nMonthly",
            default="Weekly",
        ),
        dict(
            fieldname="custom_mobile_visit_sequence",
            fieldtype="Select",
            label="Visit Sequence — دورة الزيارة A/B",
            options="\nA\nB",
        ),
    ]
    missing = []
    meta = frappe.get_meta("Customer")
    for definition in definitions:
        old = meta.get_field(definition["fieldname"])
        if old and old.fieldtype != definition["fieldtype"]:
            frappe.throw("Incompatible Customer field: " + definition["fieldname"])
        if not old:
            missing.append(definition)
    if missing:
        create_custom_fields({"Customer": missing}, update=False)
