from frappe.model.document import Document
import frappe
from van_sales_api.field_ops import manager, fail

class MobileGeoOverride(Document):
    def validate(self):
        # Internal issuance/usage is authorized by Python object identity.
        trusted = getattr(frappe.local, "van_sales_override_objects", None) or set()
        if id(self) in trusted:
            return
        manager()
        old = self.get_doc_before_save()
        if not old:
            fail("أصدر الرمز من زر إعدادات المندوب")
        for field in self.meta.fields:
            if field.fieldname != "revoked" and self.get(field.fieldname) != old.get(field.fieldname):
                fail("يمكن إلغاء الرمز فقط، ولا يمكن تعديل مدته أو نطاقه")
