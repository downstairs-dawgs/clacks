// Synthetic outbox: no Slack code, network, credentials, or user data.
text => {
  const el = (tag, attrs = {}, value = "") => {
    const node = document.createElement(tag);
    for (const [attr, val] of Object.entries(attrs)) node.setAttribute(attr, val);
    node.textContent = value;
    return node;
  };
  const button = (label, action, qa) => {
    const node = el("button", {"aria-label": label}, label);
    if (qa) node.dataset.qa = qa;
    node.onclick = action;
    return node;
  };
  const infoBanner = () => el("aside", {role: "dialog", "aria-label": "Information", "data-qa": "banner"}, "Notifications");
  const scheduledRow = (key, preview) => {
    const item = el("div", {"data-qa": "virtual-list-item", "data-item-key": key});
    const row = el("div", {"data-qa": "drafts_page_draft"});
    const date = el("div", {}, "Send Dec 14 at 9:00 AM");
    row.append(button("Tester", () => {}), date, el("div", {class: "p-drafts_page__preview"}, preview));
    row.append(button("Reschedule message", () => {
      const d = el("div", {role: "dialog"});
      const day = el("input", {"aria-label": "Date", "data-qa": "date_time_picker_date_picker_input"});
      day.value = "December 14th, 2099";
      const time = el("input", {"aria-label": "Schedule message Time"});
      time.value = "9:00 AM";
      d.append(el("p", {}, "Time zone: Pacific Time (US & Canada)"), day, time,
        button("Schedule Message", () => {
          date.textContent = "Send Dec 14 at " + time.value;
          d.remove();
        }, "schedule_message_dialog_submit_button"));
      document.body.append(d);
    }), button("More actions", () => {
      const menu = el("div", {role: "menu"});
      const entry = button("Delete message", () => {
        menu.remove();
        const d = el("div", {role: "dialog"});
        d.append(el("h2", {}, "Delete scheduled message?"),
          el("p", {}, "Are you sure you want to delete this message to Tester?"),
          button("Delete", () => { item.remove(); d.remove(); }, "drafts_page_draft_delete_confirm"));
        document.body.append(d);
      });
      entry.setAttribute("role", "menuitem");
      menu.append(entry);
      document.body.append(menu);
    }));
    item.append(row);
    return item;
  };
  const banner = el("div", {"data-qa": "context_bar_text_scheduled_send"});
  banner.append(button("See all scheduled messages", () => {
    history.pushState({}, "", "/client/TFIXTURE");
    document.body.replaceChildren(infoBanner(),
      el("button", {role: "tab", "data-qa": "outbox_tab_scheduled", "aria-selected": "true"}, "Scheduled"),
      scheduledRow("personal", "Private"), scheduledRow("testrow", text));
  }));
  document.body.append(infoBanner(), banner);
}
