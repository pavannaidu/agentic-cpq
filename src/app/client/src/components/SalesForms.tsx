import { Input, Label, ScrollArea, Sheet, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle, Textarea } from "@databricks/appkit-ui/react";
import type { ReactNode } from "react";

export function SalesField({ id, label, value, onChange, multiline, type = "text", disabled, required, maxLength = 200, hint }: {
  id: string; label: string; value: string; onChange: (value: string) => void;
  multiline?: boolean; type?: string; disabled?: boolean; required?: boolean; maxLength?: number; hint?: string;
}) {
  const attributes = { id, value, disabled, required, maxLength, "aria-describedby": hint ? `${id}-hint` : undefined, onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => onChange(event.target.value) };
  return <div className={`sales-field${multiline ? " sales-field-wide" : ""}`}>
    <Label htmlFor={id}>{label}{required ? " *" : ""}</Label>
    {multiline ? <Textarea {...attributes} rows={3} /> : <Input {...attributes} type={type} />}
    {hint && <p id={`${id}-hint`} className="sales-hint">{hint}</p>}
  </div>;
}

export function SalesDetailsSheet({ open, onOpenChange, title, description, children, footer }: {
  open: boolean; onOpenChange: (open: boolean) => void; title: string; description: string; children: ReactNode; footer: ReactNode;
}) {
  return <Sheet open={open} onOpenChange={onOpenChange}>
    <SheetContent side="right" className="sales-details-sheet">
      <SheetHeader><SheetTitle>{title}</SheetTitle><SheetDescription>{description}</SheetDescription></SheetHeader>
      <ScrollArea className="sales-details-scroll">{children}</ScrollArea>
      <SheetFooter className="sales-details-footer">{footer}</SheetFooter>
    </SheetContent>
  </Sheet>;
}

export function salesError(cause: unknown, fallback: string) {
  return cause instanceof Error && cause.message ? cause.message : fallback;
}
