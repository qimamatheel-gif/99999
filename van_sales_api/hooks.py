app_name = "van_sales_api"
app_title = "Van Sales API"
app_publisher = "Van Sales contributors"
app_description = "Android sales integration"
app_email = "maintainer@example.com"
app_license = "MIT"
required_apps = ["erpnext"]

after_install = "van_sales_api.install.ensure_mobile_policy"
after_migrate = "van_sales_api.install.ensure_mobile_policy"

doctype_js = {"Mobile Sales Settings": "public/js/mobile_sales_settings.js"}

doc_events = {
    "Sales Invoice": {
        "validate": "van_sales_api.field_ops.protect_attribution",
        "before_submit": "van_sales_api.field_ops.protect_mobile_submission",
    },
    "Payment Entry": {
        "validate": "van_sales_api.field_ops.protect_attribution",
        "before_submit": "van_sales_api.field_ops.protect_mobile_submission",
    },
}
for _doctype in ("Customer", "Address", "Contact"):
    doc_events[_doctype] = {
        "validate": "van_sales_api.field_ops.protect_customer_location"
    }

# Rebuild only future auto-generated plans. Started/past plans remain snapshots.
doc_events["Customer"]["on_update"] = "van_sales_api.routes.customer_updated"
doc_events["Mobile Sales Settings"] = {"on_update": "van_sales_api.routes.settings_updated"}
scheduler_events = {"daily": ["van_sales_api.routes.scheduled_routes"]}
