import { useState } from 'react';
import { Link } from 'react-router-dom';
import { BadgePercentIcon, SearchXIcon, SlidersHorizontalIcon, XIcon } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Sheet, SheetClose, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { useIsMobile, useIsTablet } from '@/hooks/use-mobile';
import { cn } from '@/lib/utils';
import { EmptyState } from '@/components/page/page';
import { FilterSelect, SearchField } from '@/components/page/list-toolbar';
import { Pagination } from '@/components/page/pagination';
import { ResponsiveList } from '@/components/page/responsive-list';
import { PlanTypeBadges } from '@/components/sales/syllabus-badges';
import { SyllabusActions } from '@/components/sales/syllabus-actions';
import { CatalogueSyllabusCard } from '@/components/sales/catalogue-syllabus-card';
import { BOARDS, GRADES, STRUCTURES, SUBTITLES, structureLabel } from '@/lib/sales';

// In a phone's filter sheet each select takes the whole width.
const IN_SHEET = 'w-full flex-none basis-auto sm:w-full';

/**
 * The catalogue's filters: search by title, structure, board and grade, and
 * Clear all filters while any is set. `filters` are the page's URL values
 * ('' for none); `onChange(updates)` takes URL values (null drops one). With
 * `sheet` (Plans & Pricing, not a choice made inside an enquiry or lead), a
 * phone keeps the search box and opens the three filters from a Filters button.
 */
export function CatalogueFilters({ filters, onChange, onClear, selecting = false, sheet = false }) {
  const filtered = Object.values(filters).some(Boolean);
  const isMobile = useIsMobile();
  const [open, setOpen] = useState(false);
  const inSheet = sheet && isMobile;
  const selectClass = inSheet ? IN_SHEET : selecting ? 'sm:w-36' : undefined;

  const search = (
    <SearchField
      value={filters.q}
      onSearch={(text) => onChange({ q: text || null })}
      label="Search plans"
      placeholder={selecting ? 'Search syllabuses…' : 'Search titles…'}
      className={inSheet ? 'basis-0' : selecting ? 'sm:max-w-md sm:flex-1 sm:basis-72' : undefined}
    />
  );
  const selects = (
    <>
      <FilterSelect
        label="Filter by structure"
        placeholder="All structures"
        value={filters.structure}
        onChange={(value) => onChange({ structure: value || null })}
        options={STRUCTURES}
        className={selectClass}
      />
      <FilterSelect
        label="Filter by board"
        placeholder="All boards"
        value={filters.board}
        onChange={(value) => onChange({ board: value || null })}
        options={BOARDS}
        className={selectClass}
      />
      <FilterSelect
        label="Filter by grade"
        placeholder="All grades"
        value={filters.grade}
        onChange={(value) => onChange({ grade: value || null })}
        options={GRADES}
        className={selectClass}
      />
    </>
  );
  const clear = filtered ? (
    <Button variant="ghost" className="text-muted-foreground" onClick={onClear}>
      <XIcon className="size-4" />
      Clear all filters
    </Button>
  ) : null;

  if (inSheet) {
    const set = [filters.structure, filters.board, filters.grade].filter(Boolean).length;
    return (
      <div className="flex flex-col gap-2">
        <div className="flex gap-2">
          {search}
          <Button type="button" variant="outline" onClick={() => setOpen(true)} aria-haspopup="dialog">
            <SlidersHorizontalIcon aria-hidden="true" />
            Filters
            {set ? <Badge variant="secondary">{set}</Badge> : null}
          </Button>
        </div>
        {clear ? <div>{clear}</div> : null}
        <Sheet open={open} onOpenChange={setOpen}>
          <SheetContent side="bottom" className="max-h-[90dvh] gap-0 rounded-t-2xl">
            <SheetHeader className="pr-12">
              <SheetTitle>Filters</SheetTitle>
              <SheetDescription>Which plans to list: their structure, board and grade.</SheetDescription>
            </SheetHeader>
            <div className="flex min-h-0 flex-col gap-3 overflow-y-auto px-4 pb-4">{selects}</div>
            <SheetFooter className="flex-row border-t">
              <Button type="button" variant="outline" className="flex-1" onClick={onClear} disabled={!filtered}>
                Clear all
              </Button>
              <SheetClose asChild>
                <Button type="button" className="flex-1">
                  Show plans
                </Button>
              </SheetClose>
            </SheetFooter>
          </SheetContent>
        </Sheet>
      </div>
    );
  }

  return (
    <div className={selecting ? 'flex flex-wrap items-center gap-3' : 'flex flex-wrap items-center gap-2'}>
      {search}
      {selects}
      {clear}
    </div>
  );
}

