frappe.ui.form.on('Mobile Sales Settings', {
 refresh(frm) {
  if (frm.is_new() || !frappe.user_roles.includes('System Manager')) return;
  frm.add_custom_button(__('إصدار رمز تجاوز الموقع'), () => frappe.set_route('mobile-geo-access'));
 }
});
