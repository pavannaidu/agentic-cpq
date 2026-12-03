import {
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@databricks/appkit-ui/react";
import { ChevronDown, RefreshCw } from "lucide-react";
import type { QuoteThread } from "../types";

interface QuoteThreadPickerProps {
  threads: QuoteThread[];
  selectedId?: string;
  disabled?: boolean;
  loading?: boolean;
  error?: string;
  hasMore?: boolean;
  loadingMore?: boolean;
  onSelect: (threadId: string) => void;
  onOpen: () => void;
  onLoadMore: () => void;
  onRefresh: () => void;
  refreshDisabled?: boolean;
}

export function QuoteThreadPicker({ threads, selectedId, disabled, loading, error, hasMore, loadingMore, onSelect, onOpen, onLoadMore, onRefresh, refreshDisabled }: QuoteThreadPickerProps) {
  const selected = threads.find((thread) => thread.thread_id === selectedId);
  return (
    <DropdownMenu onOpenChange={(open) => { if (open) onOpen(); }}>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="sm" className="quote-thread-trigger" disabled={disabled} aria-label="Quote threads" title={selected?.title || "Quote threads"}>
          <span>{selected?.title || (loading ? "Loading…" : "Threads")}</span>
          <ChevronDown aria-hidden="true" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="quote-thread-menu">
        <DropdownMenuLabel>Threads for this quote</DropdownMenuLabel>
        <p className="quote-thread-menu-hint">Shared with people who can access this quote.</p>
        <DropdownMenuSeparator />
        {loading && threads.length === 0 ? <p className="quote-thread-menu-state" role="status">Loading threads…</p> : (
          <DropdownMenuRadioGroup value={selectedId ?? ""} onValueChange={onSelect} className="quote-thread-options">
            {threads.map((thread) => (
              <DropdownMenuRadioItem value={thread.thread_id} key={thread.thread_id} className="quote-thread-option" textValue={thread.title}>
                <span>
                  <strong>{thread.title}</strong>
                  <small>{threadDate(thread.updated_at)} · {thread.message_count} {thread.message_count === 1 ? "message" : "messages"}</small>
                </span>
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
        )}
        {error && <p className="quote-thread-menu-state" role="status">{error}</p>}
        {hasMore && (
          <DropdownMenuItem disabled={loadingMore} onSelect={(event) => { event.preventDefault(); onLoadMore(); }}>
            {loadingMore ? "Loading…" : "Older threads"}
          </DropdownMenuItem>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem disabled={!selectedId || refreshDisabled} onSelect={onRefresh}><RefreshCw aria-hidden="true" /> Refresh thread</DropdownMenuItem>
        {error && <DropdownMenuItem onSelect={(event) => { event.preventDefault(); onOpen(); }}><RefreshCw aria-hidden="true" /> Try again</DropdownMenuItem>}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function threadDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Earlier" : date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
