import { TooltipProvider } from "@databricks/appkit-ui/react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ComponentProps } from "react";
import type { ConversationMessage, QuoteThread } from "../types";
import { CopilotPanel } from "./CopilotPanel";

const threads: QuoteThread[] = [
  { thread_id: "thread-a", draft_order_id: "draft-1", title: "Earlier conversation", created_by: null, created_at: "2026-12-01T00:00:00Z", updated_at: "2026-12-01T00:00:00Z", message_count: 12 },
  { thread_id: "thread-b", draft_order_id: "draft-1", title: "Review delivery options", created_by: "avery@example.com", created_at: "2026-12-02T00:00:00Z", updated_at: "2026-12-02T00:00:00Z", message_count: 4 },
];

function panel(overrides: Partial<ComponentProps<typeof CopilotPanel>> = {}) {
  return <TooltipProvider><CopilotPanel messages={[]} stages={[]} currentLines={[]} role="seller" ready={false} onSubmit={vi.fn(async () => undefined)} onCancel={vi.fn()} onApply={vi.fn(async () => undefined)} onEvidence={vi.fn()} {...overrides} /></TooltipProvider>;
}

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(() => vi.unstubAllGlobals());

describe("shared quote threads", () => {
  it("keeps thread selection in the Genie header and loads older thread pages explicitly", async () => {
    const user = userEvent.setup();
    const onThreadSelect = vi.fn();
    const onOlderThreads = vi.fn();
    const onThreadsOpen = vi.fn();
    render(panel({ threads, conversationThreadId: "thread-a", onThreadSelect, onThreadsOpen, threadsHaveMore: true, onOlderThreads }));

    await user.click(screen.getByRole("button", { name: "Quote threads" }));
    expect(screen.getByText("Shared with people who can access this quote.")).toBeInTheDocument();
    expect(screen.getByRole("menuitemradio", { name: /Earlier conversation/ })).toHaveAttribute("aria-checked", "true");
    await user.click(screen.getByRole("menuitem", { name: "Older threads" }));
    expect(onOlderThreads).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("menuitemradio", { name: /Review delivery options/ }));
    expect(onThreadSelect).toHaveBeenCalledWith("thread-b");
    expect(onThreadsOpen).toHaveBeenCalledOnce();
  });

  it("allows a fresh thread while Genie runs and keeps explicit refresh available for detached work", async () => {
    const user = userEvent.setup();
    const onNewThread = vi.fn();
    const onRefreshThread = vi.fn();
    const props = { threads, conversationThreadId: "thread-a", onThreadSelect: vi.fn(), onNewThread, onRefreshThread, busy: true, newThreadDisabled: false };
    const view = render(panel(props));
    await user.click(screen.getByRole("button", { name: "New thread" }));
    expect(onNewThread).toHaveBeenCalledOnce();
    view.rerender(panel({ ...props, busy: false }));
    await user.click(screen.getByRole("button", { name: "Quote threads" }));
    await user.click(screen.getByRole("menuitem", { name: "Refresh thread" }));
    expect(onRefreshThread).toHaveBeenCalledOnce();
  });

  it("attributes shared human messages without inventing an author for earlier history", () => {
    const messages: ConversationMessage[] = [
      { id: "1", role: "user", kind: "text", content: "My quote question", authorEmail: "seller@example.com", authorRole: "seller" },
      { id: "2", role: "user", kind: "text", content: "Manager review", authorEmail: "avery@example.com", authorName: "Avery", authorRole: "manager" },
      { id: "3", role: "user", kind: "text", content: "Retained earlier question" },
    ];
    render(panel({ messages, currentUserEmail: "seller@example.com" }));
    expect(screen.getByText("You · Seller")).toBeInTheDocument();
    expect(screen.getByText("Avery · Manager")).toBeInTheDocument();
    expect(screen.getByLabelText("Message from Avery")).toHaveTextContent("Manager review");
    expect(screen.getByLabelText("Quote message")).toHaveTextContent("Retained earlier question");
  });

  it("does not jump to the end when earlier messages are prepended", () => {
    const messages: ConversationMessage[] = [{ id: "last", role: "assistant", kind: "answer", content: "Latest reply" }];
    const props = { messages, stages: [], historyHasMore: true, onEarlierMessages: vi.fn() };
    const view = render(panel(props));
    const calls = vi.mocked(Element.prototype.scrollIntoView).mock.calls.length;
    view.rerender(panel({ ...props, messages: [{ id: "first", role: "user", kind: "text", content: "Earlier question" }, ...messages] }));
    expect(Element.prototype.scrollIntoView).toHaveBeenCalledTimes(calls);
    expect(screen.getByRole("button", { name: "Earlier messages" })).toBeEnabled();
  });

  it("clears an unsubmitted prompt when the selected thread changes", async () => {
    const user = userEvent.setup();
    const view = render(panel({ conversationThreadId: "thread-a", ready: true }));
    await user.type(screen.getByRole("textbox", { name: "Message Genie" }), "Scope for thread A");
    view.rerender(panel({ conversationThreadId: "thread-b", ready: true }));
    expect(screen.getByRole("textbox", { name: "Message Genie" })).toHaveValue("");
  });
});