/** A plan's classes as one line: "38 Regular · 19 Revision", or a Bridge Course's "30 classes over 30 days". */
function classSummary(row) {
  if (row.structure === 'BRIDGE_COURSE') return `${row.totals.bridge ?? 0} classes over ${row.chapter_count} days`;
  return `${row.totals.regular ?? 0} Regular · ${row.totals.revision ?? 0} Revision`;
}

/**
 * The plans on sale, as a BDE quotes them (the catalogue): each syllabus's
 * title and version, grade and board, structure, plan types and classes --
 * the revision it sells. A table where it fits, a card per plan on a narrow
 * screen; empty, it says why.
 */
export function CatalogueList({ rows, total, page, pageSize, filtered, pending, onChange, onClear, onSelect, enquiry }) {
  const tablet = useIsTablet();
  const open = (row) => `/plans/${row.id}`;
  const columns = [
    {
      key: 'title',
      header: 'Plan',
      className: 'min-w-44 whitespace-normal max-[1400px]:min-w-40',
      cell: (row) => (
        <>
          <Link to={open(row)} className="font-medium hover:underline">
            {row.title}
          </Link>
          <p className="text-muted-foreground mt-1 text-xs">{row.subtitle ?? SUBTITLES[row.structure]}</p>
        </>
      ),
    },
    { key: 'grade', header: 'Grade', className: 'whitespace-nowrap', cell: (row) => `Grade ${row.grade}` },
    { key: 'board', header: 'Board', cell: (row) => row.board },
    { key: 'version', header: 'Version', className: 'text-muted-foreground whitespace-normal', cell: (row) => row.syllabus_version || '—' },
    { key: 'structure', header: 'Structure', className: 'whitespace-normal', cell: (row) => structureLabel(row.structure) },
    { key: 'plans', header: 'Sold as', className: 'min-w-36 whitespace-normal', cell: (row) => <PlanTypeBadges planTypes={row.plan_types} /> },
    { key: 'classes', header: 'Classes', className: 'min-w-24 whitespace-normal tabular-nums', cell: classSummary },
    {
      key: 'pdf',
      header: 'Syllabus PDF',
      // Narrow enough for the PDF buttons to wrap one under another, so the table fits a laptop's width.
      className: 'min-w-48 whitespace-normal',
      cell: (row) => <SyllabusActions syllabus={row} enquiry={enquiry} />,
    },
    {
      key: 'open',
      header: { srOnly: 'Open' },
      headerClassName: 'w-24',
      cell: (row) =>
        onSelect ? (
          <Button size="sm" onClick={() => onSelect(row)} disabled={pending} aria-label={`Select ${row.title}`}>
            Select syllabus
          </Button>
        ) : (
          <Button variant="outline" size="sm" asChild>
            <Link to={open(row)} aria-label={`Open ${row.title}`}>
              Open
            </Link>
          </Button>
        ),
    },
  ];

  const renderCard = (row) => (
    <article className="bg-card flex h-full flex-col gap-3 rounded-xl border p-4 max-md:gap-2 max-md:p-3">
      <div className="min-w-0">
        <h2 className="font-medium">
          <Link to={open(row)} className="hover:underline">
            {row.title}
          </Link>
        </h2>
        <p className="text-muted-foreground mt-1 text-sm">{row.subtitle ?? SUBTITLES[row.structure]}</p>
        <p className="text-muted-foreground text-sm">
          {[`Grade ${row.grade}`, row.board, row.syllabus_version, structureLabel(row.structure)].filter(Boolean).join(' · ')}
        </p>
      </div>
      <PlanTypeBadges planTypes={row.plan_types} />
      <SyllabusActions syllabus={row} enquiry={enquiry} tiles />
      <div className="mt-auto flex flex-wrap items-center justify-between gap-2 border-t pt-3 text-sm">
        <span className="text-muted-foreground tabular-nums">{classSummary(row)}</span>
        {onSelect ? (
          <Button size="sm" onClick={() => onSelect(row)} disabled={pending} aria-label={`Select ${row.title}`}>
            Select syllabus
          </Button>
        ) : (
          <Button variant="outline" size="sm" asChild>
            <Link to={open(row)} aria-label={`Open ${row.title}`}>
              Open
            </Link>
          </Button>
        )}
      </div>
    </article>
  );

  // A tablet's table: the plan's facts under its title, then what it is sold as and its PDF.
  const tabletColumns = [
    {
      key: 'title',
      header: 'Plan',
      className: 'whitespace-normal',
      cell: (row) => (
        <>
          {columns[0].cell(row)}
          <p className="text-muted-foreground mt-1 text-xs">
            {[`Grade ${row.grade}`, row.board, row.syllabus_version, structureLabel(row.structure)].filter(Boolean).join(' · ')}
          </p>
        </>
      ),
    },
    {
      key: 'plans',
      header: 'Sold as · Classes',
      className: 'whitespace-normal',
      cell: (row) => (
        <div className="flex flex-col items-start gap-1">
          <PlanTypeBadges planTypes={row.plan_types} />
          <span className="text-muted-foreground text-xs tabular-nums">{classSummary(row)}</span>
        </div>
      ),
    },
    { key: 'pdf', header: 'Syllabus PDF', className: 'whitespace-normal', cell: columns.find((column) => column.key === 'pdf').cell },
    columns.at(-1),
  ];
  // Cells set a little closer than elsewhere: nine columns have to fit beside the sidebar.
  const closer = (list) =>
    list.map((column) => ({
      ...column,
      className: cn('px-3 max-[1400px]:px-2', column.className),
      headerClassName: cn('px-3 max-[1400px]:px-2', column.headerClassName),
    }));

  let body;
  if (rows.length) {
    body = onSelect ? (
      <ul aria-label="Plans on sale" aria-busy={pending || undefined} className="@container flex min-w-0 flex-col gap-4">
        {rows.map((row) => (
          <li key={`${row.id}:${row.revision}`} className="min-w-0">
            <CatalogueSyllabusCard syllabus={row} enquiry={enquiry} pending={pending} onSelect={onSelect} />
          </li>
        ))}
      </ul>
    ) : (
      <ResponsiveList
        label="Plans on sale"
        columns={closer(tablet ? tabletColumns : columns)}
        rows={rows}
        pending={pending}
        minTableWidth={tablet ? 600 : 940}
        renderCard={renderCard}
      />
    );
  } else if (total > 0) {
    body = (
      <EmptyState
        icon={SearchXIcon}
        title="Nothing on this page"
        description="This page is past the last one."
        action={
          <Button variant="outline" onClick={() => onChange({ page: null })}>
            Go to the first page
          </Button>
        }
      />
    );
  } else if (filtered) {
    body = (
      <EmptyState
        icon={SearchXIcon}
        title="No plans match these filters"
        description="Try another search, structure, board or grade, or clear the filters."
        action={
          <Button variant="outline" onClick={onClear}>
            Clear all filters
          </Button>
        }
      />
    );
  } else {
    body = (
      <EmptyState
        icon={BadgePercentIcon}
        title="No plans on sale yet"
        description="Plans appear here once an administrator publishes them in Syllabus & Plans."
      />
    );
  }

  return (
    <>
      {body}
      {total > 0 ? (
        <Pagination page={page} pageSize={pageSize} total={total} pending={pending} onPageChange={(next) => onChange({ page: String(next) })} />
      ) : null}
    </>
  );
}
