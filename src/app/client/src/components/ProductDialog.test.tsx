import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import type { Product } from "../types";

const mocks = vi.hoisted(() => ({ products: vi.fn() }));
vi.mock("../api", () => ({ api: { products: mocks.products } }));
import { ProductDialog } from "./ProductDialog";

class TestResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

const LOCAL_PRODUCTS: Product[] = [
  { sku: "SCAN-100", title: "Digital Intraoral Scanner", category: "Digital imaging", unit_price: 18_500, warranty_eligible: true },
  { sku: "CHAIR-200", title: "Patient Chair", category: "Operatory", unit_price: 9_250 },
];

function renderDialog(onAdd = vi.fn(async () => undefined), onOpenChange = vi.fn()) {
  const view = render(
    <ProductDialog open products={LOCAL_PRODUCTS} role="seller" accountId="account-1" draftId="draft-1" onOpenChange={onOpenChange} onAdd={onAdd} />,
  );
  return { onAdd, onOpenChange, ...view };
}

function search(query: string) {
  fireEvent.change(screen.getByPlaceholderText("Search products, SKUs, or categories…"), { target: { value: query } });
}

async function advanceSearch(milliseconds = 220) {
  await act(async () => { await vi.advanceTimersByTimeAsync(milliseconds); });
}

