import assert from "node:assert/strict";
import { after, test } from "node:test";
import { Window } from "happy-dom";
import React, { createElement, useState } from "react";
import type {
  ComposerFormatLabels,
  ComposerProps,
} from "../packages/ui/src/components/Composer";

const window = new Window();
Object.assign(globalThis, {
  // The standalone test runner uses the classic JSX transform.
  React,
  window,
  document: window.document,
  Node: window.Node,
  Element: window.Element,
  HTMLElement: window.HTMLElement,
  CustomEvent: window.CustomEvent,
  MutationObserver: window.MutationObserver,
  ResizeObserver: window.ResizeObserver,
  getComputedStyle: window.getComputedStyle.bind(window),
  requestAnimationFrame: window.requestAnimationFrame.bind(window),
  cancelAnimationFrame: window.cancelAnimationFrame.bind(window),
});

// React DOM detects native input and composition support on import.
const { act, cleanup, fireEvent, render } =
  await import("@testing-library/react");
const { default: userEvent } = await import("@testing-library/user-event");
const { Composer } = await import("../packages/ui/src/components/Composer");
after(() => window.happyDOM.close());

const format: ComposerFormatLabels = {
  toolbar: "Text formatting",
  bold: "Bold",
  italic: "Italic",
  strike: "Strike",
  code: "Code",
  codeBlock: "Code block",
  link: "Link",
  bulletList: "Bullet list",
  numberedList: "Numbered list",
  quote: "Quote",
};

function renderDraft(initial: string, props: Partial<ComposerProps>) {
  function Draft() {
    const [value, onChange] = useState(initial);
    return createElement(Composer, {
      value,
      onChange,
      onSend: () => {},
      label: "Message",
      sendLabel: "Send",
      ...props,
    });
  }
  return render(createElement(Draft));
}

async function settleComposition() {
  await act(async () => {
    await new Promise<void>((resolve) =>
      window.requestAnimationFrame(() => resolve()),
    );
  });
}

test("the format button toggles the toolbar and offers formatting at a collapsed caret", async (t) => {
  t.after(cleanup);
  const view = renderDraft("文字", { format });
  const field = view.getByRole("textbox", {
    name: "Message",
  }) as HTMLTextAreaElement;
  const trigger = view.getByRole("button", { name: format.toolbar });
  const toolbar = () => view.queryByRole("toolbar", { name: format.toolbar });
  const user = userEvent.setup();

  act(() => field.focus());
  field.setSelectionRange(1, 1);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.ok(!toolbar());

  await user.click(trigger);
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  assert.ok(toolbar());

  await user.click(trigger);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.ok(!toolbar());

  assert.equal(trigger.tabIndex, 0);
  act(() => trigger.focus());
  await user.keyboard("{Enter}");
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  const bold = () => view.getByRole("button", { name: format.bold });
  assert.ok(field.ownerDocument.activeElement === bold());
  await user.keyboard("{Escape}");
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.ok(field.ownerDocument.activeElement === trigger);

  await user.keyboard(" ");
  assert.ok(field.ownerDocument.activeElement === bold());
  await user.keyboard("{Enter}");
  assert.equal(field.value, "文****字");
  assert.deepEqual([field.selectionStart, field.selectionEnd], [3, 3]);
});

test("opening formatting explicitly preserves the selected text and applies formatting to it", async (t) => {
  t.after(cleanup);
  const view = renderDraft("初始文字", { format });
  const field = view.getByRole("textbox", {
    name: "Message",
  }) as HTMLTextAreaElement;
  const trigger = view.getByRole("button", { name: format.toolbar });
  const user = userEvent.setup();

  act(() => field.focus());
  field.setSelectionRange(0, 2);
  await user.click(trigger);
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  assert.deepEqual([field.selectionStart, field.selectionEnd], [0, 2]);

  await user.click(view.getByRole("button", { name: format.bold }));
  assert.equal(field.value, "**初始**文字");
  assert.deepEqual([field.selectionStart, field.selectionEnd], [2, 4]);
});

test("composition closes explicitly opened formatting and leaves it closed after confirmation", async (t) => {
  t.after(cleanup);
  const sent: string[] = [];
  const view = renderDraft("初始文字", {
    format,
    onSend: (message) => sent.push(message),
  });
  const field = view.getByRole("textbox", {
    name: "Message",
  }) as HTMLTextAreaElement;
  const trigger = view.getByRole("button", { name: format.toolbar });
  const toolbar = () => view.queryByRole("toolbar", { name: format.toolbar });

  act(() => field.focus());
  fireEvent.click(trigger);
  act(() => field.focus());
  assert.ok(toolbar());

  fireEvent.compositionStart(field);
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.ok(trigger.hasAttribute("disabled"));
  assert.ok(!toolbar());
  fireEvent.input(field, {
    inputType: "insertCompositionText",
    isComposing: true,
    target: { value: "ni文字" },
  });
  field.setSelectionRange(0, 2);
  fireEvent(field.ownerDocument, new window.Event("selectionchange"));
  assert.ok(!toolbar());

  fireEvent.compositionEnd(field, { data: "你好" });
  fireEvent.input(field, { target: { value: "你好文字" } });
  fireEvent.keyDown(field, { key: "Enter", keyCode: 229, isComposing: false });
  assert.ok(!toolbar());
  await settleComposition();
  assert.deepEqual(sent, []);
  assert.equal(field.value, "你好文字");
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.ok(!trigger.hasAttribute("disabled"));
  assert.ok(!toolbar());
});

