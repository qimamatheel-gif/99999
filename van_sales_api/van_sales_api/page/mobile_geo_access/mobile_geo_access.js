frappe.pages['mobile-geo-access'].on_page_load = function(wrapper) {
  const page = frappe.ui.make_app_page({parent: wrapper, title: __('رمز تجاوز الموقع'), single_column: true});
  const form = new frappe.ui.FieldGroup({body: page.body, fields: [
    {fieldname:'user', fieldtype:'Link', options:'User', label:__('المستخدم'), reqd:1},
    {fieldname:'reason', fieldtype:'Small Text', label:__('سبب التجاوز'), reqd:1}
  ]});
  form.make();
  $('<p>').text(__('رمز من أربعة أرقام لكل العملاء والعمليات والزيارات المسموح بها للمستخدم. مهلة إدخاله 10 دقائق، ويبدأ السماح لمدة 10 دقائق عند تفعيله.')).appendTo(page.body);
  page.set_primary_action(__('إصدار الرمز'), async () => {
    const values = form.get_values(); if (!values) return;
    const r = await frappe.call({method:'van_sales_api.geo_access.issue_user_code', args:values, freeze:true});
    if (!r.message) return;
    const e=frappe.utils.escape_html;
    frappe.msgprint({title:__('الرمز المؤقت — يظهر الآن فقط'), message:`<p style="font-size:36px;text-align:center;direction:ltr">${e(r.message.pin)}</p><p>${__('مهلة الإدخال حتى')}: ${e(r.message.expires_at)}</p>`});
  });
};
