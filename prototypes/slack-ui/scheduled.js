// Evaluate in the verified self-DM, not an arbitrary outbox tab. English Slack UI only.
async ({ team, channel, marker, action, expected, id, at, zone, zoneLabel }) => {
  const check = (ok, why) => { if (!ok) throw Error(why); };
  const one = (items, why) => { check(items.length === 1, why); return items[0]; };
  const all = (root, selector) => [...root.querySelectorAll(selector)];
  const visible = (root, selector) => all(root, selector).filter(e => e.getClientRects().length);
  const buttons = 'button, [role="button"]';
  const name = e => {
    const refs = e.getAttribute("aria-labelledby");
    if (refs) return refs.trim().split(/\s+/).map(k => document.getElementById(k)?.textContent).join(" ").trim();
    return (e.getAttribute("aria-label") || e.innerText).trim();
  };
  const click = e => {
    check(e.isConnected && !e.matches(':disabled, [aria-disabled="true"]'), "Control unavailable");
    e.click();
  };
  const wait = async (read, why) => {
    for (let i = 0; i < 60; ++i) {
      const value = read();
      if (value) return value;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    throw Error(why);
  };
  const outbox = `https://app.slack.com/client/${team}`;
  check(/^T[A-Z0-9]+$/.test(team) && /^D[A-Z0-9]+$/.test(channel) &&
        location.href === `${outbox}/${channel}`, "Not in the verified self-DM");
  check(/^clacks-test-[a-f0-9]{8}$/.test(marker), "Invalid test marker");
  check(["show", "reschedule", "delete"].includes(action), "Unknown action");
  if (action !== "show") {
    check(typeof id === "string" && id && typeof expected === "string" &&
          expected.startsWith(marker + ": ") && !/[\r\n]/.test(expected), "Need ID and exact marked single-line preview");
  }

  // Slack's dialog accepts wall time in its displayed zone, not the offset in 'at'.
  let date, time, delivery, instant;
  if (action === "reschedule") {
    check(typeof at === "string" && /^\d{4}-\d\d-\d\dT\d\d:\d\d(?::00(?:\.0+)?)?(?:Z|[+-]\d\d:\d\d)$/.test(at) &&
          at.slice(11, 13) < "24", "Need an offset-aware ISO timestamp on a whole minute");
    instant = new Date(at);
    check(instant > Date.now() && new Date(at.slice(0, 10) + "T00:00Z").toISOString().startsWith(at.slice(0, 10)),
          "Invalid or non-future date");
    check(typeof zone === "string" && zone && typeof zoneLabel === "string" && zoneLabel.trim(),
          "Need the browser's IANA time zone and the exact Slack zone label");
    const fmt = options => new Intl.DateTimeFormat("en-US", { timeZone: zone, ...options });
    check(fmt({}).resolvedOptions().timeZone === Intl.DateTimeFormat().resolvedOptions().timeZone,
          "Zone does not match the browser");
    // A wall-time input can't select an offset inside a DST fold. Refuse transition days.
    const offset = fmt({ timeZoneName: "longOffset" });
    const offsetAt = ms => offset.formatToParts(ms).find(p => p.type === "timeZoneName").value;
    check(offsetAt(+instant - 86400000) === offsetAt(+instant + 86400000), "Too close to a zone offset transition");
    const format = options => fmt(options).format(instant).replace(/\s+/g, " ");
    const day = Number(format({ day: "numeric" }));
    const suffix = day >= 11 && day <= 13 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[day % 10] || "th");
    date = `${format({ month: "long" })} ${day}${suffix}, ${format({ year: "numeric" })}`;
    time = format({ hour: "numeric", minute: "2-digit", hour12: true });
    delivery = `Send ${format({ month: "short", day: "numeric" })} at ${time}`;
  }

  const dialogs = () => visible(document, '[role="dialog"], [role="alertdialog"]')
    .filter(e => !e.matches('[role="dialog"][data-qa="banner"][aria-label="Information"]'));
  const menus = () => visible(document, '[role="menu"], [role="menuitem"]');
  check(!dialogs().length && !menus().length, "Close existing dialogs and menus first");
  const editor = one(visible(document, '[data-qa="message_input_container"] .ql-editor[aria-label^="Message to "]'),
                     "Expected one self-DM composer");
  const recipient = editor.getAttribute("aria-label").slice("Message to ".length);
  check(recipient.trim() && !/[\r\n]/.test(recipient), "Missing self-DM recipient");
  const banner = visible(document, '[data-qa="context_bar_text_scheduled_send"] button')
    .filter(e => e.innerText === "See all scheduled messages");
  click(one(banner, "Missing or ambiguous self-DM scheduled banner"));
  const tab = () => location.href === outbox &&
    visible(document, '[data-qa="outbox_tab_scheduled"][aria-selected="true"]').length === 1;
  await wait(tab, "Scheduled outbox did not open");

  const preview = ".p-drafts_page__preview";
  const rowKey = row => row.closest('[data-qa="virtual-list-item"]')?.dataset.itemKey;
  const read = () => {
    check(tab(), "Left the Scheduled view");
    const rows = visible(document, '[data-qa="drafts_page_draft"]').filter(row =>
      all(row, preview).some(p => p.innerText.startsWith(marker + ": ")));
    if (!rows.length) return null;
    const row = one(rows, "Marker is not unique");
    const text = one(all(row, preview), "Ambiguous preview").innerText;
    one(visible(row, buttons).filter(b => name(b) === recipient), "Recipient changed or ambiguous");
    const key = rowKey(row);
    check(key && (!id || key === id), "Missing or changed scheduled item ID");
    one(visible(document, '[data-qa="virtual-list-item"]').filter(e => e.dataset.itemKey === key), "Ambiguous item ID");
    if (action !== "show") check(text === expected, "Scheduled text changed");
    const label = one(row.innerText.split("\n").filter(s => s.startsWith("Send ")), "Missing or ambiguous delivery label");
    return { row, item: { id: key, text, delivery: label } };
  };
  const { item } = await wait(read, "Marked item not found in rendered Scheduled rows");
  if (action === "show") return item;
  const current = () => {
    const result = read();
    check(result && result.item.delivery === item.delivery, "Marked item disappeared or delivery changed");
    return result.row;
  };
  check(!dialogs().length && !menus().length, "Unexpected open dialog or menu");
  const rowButton = label => one(visible(current(), buttons).filter(b => b.getAttribute("aria-label") === label),
                                 "Missing or ambiguous row action");
  if (action === "delete") {
    click(rowButton("More actions"));
    const entry = await wait(() => {
      const entries = visible(document, '[role="menuitem"]').filter(e => name(e) === "Delete message");
      return entries.length && one(entries, "Ambiguous Delete message action");
    }, "Delete message action unavailable");
    current();
    check(!dialogs().length, "Unexpected dialog");
    click(entry);
  } else {
    check(item.delivery.startsWith(delivery.slice(0, -time.length)), "Cannot verify date in delivery label");
    click(rowButton("Reschedule message"));
  }
  const dialog = await wait(() => {
    const list = dialogs();
    return list.length && one(list, "Ambiguous dialog");
  }, "Expected confirmation dialog");
  const guard = () => {
    current();
    check(one(dialogs(), "Ambiguous dialog") === dialog, "Dialog changed");
  };
  guard();
  if (action === "delete") {
    const lines = dialog.innerText.split("\n");
    check(lines.includes("Delete scheduled message?") &&
          lines.some(s => s.endsWith(`delete this message to ${recipient}?`)), "Wrong deletion confirmation");
    click(one(visible(dialog, '[data-qa="drafts_page_draft_delete_confirm"]'), "Missing delete confirmation"));
    let absent = 0;
    await wait(() => {
      const gone = tab() && !dialogs().length && !read() &&
        !visible(document, '[data-qa="virtual-list-item"]').some(e => e.dataset.itemKey === id);
      absent = gone ? absent + 1 : 0;
      return absent >= 2;
    }, "Delete submitted; disappearance not verified. Inspect Slack before retrying");
    return { id, text: expected, deleted: true };
  }

  const fields = () => {
    guard();
    const labels = dialog.innerText.split("\n").filter(s => s.startsWith("Time zone: "));
    check(one(labels, "Missing or ambiguous time zone") === "Time zone: " + zoneLabel, "Dialog time zone mismatch");
    const day = one(visible(dialog, 'input[data-qa="date_time_picker_date_picker_input"][aria-label="Date"]'), "Missing date input");
    check(day.value === date, "Only rescheduling within the date shown in Slack is supported");
    return one(visible(dialog, 'input[aria-label="Schedule message Time"]'), "Missing time input");
  };
  const input = fields();
  input.focus();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, time);
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.blur();
  await new Promise(resolve => setTimeout(resolve, 0)); // Let controlled-input blur handlers finish.
  check(fields().value === time && instant > Date.now(), "Time was not accepted or is no longer in the future");
  click(one(visible(dialog, '[data-qa="schedule_message_dialog_submit_button"]'), "Missing schedule confirmation"));
  return await wait(() => {
    if (!tab() || dialogs().length) return null;
    const result = read();
    return result?.item.delivery === delivery && result.item;
  }, "Reschedule submitted; delivery not verified. Inspect Slack before retrying");
}
