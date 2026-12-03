from frappe.model.document import Document

class MobileRoute(Document):
    def validate(self):
        from van_sales_api.field_ops import validate_admin_document
        validate_admin_document(self)
