import { useState } from 'react';
import { ChevronDownIcon, SlidersHorizontalIcon, XIcon } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Sheet, SheetClose, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { FilterSelect, SearchField } from '@/components/page/list-toolbar';
import { useIsMobile } from '@/hooks/use-mobile';
import { CLASS_DATE_OPTIONS, DEFAULT_CLASS_DATES, SCHEDULE_OPTIONS } from '@/lib/bde-booking-filters';
import { DEFAULT_WHEN, TAUGHT_STATUSES } from '@/lib/bookings';
import { rangeLabel } from '@/lib/date-range';
import { ClassDateFilter } from './class-date-filter';

// The schedule select offers its default, Upcoming, as its empty value.
const OTHER_SCHEDULES = SCHEDULE_OPTIONS.filter((option) => option.value !== DEFAULT_WHEN);
// In the phone's filter sheet each select takes the whole width.
const IN_SHEET = 'w-full flex-none basis-auto sm:w-full';

const labelOf = (options, value) => options.find((option) => option.value === value)?.label;

/** A filter in force, under the phone's search box; pressing it opens the filters. */
function FilterChip({ children, onClick }) {
  return (
    <Button type="button" variant="secondary" size="sm" className="rounded-full font-normal" onClick={onClick}>
      {children}
      <ChevronDownIcon className="size-3.5" aria-hidden="true" />
    </Button>
  );
}

/**
 * The Demo and Diagnostic Bookings filters: the class date in a section of its
 * own -- Today, This Week, This Month, All Time or a Custom range picked on a
 * calendar, with the Indian dates it covers spelt out (ClassDateFilter) --
 * then search, booking status (`statuses`) and schedule, and Clear all filters
 * while any is off its default. `filters` are readBdeBookingFilters';
 * `onChange(updates)` takes URL values (null for a default) and `onClear()`
 * puts every one back. On a phone the search box stays, and the rest open in a
 * sheet from the bottom, with what is in force named under the search.
 */
export function BdeBookingFilters({ filters, statuses, onChange, onClear }) {
  const isMobile = useIsMobile();
  const [open, setOpen] = useState(false);

  const search = (
    <SearchField
      value={filters.q}
      onSearch={(text) => onChange({ q: text || null })}
      label="Search bookings"
      placeholder="Search student, parent or phone…"
      // The placeholder is set smaller to fit beside Filters; what is typed stays 16px, so iOS does not zoom.
      className={isMobile ? 'basis-0 [&_input::placeholder]:text-sm' : undefined}
    />
  );
  const statusSelect = (
    <FilterSelect
      label="Filter by booking status"
      placeholder="All statuses"
      value={filters.status}
      onChange={(value) => onChange({ status: value || null })}
      options={statuses}
      className={isMobile ? IN_SHEET : undefined}
    />
  );
  const scheduleSelect = (
    <FilterSelect
      label="Filter by schedule"
      placeholder="Upcoming"
      value={filters.when === DEFAULT_WHEN ? '' : filters.when}
      // Upcoming is the default, left out of the URL -- but a taught class reads every date by default,
      // so for one Upcoming is written out.
      onChange={(value) => onChange({ when: value || (TAUGHT_STATUSES.has(filters.status) ? DEFAULT_WHEN : null) })}
      options={OTHER_SCHEDULES}
      className={isMobile ? IN_SHEET : undefined}
    />
  );

  if (isMobile) {
    const dated = filters.dates !== DEFAULT_CLASS_DATES;
    const set = [dated, Boolean(filters.status), filters.when !== DEFAULT_WHEN].filter(Boolean).length;
    const show = () => setOpen(true);
    return (
      <div className="flex flex-col gap-2">
        <div className="flex gap-2">
          {search}
          <Button type="button" variant="outline" onClick={show} aria-haspopup="dialog">
            <SlidersHorizontalIcon aria-hidden="true" />
            Filters
            {set ? <Badge variant="secondary">{set}</Badge> : null}
          </Button>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <FilterChip onClick={show}>
            {filters.dates === 'custom' ? rangeLabel(filters.from, filters.to) : labelOf(CLASS_DATE_OPTIONS, filters.dates)}
          </FilterChip>
          {filters.status ? <FilterChip onClick={show}>{labelOf(statuses, filters.status)}</FilterChip> : null}
          <FilterChip onClick={show}>{labelOf(SCHEDULE_OPTIONS, filters.when) ?? 'Upcoming'}</FilterChip>
          {filters.filtered ? (
            <Button type="button" variant="ghost" size="sm" className="text-muted-foreground" onClick={onClear}>
              <XIcon className="size-4" />
              Clear all filters
            </Button>
          ) : null}
        </div>
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetContent side="bottom" className="max-h-[90dvh] gap-0 rounded-t-2xl">
            <SheetHeader className="pr-12">
              <SheetTitle>Filters</SheetTitle>
              <SheetDescription>Which bookings to list: their class date, status and schedule.</SheetDescription>
            </SheetHeader>
            <div className="flex min-h-0 flex-col gap-3 overflow-y-auto px-4 pb-4">
              <ClassDateFilter filters={filters} onChange={onChange} />
              {statusSelect}
              {scheduleSelect}
            </div>
            <SheetFooter className="flex-row border-t">
              <Button type="button" variant="outline" className="flex-1" onClick={onClear} disabled={!filters.filtered}>
                Clear all
              </Button>
              <SheetClose asChild>
                <Button type="button" className="flex-1">
                  Show bookings
                </Button>
              </SheetClose>
            </SheetFooter>
          </SheetContent>
        </Sheet>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <ClassDateFilter filters={filters} onChange={onChange} />
      <div className="flex flex-wrap items-center gap-2">
        {search}
        {statusSelect}
        {scheduleSelect}
        {filters.filtered ? (
          <Button variant="ghost" className="text-muted-foreground" onClick={onClear}>
            <XIcon className="size-4" />
            Clear all filters
          </Button>
        ) : null}
      </div>
    </div>
  );
}