describe("ProductDialog catalog search", () => {
  beforeAll(() => {
    vi.stubGlobal("ResizeObserver", TestResizeObserver);
    Object.defineProperty(Element.prototype, "scrollIntoView", { configurable: true, value: vi.fn() });
  });
  beforeEach(() => {
    vi.useFakeTimers();
    mocks.products.mockReset();
  });
  afterEach(() => { vi.useRealTimers(); });
  afterAll(() => {
    vi.unstubAllGlobals();
    Reflect.deleteProperty(Element.prototype, "scrollIntoView");
  });

  it("prompts for two characters without displaying or searching the bootstrap catalog", async () => {
    renderDialog();
    expect(screen.getByText("Enter at least 2 characters to search products.")).toBeInTheDocument();
    expect(screen.queryByText("Digital Intraoral Scanner")).not.toBeInTheDocument();
    search("x");
    await advanceSearch();
    expect(screen.getByText("Enter at least 2 characters to search products.")).toBeInTheDocument();
    expect(mocks.products).not.toHaveBeenCalled();
  });

  it("debounces account-scoped server search and keeps ranked hits without literal filtering", async () => {
    const hit: Product = { sku: "CAD-410", title: "Chairside Milling Unit", category: "CAD/CAM", unit_price: 42_000 };
    mocks.products.mockResolvedValue({ results: [hit] });
    renderDialog();
    search("same day restorations");
    await advanceSearch(219);
    expect(mocks.products).not.toHaveBeenCalled();
    await advanceSearch(1);
    expect(mocks.products).toHaveBeenCalledOnce();
    const [query, role, signal, context] = mocks.products.mock.calls[0];
    expect(query).toBe("same day restorations");
    expect(role).toBe("seller");
    expect(signal).toBeInstanceOf(AbortSignal);
    expect(signal.aborted).toBe(false);
    expect(context).toEqual({ accountId: "account-1", draftId: "draft-1" });
    expect(screen.getByText("Chairside Milling Unit")).toBeInTheDocument();
    expect(screen.queryByText("Digital Intraoral Scanner")).not.toBeInTheDocument();
    search("patient chair");
    expect(screen.queryByText("Chairside Milling Unit")).not.toBeInTheDocument();
    expect(screen.queryByText("Patient Chair")).not.toBeInTheDocument();
    expect(mocks.products).toHaveBeenCalledOnce();
  });

  it("aborts an in-flight search when the query changes", async () => {
    mocks.products.mockReturnValue(new Promise(() => undefined));
    renderDialog();
    search("scanner");
    await advanceSearch();
    const signal = mocks.products.mock.calls[0][2] as AbortSignal;
    expect(signal.aborted).toBe(false);
    search("scanner cart");
    expect(signal.aborted).toBe(true);
  });

  it("shows loading feedback and invokes both selection callbacks", async () => {
    let resolveSearch!: (value: { results: Product[] }) => void;
    mocks.products.mockReturnValue(new Promise((resolve) => { resolveSearch = resolve; }));
    const { onAdd, onOpenChange } = renderDialog();
    search("digital workflow");
    await advanceSearch();
    expect(screen.getByRole("status", { name: "Searching catalog" })).toBeInTheDocument();
    await act(async () => resolveSearch({ results: [LOCAL_PRODUCTS[0]] }));
    fireEvent.click(screen.getByText("Digital Intraoral Scanner"));
    await act(async () => undefined);
    expect(onAdd).toHaveBeenCalledWith(LOCAL_PRODUCTS[0]);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it("shows an inline search error without falling back to local products", async () => {
    mocks.products.mockRejectedValueOnce(new Error("offline"));
    renderDialog();
    search("scanner");
    await advanceSearch();
    expect(screen.getByRole("alert")).toHaveTextContent("Catalog search is unavailable. Please try again.");
    expect(screen.queryByText("Digital Intraoral Scanner")).not.toBeInTheDocument();
    mocks.products.mockResolvedValueOnce({ results: [] });
    search("unobtainium");
    await advanceSearch();
    expect(screen.getByText("No catalog products match that search.")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the dialog open and shows an inline error when adding fails", async () => {
    mocks.products.mockResolvedValue({ results: [LOCAL_PRODUCTS[0]] });
    const onAdd = vi.fn().mockRejectedValue(new Error("write failed"));
    const { onOpenChange } = renderDialog(onAdd);
    search("scanner");
    await advanceSearch();
    fireEvent.click(screen.getByText("Digital Intraoral Scanner"));
    await act(async () => undefined);
    expect(onAdd).toHaveBeenCalledWith(LOCAL_PRODUCTS[0]);
    expect(onOpenChange).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveTextContent("Unable to add this product. Please try again.");
    expect(screen.getByRole("dialog", { name: "Add product" })).toBeInTheDocument();
  });

  it("shows the account price and quote quantity while selecting an increment of one", async () => {
    const hit: Product = {
      ...LOCAL_PRODUCTS[0], unit_price: 17_450, list_price: 18_500, in_quote_quantity: 3,
      care_plan: { sku: "CARE-SCAN", title: "Scanner care", rate: 0.1, unit_price: 1745 },
    };
    mocks.products.mockResolvedValue({ results: [hit] });
    const { onAdd } = renderDialog();
    search("scanner");
    await advanceSearch();
    expect(screen.getByText("$17,450")).toBeInTheDocument();
    expect(screen.getByText("On quote: 3 · add 1")).toBeInTheDocument();
    fireEvent.click(screen.getByText("Digital Intraoral Scanner"));
    await act(async () => undefined);
    expect(onAdd).toHaveBeenCalledOnce();
    expect(onAdd).toHaveBeenCalledWith(hit);
  });

  it("aborts searches for an old account or draft and ignores their late results", async () => {
    let resolveOld!: (value: { results: Product[] }) => void;
    mocks.products
      .mockReturnValueOnce(new Promise((resolve) => { resolveOld = resolve; }))
      .mockResolvedValueOnce({ results: [LOCAL_PRODUCTS[1]] });
    const { rerender, onAdd, onOpenChange } = renderDialog();
    search("equipment");
    await advanceSearch();
    const oldSignal = mocks.products.mock.calls[0][2] as AbortSignal;
    rerender(<ProductDialog open products={LOCAL_PRODUCTS} role="manager" accountId="account-2" draftId="draft-2" onAdd={onAdd} onOpenChange={onOpenChange} />);
    expect(oldSignal.aborted).toBe(true);
    await advanceSearch();
    await act(async () => resolveOld({ results: [LOCAL_PRODUCTS[0]] }));
    expect(mocks.products.mock.calls[1][3]).toEqual({ accountId: "account-2", draftId: "draft-2" });
    expect(screen.getByText("Patient Chair")).toBeInTheDocument();
    expect(screen.queryByText("Digital Intraoral Scanner")).not.toBeInTheDocument();
  });
});
