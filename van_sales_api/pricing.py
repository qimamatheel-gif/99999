"""Delegate price/quantity promotions to ERPNext; never trust a client free row."""

import json
import frappe
from frappe import _
from frappe.utils import flt


def has_rules(value):
    if isinstance(value, str):
        try:
            return bool(json.loads(value))
        except (ValueError, TypeError):
            return bool(value.strip())
    return bool(value)


def finish_pricing(doc):
    # set_missing_values has already populated Customer/territory/item context.
    # Run the exact transaction-rule entry point used by ERPNext16 validation.
    from erpnext.accounts.doctype.pricing_rule.utils import (
        apply_pricing_rule_on_transaction,
    )

    doc.calculate_taxes_and_totals()
    apply_pricing_rule_on_transaction(doc)
    doc.calculate_taxes_and_totals()


def validate_prices(doc):
    for row in doc.items:
        if row.get("is_free_item") and has_rules(row.get("pricing_rules")):
            continue  # trusted ERP-generated promotional row, never supplied by clean_lines
        if not flt(row.price_list_rate) and not flt(row.rate):
            frappe.throw(
                _("لا يوجد سعر للصنف {0} بوحدة {1}").format(row.item_code, row.uom)
            )


def commercial_snapshot(doc):
    fields = (
        "item_code",
        "uom",
        "qty",
        "rate",
        "price_list_rate",
        "discount_percentage",
        "discount_amount",
        "is_free_item",
        "pricing_rules",
        "conversion_factor",
    )
    # Canonical values include free row multiplicity, tax and transaction discounts.
    numeric = {
        "qty",
        "rate",
        "price_list_rate",
        "discount_percentage",
        "discount_amount",
        "is_free_item",
        "conversion_factor",
    }
    rows = [
        {
            f: round(flt(r.get(f)), 6) if f in numeric else (r.get(f) or "")
            for f in fields
        }
        for r in doc.items
    ]
    rows.sort(key=lambda r: json.dumps(r, sort_keys=True, ensure_ascii=True))
    return {
        "items": rows,
        "grand_total": round(flt(doc.get("grand_total")), 6),
        "tax": round(flt(doc.get("total_taxes_and_charges")), 6),
        "discount": round(flt(doc.get("discount_amount")), 6),
        "list": doc.get("selling_price_list"),
    }


def verify_current_pricing(doc):
    if (
        doc.doctype not in ("Sales Invoice", "Quotation")
        or doc.get("is_return")
        or doc.get("custom_mobile_quotation")
    ):
        return
    from van_sales_api.mobile_documents import editable_payload
    from van_sales_api.api import invoice

    fresh = invoice(editable_payload(doc), as_quotation=doc.doctype == "Quotation")
    if commercial_snapshot(doc) != commercial_snapshot(fresh):
        frappe.throw(
            _(
                "تغيرت أسعار أو قواعد الخصم أو الأصناف المجانية منذ الحفظ. افتح المسودة للتعديل وأعد الحفظ والمراجعة قبل الاعتماد"
            )
        )


def copy_pricing_state(doc, candidate):
    """Draft edits retain the engine's transaction discounts and rule provenance."""
    for name in (
        "additional_discount_percentage",
        "discount_amount",
        "apply_discount_on",
        "ignore_pricing_rule",
    ):
        if doc.meta.has_field(name):
            doc.set(name, candidate.get(name))
    if doc.meta.has_field("pricing_rules"):
        from van_sales_api.mobile_documents import copy_children

        doc.set("pricing_rules", copy_children(candidate.get("pricing_rules") or []))
