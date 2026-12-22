import { Link } from 'react-router-dom';
import { ChevronRightIcon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { ResponsiveList } from '@/components/page/responsive-list';
import { useIsTablet } from '@/hooks/use-mobile';
import { slotLabel } from '@/lib/enquiries';
import { cn } from '@/lib/utils';
import { EnquiryStatusBadge } from './enquiry-badges';

const enquiryPath = (enquiry) => `/enquiries/${enquiry.id}`;
// The width the table needs with long names, statuses and dates; narrower areas show cards.
const MIN_TABLE_WIDTH = 1100;
const nextBooking = (enquiry) => (enquiry.next_booking ? slotLabel(enquiry.next_booking) : '—');

// The table's columns, in the order the administrators' Leads list shares (less its owner columns).
const COLUMNS = [
  {
    key: 'parent',
    header: 'Parent',
    cell: (enquiry) => (
      <Link to={enquiryPath(enquiry)} className="font-medium hover:underline">
        {enquiry.parent_name}
      </Link>
    ),
  },
  { key: 'phone', header: 'Phone', className: 'text-muted-foreground tabular-nums', cell: (enquiry) => enquiry.phone },
  { key: 'student', header: 'Student', cell: (enquiry) => enquiry.student_name },
  { key: 'class', header: 'Class', cell: (enquiry) => enquiry.grade || '—' },
  { key: 'source', header: 'Source', cell: (enquiry) => enquiry.source_label },
  { key: 'status', header: 'Status', cell: (enquiry) => <EnquiryStatusBadge enquiry={enquiry} /> },
  { key: 'next', header: 'Next booking', className: 'text-muted-foreground', cell: nextBooking },
  {
    key: 'open',
    header: { srOnly: 'Open' },
    headerClassName: 'w-10',
    cell: (enquiry) => (
      <Button variant="ghost" size="icon" className="size-8" asChild>
        <Link to={enquiryPath(enquiry)} aria-label={`Open the enquiry for ${enquiry.student_name}`}>
          <ChevronRightIcon className="size-4" />
        </Link>
      </Button>
    ),
  },
];

// A tablet's table: the same seven facts, two to a column, so none is off the screen.
const TABLET_MIN_TABLE_WIDTH = 560;
const TABLET_COLUMNS = [
  {
    key: 'student',
    header: 'Student · Class',
    className: 'whitespace-normal',
    cell: (enquiry) => (
      <>
        <Link to={enquiryPath(enquiry)} className="font-medium hover:underline">
          {enquiry.student_name}
        </Link>
        <p className="text-muted-foreground text-xs">{[enquiry.grade, enquiry.source_label].filter(Boolean).join(' · ')}</p>
      </>
    ),
  },
  {
    key: 'parent',
    header: 'Parent · Phone',
    className: 'whitespace-normal',
    cell: (enquiry) => (
      <>
        <p>{enquiry.parent_name}</p>
        <p className="text-muted-foreground text-xs whitespace-nowrap tabular-nums">{enquiry.phone}</p>
      </>
    ),
  },
  {
    key: 'status',
    header: 'Status · Next booking',
    className: 'whitespace-normal',
    cell: (enquiry) => (
      <>
        <EnquiryStatusBadge enquiry={enquiry} />
        {enquiry.next_booking ? <p className="text-muted-foreground mt-1 text-xs">{nextBooking(enquiry)}</p> : null}
      </>
    ),
  },
  COLUMNS.at(-1),
];

/**
 * One enquiry as a card: the whole card opens it, through the student's name.
 * Below the desktop breakpoint its facts run closer together -- the phone and
 * source on one line, their labels read out only -- so more fit a screen.
 */
function EnquiryCard({ enquiry }) {
  return (
    <article className="bg-card hover:bg-muted/40 relative rounded-xl border p-4 transition-colors has-[a:focus-visible]:ring-[3px] has-[a:focus-visible]:ring-ring/50 max-lg:p-3">
      <div className="flex items-start justify-between gap-3 max-md:grid max-md:grid-cols-[minmax(0,1fr)_auto] max-md:gap-y-0 max-md:[&>*:last-child]:col-start-2 max-md:[&>*:last-child]:row-start-1">
        <div className="min-w-0 max-md:contents">
          <h2 className="truncate font-medium max-md:col-start-1 max-md:row-start-1 max-md:whitespace-normal">
            <Link to={enquiryPath(enquiry)} className="outline-none after:absolute after:inset-0 after:rounded-xl">
              {enquiry.student_name}
            </Link>
          </h2>
          <p className="text-muted-foreground truncate text-sm max-md:col-span-2 max-md:row-start-2 max-md:whitespace-normal">
            {[enquiry.grade, enquiry.parent_name].filter(Boolean).join(' · ')}
          </p>
        </div>
        <EnquiryStatusBadge enquiry={enquiry} />
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 text-sm max-lg:mt-1.5 max-lg:flex max-lg:flex-wrap max-lg:gap-x-2 max-lg:gap-y-0.5">
        <div className="min-w-0 max-lg:after:text-muted-foreground max-lg:after:ml-2 max-lg:after:content-['·']">
          <dt className="text-muted-foreground text-xs max-lg:sr-only">Phone</dt>
          <dd className="truncate tabular-nums max-lg:inline">{enquiry.phone}</dd>
        </div>
        <div className="min-w-0">
          <dt className="text-muted-foreground text-xs max-lg:sr-only">Source</dt>
          <dd className="max-lg:text-muted-foreground truncate max-lg:inline">{enquiry.source_label}</dd>
        </div>
        {/* With nothing booked the line is left out on a phone or tablet; it is still read out. */}
        <div className={cn('col-span-2 min-w-0 max-lg:basis-full max-lg:text-xs', !enquiry.next_booking && 'max-lg:sr-only')}>
          <dt className="text-muted-foreground text-xs max-lg:inline max-lg:after:mr-1 max-lg:after:content-[':']">Next booking</dt>
          <dd className="truncate max-lg:inline">{nextBooking(enquiry)}</dd>
        </div>
      </dl>
    </article>
  );
}

/**
 * A BDE's enquiries (My Enquiries): a table where it fits, cards on a phone,
 * a tablet or beside an open sidebar on a small laptop. Each opens the
 * enquiry's page. Search, filters and paging sit around it on the page, kept
 * in the URL.
 */
export function MyEnquiriesList({ rows, pending }) {
  const tablet = useIsTablet();
  return (
    <ResponsiveList
      label="Your enquiries"
      columns={tablet ? TABLET_COLUMNS : COLUMNS}
      rows={rows}
      pending={pending}
      minTableWidth={tablet ? TABLET_MIN_TABLE_WIDTH : MIN_TABLE_WIDTH}
      renderCard={(enquiry) => <EnquiryCard enquiry={enquiry} />}
    />
  );
}
