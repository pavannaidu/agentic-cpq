import { TooltipProvider } from "@databricks/appkit-ui/react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterAll, beforeAll, describe, expect, it, vi } from "vitest";
import type { ViewRole } from "../types";
import { WorkspaceHeader } from "./WorkspaceHeader";

beforeAll(() => {
  vi.stubGlobal("ResizeObserver", class ResizeObserverStub {
    observe() {}
    unobserve() {}
    disconnect() {}
  });
  Object.defineProperty(Element.prototype, "scrollIntoView", {
    configurable: true,
    value: vi.fn(),
  });
});

afterAll(() => {
  vi.unstubAllGlobals();
  Reflect.deleteProperty(Element.prototype, "scrollIntoView");
});

function renderHeader({
  allowedRoles = ["seller", "manager"],
  role = "seller",
  busy = false,
  agentBusy = false,
  canManage = true,
  onAccountChange = vi.fn(),
  onCreateAccount = vi.fn(),
  onEditAccount = vi.fn(),
  onRoleChange = vi.fn(),
  onOpenAdmin = vi.fn(),
  onNewQuote = vi.fn(),
  newQuoteDisabled = false,
  onHistory = vi.fn(),
  historyDisabled = false,
  onToggleTheme = vi.fn(),
}: {
  allowedRoles?: ViewRole[];
  role?: ViewRole;
  busy?: boolean;
  agentBusy?: boolean;
  canManage?: boolean;
  onAccountChange?: (accountId: string) => void;
  onCreateAccount?: () => void;
  onEditAccount?: () => void;
  onRoleChange?: (role: ViewRole) => void;
  onOpenAdmin?: () => void;
  onNewQuote?: () => void;
  newQuoteDisabled?: boolean;
  onHistory?: () => void;
  historyDisabled?: boolean;
  onToggleTheme?: () => void;
} = {}) {
  return render(
    <TooltipProvider>
      <WorkspaceHeader
        accounts={[
          { account_id: "account-1", name: "River Dental" },
          { account_id: "account-2", name: "Lake Dental" },
        ]}
        accountId="account-1"
        user={{ username: "Avery Johnson", email: "avery@example.com", authenticated: true, can_manage: canManage }}
        role={role}
        allowedRoles={allowedRoles}
        dark={false}
        busy={busy}
        agentBusy={agentBusy}
        onAccountChange={onAccountChange}
        onCreateAccount={onCreateAccount}
        onEditAccount={onEditAccount}
        onRoleChange={onRoleChange}
        onOpenAdmin={onOpenAdmin}
        onNewQuote={onNewQuote}
        newQuoteDisabled={newQuoteDisabled}
        onHistory={onHistory}
        historyDisabled={historyDisabled}
        onToggleTheme={onToggleTheme}
      />
    </TooltipProvider>,
  );
}