test("composition ignores marked text selections and confirmation Enter, then restores normal formatting", async (t) => {
  t.after(cleanup);
  const sent: string[] = [];
  const view = renderDraft("初始文字", {
    format,
    onSend: (message) => sent.push(message),
  });
  const field = view.getByRole("textbox", {
    name: "Message",
  }) as HTMLTextAreaElement;
  const toolbar = () => view.queryByRole("toolbar", { name: format.toolbar });
  act(() => field.focus());
  fireEvent.mouseDown(field);
  field.setSelectionRange(0, 2);
  fireEvent.mouseUp(field);
  assert.ok(toolbar(), "a normal mouse selection opens the formatting toolbar");

  fireEvent.compositionStart(field);
  assert.ok(!toolbar(), "starting composition closes the existing toolbar");
  fireEvent.input(field, {
    inputType: "insertCompositionText",
    isComposing: true,
    target: { value: "ni文字", selectionStart: 0, selectionEnd: 1 },
  });
  field.setSelectionRange(0, 1);
  fireEvent.keyUp(field, { key: "Process", keyCode: 229, isComposing: true });
  assert.ok(!toolbar(), "a marked input-method range stays hidden");

  fireEvent.compositionEnd(field, { data: "你好" });
  fireEvent.input(field, {
    target: { value: "你好文字", selectionStart: 0, selectionEnd: 2 },
  });
  field.setSelectionRange(0, 2);
  fireEvent(field.ownerDocument, new window.Event("selectionchange"));
  fireEvent.keyDown(field, { key: "Enter", keyCode: 229, isComposing: false });
  assert.deepEqual(
    sent,
    [],
    "the WebKit confirmation key does not send the draft",
  );
  assert.ok(
    !toolbar(),
    "the stale selection after compositionend stays hidden",
  );
  field.setSelectionRange(2, 2);

  await settleComposition();
  assert.equal(field.value, "你好文字");
  assert.deepEqual([field.selectionStart, field.selectionEnd], [2, 2]);
  assert.ok(!toolbar());
  fireEvent.keyDown(field, { key: "Enter", keyCode: 229, isComposing: false });
  assert.deepEqual(
    sent,
    [],
    "a late 229 Enter still belongs to the input method",
  );

  fireEvent.keyDown(field, { key: "ArrowLeft", shiftKey: true });
  field.setSelectionRange(0, 2);
  fireEvent.keyUp(field, { key: "ArrowLeft", shiftKey: true });
  assert.ok(toolbar(), "a subsequent keyboard selection opens the toolbar");
  fireEvent.click(view.getByRole("button", { name: format.bold }));
  assert.equal(field.value, "**你好**文字");

  fireEvent.keyDown(field, { key: "Enter", keyCode: 13 });
  assert.deepEqual(sent, ["**你好**文字"], "explicit Enter still sends once");
});

test("candidate navigation cannot pick a mention and suggestions refresh at the committed caret", async (t) => {
  t.after(cleanup);
  const picked: string[] = [];
  const people = [
    { key: "ava", insert: "ava", label: "Ava" },
    { key: "ali", insert: "ali", label: "Ali" },
  ];
  const view = renderDraft("", {
    mentions: {
      listLabel: "People",
      search: (query) =>
        people.filter((person) => person.insert.startsWith(query)),
      onPick: (person) => picked.push(person.key),
    },
  });
  const field = view.getByRole("combobox", {
    name: "Message",
  }) as HTMLTextAreaElement;
  act(() => field.focus());
  fireEvent.input(field, { target: { value: "@a" } });
  assert.equal(field.getAttribute("aria-expanded"), "true");

  fireEvent.compositionStart(field);
  fireEvent.keyDown(field, { key: "ArrowDown", isComposing: true });
  fireEvent.keyDown(field, { key: "Enter", isComposing: true });
  assert.equal(field.getAttribute("aria-expanded"), "false");
  assert.deepEqual(picked, []);

  const committed = "你好 @al";
  fireEvent.compositionEnd(field, { data: "你好" });
  fireEvent.input(field, {
    target: { value: committed, selectionStart: 0, selectionEnd: 2 },
  });
  field.setSelectionRange(committed.length, committed.length);
  await settleComposition();

  assert.equal(field.getAttribute("aria-expanded"), "true");
  assert.ok(view.getByRole("option", { name: "Ali" }));
  assert.ok(!view.queryByRole("option", { name: "Ava" }));
  fireEvent.keyDown(field, { key: "Enter", keyCode: 13 });
  assert.deepEqual(picked, ["ali"]);
  assert.equal(field.value, "你好 @ali ");
});
