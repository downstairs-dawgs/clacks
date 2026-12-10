// Evaluated in a signed-in Slack tab. Never clicks Send now.
async ({ team, channel, action, marker, expected, message, zone }) => {
  const inSelfDM = () => location.origin === "https://app.slack.com" &&
    location.pathname === `/client/${team}/${channel}`;
  if (!/^T[A-Z0-9]+$/.test(team) || !/^D[A-Z0-9]+$/.test(channel) || !inSelfDM()) {
    throw Error("Not in the verified self-DM");
  }
  if (!/^clacks-test-[a-f0-9]{8}$/.test(marker)) throw Error("Invalid marker");

  const editors = document.querySelectorAll(
    '[data-qa="message_input_container"] [data-qa="message_input"] .ql-editor[contenteditable="true"]'
  );
  if (editors.length !== 1) throw Error("Expected exactly one channel composer");
  const editor = editors[0];
  const composer = editor.closest('[data-qa="message_input_container"]');
  const current = () => editor.innerText.replace(/\n$/, "");
  const marked = text => typeof text === "string" && text.startsWith(marker + ": ");
  if (action === "show") return { text: marked(current()) ? current() : null };
  if (!["create", "edit", "clear", "schedule-monday"].includes(action)) {
    throw Error("Unknown draft action");
  }
  const check = () => {
    if (!inSelfDM() || !editor.isConnected || current() !== expected ||
        (action === "create" ? expected !== "" : !marked(expected))) {
      throw Error("Composer changed or contains another draft; not touching it");
    }
    if (editor.querySelector(":not(p,br)") || composer.querySelector(
      '[data-qa*="attachment"], [data-qa*="file_preview"], [data-qa*="upload_preview"]'
    )) throw Error("Expected a plain-text composer without attachments");
  };
  check();
  if (action === "schedule-monday") {
    const browserZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone !== browserZone) throw Error("Different browser time zone: " + browserZone);
    const button = composer.querySelector(
      '[data-qa="texty_send_options_button"][aria-label="Schedule for later"]'
    );
    if (!button || button.disabled) throw Error("Missing scheduling control");
    const options = () => [...document.querySelectorAll(
      '[role="menuitem"][data-qa="p-schedule_send_menu__scheduling_option"]'
    )].filter(e => e.getClientRects().length && e.innerText === "Monday at 9:00 AM");
    if (document.querySelector('[role="menu"]')) throw Error("Close the open menu first");
    button.click();
    for (let i = 0; i < 30 && !options().length; i++) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    const items = options();
    if (items.length !== 1) throw Error("Slack's Monday preset is unavailable");
    check();
    items[0].click();
    return { selected: "Monday at 9:00 AM", browserZone };
  }
  if (action !== "clear" && (!marked(message) || /[\r\n]/.test(message))) {
    throw Error("Expected one line of marked test text");
  }
  editor.focus();
  const range = document.createRange();
  range.selectNodeContents(editor);
  const selection = window.getSelection();
  selection.removeAllRanges();
  selection.addRange(range);
  // Use the native editing command so Slack receives the composer input event.
  const ok = action === "clear" ? document.execCommand("delete")
                                : document.execCommand("insertText", false, message);
  if (!ok || current() !== (action === "clear" ? "" : message)) {
    throw Error("Composer did not accept edit");
  }
  editor.blur();
  return { composerUpdated: true }; // Check sync in a second Slack client.
}