describe("WorkspaceHeader identity menu", () => {
  it("keeps the product brand primary and orders New quote, History, then User", () => {
    renderHeader();
    const header = screen.getByRole("banner");
    const actions = header.querySelector(".header-actions");
    expect(actions).not.toBeNull();

    const newQuote = within(actions as HTMLElement).getByRole("button", { name: "New quote" });
    const history = within(actions as HTMLElement).getByRole("button", { name: "Open quote history" });
    const userMenu = within(actions as HTMLElement).getByRole("button", { name: "User menu for Avery Johnson, Seller role" });

    expect(within(header).getByRole("heading", { name: "Agentic CPQ" })).toBeInTheDocument();
    expect(within(actions as HTMLElement).getAllByRole("button")).toEqual([newQuote, history, userMenu]);
    expect(within(header).queryByRole("link", { name: "User guide" })).not.toBeInTheDocument();
    expect(within(header).getByRole("combobox", { name: "Select quote account" })).toBeInTheDocument();
    expect(within(header).queryByText("Account", { exact: true })).not.toBeInTheDocument();
    expect(within(header).queryByRole("heading", { name: "Quote Workspace" })).not.toBeInTheDocument();
    expect(within(header).queryByText("Powered by Databricks")).not.toBeInTheDocument();
  });

  it("starts a new quote from the primary header action and explains it with a tooltip", async () => {
    const user = userEvent.setup();
    const onNewQuote = vi.fn();
    renderHeader({ onNewQuote });

    const newQuote = screen.getByRole("button", { name: "New quote" });
    expect(newQuote).toHaveClass("new-quote-button");

    await user.hover(newQuote);
    expect(await screen.findByRole("tooltip")).toHaveTextContent("Start a new quote");
    await user.click(newQuote);

    expect(onNewQuote).toHaveBeenCalledOnce();
  });

  it("disables New quote during mutations, Genie requests, or a pristine quote", () => {
    const { unmount } = renderHeader({ busy: true });
    expect(screen.getByRole("button", { name: "New quote" })).toBeDisabled();

    unmount();
    const agentView = renderHeader({ agentBusy: true });
    expect(screen.getByRole("button", { name: "New quote" })).toBeDisabled();

    agentView.unmount();
    renderHeader({ newQuoteDisabled: true });
    expect(screen.getByRole("button", { name: "New quote" })).toBeDisabled();
  });

  it("keeps the user guide in the user menu", async () => {
    const user = userEvent.setup();
    renderHeader();

    await user.click(screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" }));

    const about = screen.getByRole("menuitem", { name: "User guide" });
    expect(about).toHaveAttribute("href", "/info");
    expect(about.tagName).toBe("A");
  });

  it("keeps History and theme available while Genie is working", async () => {
    const user = userEvent.setup();
    const onHistory = vi.fn();
    const onToggleTheme = vi.fn();
    renderHeader({ agentBusy: true, onHistory, onToggleTheme });

    const history = screen.getByRole("button", { name: "Open quote history" });
    expect(history).toBeEnabled();
    await user.click(history);
    expect(onHistory).toHaveBeenCalledOnce();

    await user.click(screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" }));
    const theme = screen.getByRole("menuitem", { name: "Dark theme" });
    expect(theme).not.toHaveAttribute("aria-disabled", "true");
    await user.click(theme);
    expect(onToggleTheme).toHaveBeenCalledOnce();
    expect(onHistory).toHaveBeenCalledOnce();
  });

  it("locks History separately during a quote action", async () => {
    const user = userEvent.setup();
    const onHistory = vi.fn();
    renderHeader({ historyDisabled: true, onHistory });

    const history = screen.getByRole("button", { name: "Open quote history" });
    expect(history).toBeDisabled();
    await user.click(history);
    expect(onHistory).not.toHaveBeenCalled();
  });

  it("removes the standalone View selector and switches to an allowed Manager view", async () => {
    const user = userEvent.setup();
    const onRoleChange = vi.fn();
    renderHeader({ onRoleChange });

    expect(screen.queryByRole("combobox", { name: "Select quote view" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" }));

    const seller = screen.getByRole("menuitemradio", { name: "Seller" });
    const manager = screen.getByRole("menuitemradio", { name: "Manager" });
    expect(seller).toHaveAttribute("aria-checked", "true");
    expect(manager).toHaveAttribute("aria-checked", "false");

    await user.click(manager);
    expect(onRoleChange).toHaveBeenCalledOnce();
    expect(onRoleChange).toHaveBeenCalledWith("manager");
  });

  it("shows only role options granted to the signed-in user", async () => {
    const user = userEvent.setup();
    renderHeader({ allowedRoles: ["seller"] });

    await user.click(screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" }));

    expect(screen.getByRole("menuitemradio", { name: "Seller" })).toBeInTheDocument();
    expect(screen.queryByRole("menuitemradio", { name: "Manager" })).not.toBeInTheDocument();
  });

  it("keeps identity details available while busy but prevents role switching", async () => {
    const user = userEvent.setup();
    const onRoleChange = vi.fn();
    renderHeader({ busy: true, onRoleChange });

    expect(screen.getByRole("combobox", { name: "Select quote account" })).toBeDisabled();

    const trigger = screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" });
    expect(trigger).toBeEnabled();
    await user.click(trigger);

    const seller = screen.getByRole("menuitemradio", { name: "Seller" });
    const manager = screen.getByRole("menuitemradio", { name: "Manager" });
    expect(seller).toHaveAttribute("aria-disabled", "true");
    expect(manager).toHaveAttribute("aria-disabled", "true");

    fireEvent.click(manager);
    expect(onRoleChange).not.toHaveBeenCalled();
  });

  it("allows searching and changing accounts during Genie while locking account management", async () => {
    const user = userEvent.setup();
    const onAccountChange = vi.fn();
    const onCreateAccount = vi.fn();
    const onEditAccount = vi.fn();
    renderHeader({ agentBusy: true, onAccountChange, onCreateAccount, onEditAccount });

    const trigger = screen.getByRole("combobox", { name: "Select quote account" });
    expect(trigger).toBeEnabled();
    await user.click(trigger);

    const create = screen.getByRole("button", { name: "New account" });
    const details = screen.getByRole("button", { name: "Account details" });
    expect(create).toBeDisabled();
    expect(details).toBeDisabled();
    await user.click(create);
    await user.click(details);
    expect(onCreateAccount).not.toHaveBeenCalled();
    expect(onEditAccount).not.toHaveBeenCalled();

    fireEvent.change(screen.getByPlaceholderText("Search accounts…"), { target: { value: "L" } });
    const results = within(screen.getByRole("listbox", { name: "Account results" }));
    await user.click(results.getByRole("option", { name: "Lake Dental" }));

    expect(onAccountChange).toHaveBeenCalledExactlyOnceWith("account-2");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  });

  it("allows role changes during Genie while locking workspace settings", async () => {
    const user = userEvent.setup();
    const onRoleChange = vi.fn();
    const onOpenAdmin = vi.fn();
    renderHeader({ agentBusy: true, onRoleChange, onOpenAdmin });

    await user.click(screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" }));
    const settings = screen.getByRole("menuitem", { name: "Workspace settings" });
    expect(settings).toHaveAttribute("aria-disabled", "true");
    fireEvent.click(settings);
    expect(onOpenAdmin).not.toHaveBeenCalled();

    const manager = screen.getByRole("menuitemradio", { name: "Manager" });
    expect(manager).not.toHaveAttribute("aria-disabled", "true");
    await user.click(manager);
    expect(onRoleChange).toHaveBeenCalledExactlyOnceWith("manager");
  });

  it("opens workspace settings from the manager's user menu", async () => {
    const user = userEvent.setup();
    const onOpenAdmin = vi.fn();
    renderHeader({ onOpenAdmin });

    await user.click(screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" }));
    await user.click(screen.getByRole("menuitem", { name: "Workspace settings" }));

    expect(onOpenAdmin).toHaveBeenCalledOnce();
  });

  it("does not expose workspace settings without manager permission", async () => {
    const user = userEvent.setup();
    renderHeader({ canManage: false, allowedRoles: ["seller"] });

    await user.click(screen.getByRole("button", { name: "User menu for Avery Johnson, Seller role" }));

    expect(screen.queryByRole("menuitem", { name: "Workspace settings" })).not.toBeInTheDocument();
  });
});
