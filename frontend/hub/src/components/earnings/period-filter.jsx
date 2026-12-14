import { useRef, useState } from 'react';
import { CalendarIcon, CheckIcon, ChevronDownIcon, XIcon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Sheet, SheetClose, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from '@/components/ui/sheet';
import { useIsMobile } from '@/hooks/use-mobile';
import { monthLabel } from '@/lib/earnings';
import { cn } from '@/lib/utils';

// A Select item cannot have '' as its value: all time is this inside the dropdown, '' outside it.
const ALL = 'all';

/**
 * All time, then the months the API offers for the page (`months`, "YYYY-MM",
 * newest first) -- with the chosen month added in order should the list not
 * have it, so the filter always names what the page shows.
 */
function periodOptions(months, value) {
  let list = months || [];
  if (value && !list.includes(value)) list = [...list, value].sort().reverse();
  return [{ value: '', label: 'All time' }, ...list.map((month) => ({ value: month, label: monthLabel(month) }))];
}

/**
 * The earnings period -- all time, or one month -- for the Tutor Earnings
 * pages and My Earnings alike. `value` is "YYYY-MM" or '' for all time, and
 * `onChange(value)` gets the period picked. On a wide screen it is a compact
 * dropdown; on a phone a full-width button that opens the periods in a sheet
 * from the bottom, where picking one applies it and closes the sheet.
 * `note`, what the period filters, is read out in the sheet.
 */
export function PeriodFilter({ months, value, onChange, note, className }) {
  const mobile = useIsMobile();
  const options = periodOptions(months, value);
  const label = monthLabel(value);
  if (mobile) return <PeriodSheet options={options} value={value || ''} label={label} onChange={onChange} note={note} className={className} />;
  return (
    <Select value={value || ALL} onValueChange={(next) => onChange(next === ALL ? '' : next)}>
      <SelectTrigger aria-label="Period" className={cn('w-48 shrink-0', className)}>
        <span className="flex min-w-0 items-center gap-2">
          <CalendarIcon aria-hidden="true" />
          <SelectValue className="truncate" />
        </span>
      </SelectTrigger>
      {/* Under the button, never over it or the cards; a long list of months scrolls. */}
      <SelectContent position="popper" align="start" className="max-h-[min(20rem,var(--radix-select-content-available-height))]">
        {options.map((option) => (
          <SelectItem key={option.value || ALL} value={option.value || ALL}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

function PeriodSheet({ options, value, label, onChange, note, className }) {
  const [open, setOpen] = useState(false);
  // The period in effect: it has the focus when the sheet opens, scrolled to however long the list.
  const chosen = useRef(null);
  const pick = (next) => {
    setOpen(false);
    if (next !== value) onChange(next);
  };
  return (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild>
        <Button
          type="button"
          variant="outline"
          aria-label={`Period: ${label}`}
          className={cn('h-10 w-full min-w-0 justify-between px-3 font-normal', className)}
        >
          <span className="flex min-w-0 items-center gap-2">
            <CalendarIcon className="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
            <span className="text-muted-foreground shrink-0">Period</span>
            <span className="truncate font-medium">{label}</span>
          </span>
          <ChevronDownIcon className="text-muted-foreground size-4 shrink-0" aria-hidden="true" />
        </Button>
      </SheetTrigger>
      <SheetContent
        side="bottom"
        showCloseButton={false}
        className="max-h-[85dvh] gap-0 rounded-t-2xl p-0 pb-[env(safe-area-inset-bottom)]"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          chosen.current?.focus();
        }}
        {...(note ? {} : { 'aria-describedby': undefined })}
      >
        <SheetHeader className="flex-row items-start justify-between gap-3 border-b p-4">
          <div className="min-w-0">
            <SheetTitle>Select period</SheetTitle>
            {note ? <SheetDescription className="mt-1 text-xs">{note}</SheetDescription> : null}
          </div>
          <SheetClose asChild>
            <Button type="button" variant="outline" size="icon-sm" className="shrink-0">
              <XIcon aria-hidden="true" />
              <span className="sr-only">Close</span>
            </Button>
          </SheetClose>
        </SheetHeader>
        <ul aria-label="Periods" className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-2">
          {options.map((option) => {
            const selected = option.value === value;
            return (
              <li key={option.value || ALL}>
                <button
                  type="button"
                  ref={selected ? chosen : undefined}
                  aria-pressed={selected}
                  onClick={() => pick(option.value)}
                  className={cn(
                    'hover:bg-muted/50 focus-visible:ring-ring/50 flex min-h-12 w-full items-center justify-between gap-3 rounded-lg px-3 text-left text-sm outline-none focus-visible:ring-[3px]',
                    selected && 'bg-muted font-medium'
                  )}
                >
                  {option.label}
                  {selected ? <CheckIcon className="text-primary size-4 shrink-0" aria-hidden="true" /> : null}
                </button>
              </li>
            );
          })}
        </ul>
      </SheetContent>
    </Sheet>
  );
}
