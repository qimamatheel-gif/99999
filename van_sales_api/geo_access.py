"""Four-digit, user-wide activation codes and session-bound ten-minute access grants."""

import hashlib
import hmac
import re
import secrets
from datetime import timedelta, datetime
import frappe
from frappe import _
from van_sales_api import field_ops as field

MINUTES = 10


def session_hash():
    return field.pin_digest("geo-session", str(frappe.session.sid))


def user_lock(user):
    # Serialize issuance and activation across requests until SQL commit/rollback.
    frappe.db.sql(
        "select name from `tabMobile Sales Settings` where name=%s for update", (user,)
    )


def redact_pin():
    values = getattr(frappe.local, "form_dict", None)
    if isinstance(values, dict) and "pin" in values:
        values["pin"] = "[redacted]"


@frappe.whitelist(methods=["POST"])
def issue_user_code(user, reason):
    field.manager()
    config = field.profile(user)
    if not str(reason or "").strip():
        frappe.throw(_("سبب إصدار الرمز مطلوب"))
    user_lock(user)
    # A new code retires all previous user-wide codes and their activated grants.
    frappe.db.sql(
        "update `tabMobile Geo Override` set revoked=1 where user=%s and company=%s and access_mode='UserCode' and revoked=0",
        (user, config.company),
    )
    pin = "".join(secrets.choice("0123456789") for _ in range(4))
    salt = secrets.token_hex(24)
    expires = field.now() + timedelta(minutes=MINUTES)
    record = frappe.get_doc(
        dict(
            doctype="Mobile Geo Override",
            user=user,
            company=config.company,
            operation="all",
            customer=None,
            access_mode="UserCode",
            salt=salt,
            digest=field.pin_digest(salt, pin),
            reason=str(reason).strip()[:1000],
            expires_at=expires,
            issued_by=frappe.session.user,
            allow_reuse=1,
            used=0,
            use_count=0,
        )
    )
    field.trusted_override_write(record, insert=True)
    return {"pin": pin, "expires_at": str(expires), "minutes": MINUTES, "user": user}


@frappe.whitelist(methods=["POST"])
def activate_code(pin):
    redact_pin()
    field.api().auth()
    config = field.profile()
    from van_sales_api.settings import normalize_pin

    pin = normalize_pin(pin)
    key = (
        "van-sales:four-pin:"
        + hashlib.sha256(f"{frappe.session.user}|{config.company}".encode()).hexdigest()
    )
    with frappe.cache.lock(key, timeout=30, blocking_timeout=5):
        attempts = int(frappe.cache.get_value(key) or 0)
        if attempts >= 5:
            field.fail("تم إيقاف محاولات الرمز لمدة 15 دقيقة؛ راجع المسؤول")
        frappe.cache.set_value(key, attempts + 1, expires_in_sec=900)
        user_lock(frappe.session.user)
        rows = frappe.db.sql(
            "select * from `tabMobile Geo Override` where user=%s and company=%s and access_mode='UserCode' and revoked=0 and used=0 order by creation desc limit 1 for update",
            (frappe.session.user, config.company),
            as_dict=True,
        )
        if not rows or not re.fullmatch(r"[0-9]{4}", pin):
            field.fail("رمز التجاوز غير صحيح أو منتهي الصلاحية")
        token = frappe.get_doc(dict(rows[0], doctype="Mobile Geo Override"))
        if field.now() >= datetime.fromisoformat(
            str(token.expires_at)
        ) or not hmac.compare_digest(
            field.pin_digest(token.salt, pin).encode(), str(token.digest).encode()
        ):
            field.fail("رمز التجاوز غير صحيح أو منتهي الصلاحية")
        secret = secrets.token_urlsafe(32)
        token.used = 1
        token.activated_at = field.now()
        token.grant_expires_at = field.now() + timedelta(minutes=MINUTES)
        token.grant_salt = secrets.token_hex(24)
        token.grant_digest = field.pin_digest(token.grant_salt, secret)
        token.session_hash = session_hash()
        field.trusted_override_write(token)
        frappe.cache.set_value(key, 0, expires_in_sec=900)
        return {
            "access_token": token.name + "." + secret,
            "expires_at": str(token.grant_expires_at),
            "seconds": 600,
        }


def authorize(config, customer, operation, context, doc, record=True):
    value = str(context.get("access_token") or "")
    parts = value.split(".", 1)
    if len(parts) != 2 or not all(parts):
        field.fail("انتهى السماح المؤقت؛ أدخل رمزًا جديدًا")
    rows = frappe.db.sql(
        "select * from `tabMobile Geo Override` where name=%s for update",
        (parts[0],),
        as_dict=True,
    )
    if not rows:
        field.fail("انتهى السماح المؤقت؛ أدخل رمزًا جديدًا")
    token = frappe.get_doc(dict(rows[0], doctype="Mobile Geo Override"))
    valid = (
        token.get("access_mode") == "UserCode"
        and token.user == frappe.session.user
        and token.company == config.company
        and not token.get("revoked")
        and token.get("used")
        and token.get("grant_expires_at")
        and field.now() < datetime.fromisoformat(str(token.grant_expires_at))
        and hmac.compare_digest(
            str(token.get("session_hash") or "").encode(), session_hash().encode()
        )
        and hmac.compare_digest(
            field.pin_digest(str(token.get("grant_salt") or ""), parts[1]).encode(),
            str(token.get("grant_digest") or "").encode(),
        )
    )
    if not valid:
        field.fail("انتهى السماح المؤقت؛ أدخل رمزًا جديدًا")
    if record:
        token.use_count = int(token.get("use_count") or 0) + 1
        token.used_at = field.now()
        token.used_document = doc.name
        field.trusted_override_write(token)
        field.audit(
            config,
            customer,
            operation,
            "override",
            doc,
            field.audit_point(context),
            token.name,
            token.reason,
            issued_by=token.issued_by,
        )
