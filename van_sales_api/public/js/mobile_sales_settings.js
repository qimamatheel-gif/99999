frappe.ui.form.on('Mobile Sales Settings', {
  refresh(frm) {
    if (frm.is_new() || !frappe.user_roles.includes('System Manager')) return;
    frm.add_custom_button(__('إصدار تجاوز موقع مؤقت'), () => {
      frappe.prompt([
        {fieldname: 'customer', fieldtype: 'Link', options: 'Customer', label: __('العميل، فارغ لجميع عملائه'), reqd: 0},
        {fieldname: 'operation', fieldtype: 'Select', options: 'all\ninvoice\nreturn\nreceipt', label: __('العملية'), reqd: 1},
        {fieldname: 'minutes', fieldtype: 'Int', label: __('المدة بالدقائق: 10 أو 30 أو 60 أو 1440'), default: frm.doc.override_minutes || 15, reqd: 1},
        {fieldname: 'reason', fieldtype: 'Small Text', label: __('سبب التجاوز'), reqd: 1},
      ], values => frappe.call({
        method: 'van_sales_api.field_ops.issue_override',
        args: {...values, user: frm.doc.user},
        freeze: true,
        callback: r => {
          if (!r.message) return;
          const escape = frappe.utils.escape_html;
          const v = r.message;
          frappe.msgprint({title: __('تجاوز مؤقت لعدة عمليات — يعرض الرقم الآن فقط'), message:
            `<p>${__('المرجع')}: <b>${escape(v.reference)}</b></p><p>${__('الرقم المؤقت')}: <b>${escape(v.pin)}</b></p><p>${__('ينتهي')}: ${escape(v.expires_at)}</p>`});
        }
      }), __('إصدار تجاوز موقع مؤقت'), __('إصدار'));
    });
  }
});
