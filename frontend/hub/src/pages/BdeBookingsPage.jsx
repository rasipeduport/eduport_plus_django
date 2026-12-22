import { useEffect, useState } from 'react';
import { Link, useLocation } from 'react-router-dom';
import { CalendarCheck, ChevronRightIcon, ClipboardCheck, SearchXIcon } from 'lucide-react';

import api from '@/lib/api';
import { PERMISSIONS, can } from '@/lib/access';
import { bdeBookingParams, readBdeBookingFilters } from '@/lib/bde-booking-filters';
import { BOOKING_STATUSES, DEFAULT_WHEN, DEMO_ONLY_STATUSES, bdeBookingsUrl } from '@/lib/bookings';
import { enquiryBookingPath, enquiryError, slotLabel, slotParts } from '@/lib/enquiries';
import { showsStudentTime } from '@/lib/timezone';
import { useListParams } from '@/hooks/use-list-params';
import { useIsTablet } from '@/hooks/use-mobile';
import { useLiveRefresh } from '@/hooks/use-live-refresh';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { TableSkeleton } from '@/components/table-skeleton';
import { BdeBookingFilters } from '@/components/bookings/bde-booking-filters';
import { BookingStateBadge } from '@/components/bookings/booking-badges';
import { StudentTimeCell } from '@/components/bookings/student-time';
import { ParentConfirmationBadge } from '@/components/communications/communication-badges';
import { EmptyState, Page, PageHeader } from '@/components/page/page';
import { Pagination } from '@/components/page/pagination';
import { ResponsiveList } from '@/components/page/responsive-list';
import { AccessDeniedState, ErrorState } from '@/components/page/states';

const TYPES = {
  DEMO: {
    icon: CalendarCheck,
    title: 'Demo Bookings',
    description: 'Every demo class booked for your enquiries, in Indian time (IST). Open one to act on it in its enquiry.',
    noun: 'demo classes',
  },
  DIAGNOSTIC: {
    icon: ClipboardCheck,
    title: 'Diagnostic Bookings',
    description: 'Every diagnostic test booked for your enquiries, in Indian time (IST). Open one to act on it in its enquiry.',
    noun: 'diagnostic tests',
  },
};
const PAGE_SIZE = 25;
// A Re-Demo is only ever a Demo's.
const STATUSES = {
  DEMO: BOOKING_STATUSES,
  DIAGNOSTIC: BOOKING_STATUSES.filter((option) => !DEMO_ONLY_STATUSES.has(option.value)),
};

function Tutor({ booking }) {
  if (booking.tutor) return <span className="font-medium">{booking.tutor.full_name}</span>;
  return <span className="text-muted-foreground">{booking.status === 'BOOKED' ? 'Not assigned yet' : '—'}</span>;
}

function State({ booking }) {
  return (
    <span className="flex flex-wrap gap-1">
      <BookingStateBadge booking={booking} />
      {booking.redemo ? <Badge variant="outline">Re-Demo</Badge> : null}
    </span>
  );
}

/**
 * A BDE's Demo or Diagnostic bookings (`type`): every booking of that type
 * made for their own enquiries, as GET /api/bde/bookings/<type>/ lists them --
 * filtered by class date (Today, This Week, This Month, All Time or Custom, in
 * Indian dates), searched, and filtered by booking status and schedule, all
 * kept in the URL (dates, from, to, q, status, when, page) and read by
 * lib/bde-booking-filters. Each opens its enquiry's workspace on the Bookings
 * tab with that booking highlighted, where the BDE acts on it; the workspace's
 * way back returns to this list as it was.
 */
export default function BdeBookingsPage({ user, type }) {
  const { icon, title, description, noun } = TYPES[type];
  const statuses = STATUSES[type];
  const location = useLocation();
  const canSeeConfirmation = can(user, PERMISSIONS.viewOwnLeadCommunications);
  const tablet = useIsTablet();
  const { searchParams, update, clear } = useListParams();
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);
  const [pending, setPending] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);

  const filters = readBdeBookingFilters(searchParams, statuses);
  const { page, q, status, when, from, to, filtered } = filters;
  // The student's own time beside the slot's Indian time, where a booking shown reads differently (lib/timezone).
  const showStudentTime = showsStudentTime(data?.results, (booking) => booking.starts_at, (booking) => booking.student_timezone);

  useEffect(() => {
    let active = true;
    setPending(true);

    const params = bdeBookingParams({ page, q, status, when, from, to }, PAGE_SIZE);
    api
      .get(bdeBookingsUrl(type), { params })
      .then((response) => {
        if (!active) return;
        setData(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(enquiryError(err, `Could not load your ${noun}.`));
      })
      .finally(() => {
        if (active) setPending(false);
      });

    return () => {
      active = false;
    };
  }, [type, noun, page, q, status, when, from, to, reloadKey]);

  // Kept open while staff work elsewhere: read again on coming back to the tab, at most every 30 seconds.
  useLiveRefresh(() => setReloadKey((key) => key + 1), { minGapMs: 30_000, enabled: failure?.status !== 403 });

  // Each booking opens in its enquiry's workspace; its way back is this list, filters and page included.
  const opening = (booking) => ({
    to: enquiryBookingPath(booking.enquiry.id, booking.id),
    state: { from: { to: `${location.pathname}${location.search}`, label: title } },
  });

  const columns = [
    {
      key: 'when',
      header: 'Date & Time',
      className: 'whitespace-nowrap',
      cell: (booking) => {
        const at = slotParts(booking.date, booking.time);
        return (
          <>
            <p className="font-medium">{at.day}</p>
            <p className="text-muted-foreground text-xs">{at.time} IST</p>
          </>
        );
      },
    },
    ...(showStudentTime
      ? [
          {
            key: 'student_time',
            header: 'Student Time',
            className: 'whitespace-nowrap',
            cell: (booking) => <StudentTimeCell startsAt={booking.starts_at} timezone={booking.student_timezone} />,
          },
        ]
      : []),
    {
      key: 'student',
      header: 'Student',
      cell: (booking) => (
        <>
          <p className="font-medium">{booking.enquiry.student_name}</p>
          {booking.enquiry.grade ? <p className="text-muted-foreground text-xs">{booking.enquiry.grade}</p> : null}
        </>
      ),
    },
    { key: 'parent', header: 'Parent', cell: (booking) => booking.enquiry.parent_name },
    { key: 'tutor', header: 'Tutor', cell: (booking) => <Tutor booking={booking} /> },
    { key: 'status', header: 'Status', cell: (booking) => <State booking={booking} /> },
    ...(canSeeConfirmation
      ? [
          {
            key: 'confirmation',
            header: 'Confirmation',
            cell: (booking) => <ParentConfirmationBadge status={booking.parent_confirmation} booked={booking.status === 'BOOKED'} />,
          },
        ]
      : []),
    {
      key: 'open',
      header: { srOnly: 'Open' },
      headerClassName: 'w-px',
      cell: (booking) => (
        <Button variant="outline" size="sm" asChild>
          <Link {...opening(booking)} aria-label={`View ${booking.enquiry.student_name}'s booking on ${slotLabel(booking)}`}>
            View
            <ChevronRightIcon />
          </Link>
        </Button>
      ),
    },
  ];

  // A tablet's table: the same facts, two to a column, so none is off the screen.
  const tabletColumns = [
    {
      key: 'when',
      header: 'When',
      className: 'whitespace-normal',
      cell: (booking) => {
        const at = slotParts(booking.date, booking.time);
        return (
          <>
            <p className="font-medium">{at.day}</p>
            <p className="text-muted-foreground text-xs">{at.time} IST</p>
            {showStudentTime ? (
              <p className="text-muted-foreground text-xs">
                Student: <StudentTimeCell startsAt={booking.starts_at} timezone={booking.student_timezone} />
              </p>
            ) : null}
          </>
        );
      },
    },
    {
      key: 'student',
      header: 'Student · Parent',
      className: 'whitespace-normal',
      cell: (booking) => (
        <>
          <p className="font-medium">{booking.enquiry.student_name}</p>
          <p className="text-muted-foreground text-xs">
            {[booking.enquiry.grade, booking.enquiry.parent_name].filter(Boolean).join(' · ')}
          </p>
        </>
      ),
    },
    { key: 'tutor', header: 'Tutor', className: 'whitespace-normal', cell: (booking) => <Tutor booking={booking} /> },
    {
      key: 'status',
      header: canSeeConfirmation ? 'Status · Confirmation' : 'Status',
      className: 'whitespace-normal',
      cell: (booking) => (
        <span className="flex flex-col items-start gap-1">
          <State booking={booking} />
          {canSeeConfirmation ? (
            <ParentConfirmationBadge status={booking.parent_confirmation} booked={booking.status === 'BOOKED'} />
          ) : null}
        </span>
      ),
    },
    columns.at(-1),
  ];

  // On a phone the date and time stand in a column of their own down the card's left; the rest reads beside it.
  const renderCard = (booking) => {
    const at = slotParts(booking.date, booking.time);
    return (
      <article className="bg-card hover:bg-muted/40 relative flex h-full flex-col gap-3 rounded-xl border p-4 transition-colors has-[a:focus-visible]:ring-[3px] has-[a:focus-visible]:ring-ring/50 max-md:grid max-md:grid-cols-[5.25rem_minmax(0,1fr)] max-md:content-start max-md:gap-x-3 max-md:gap-y-1 max-md:p-3">
        <div className="flex items-start justify-between gap-3 max-md:col-start-2 max-md:flex-wrap max-md:gap-x-2 max-md:gap-y-1">
          <div className="min-w-0">
            <h2 className="truncate font-medium">
              <Link {...opening(booking)} className="outline-none after:absolute after:inset-0 after:rounded-xl">
                {booking.enquiry.student_name}
              </Link>
            </h2>
            <p className="text-muted-foreground truncate text-sm">
              {[booking.enquiry.grade, booking.enquiry.parent_name].filter(Boolean).join(' · ')}
            </p>
          </div>
          <State booking={booking} />
        </div>
        <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm max-md:contents">
          <div className="col-span-2 min-w-0 max-md:col-span-1 max-md:col-start-1 max-md:row-span-4 max-md:row-start-1 max-md:border-r max-md:pr-2">
            <p className="text-muted-foreground text-xs max-md:sr-only">Date & Time</p>
            {/* Reads as one slot label; on a phone the day, time and zone stack. */}
            <p className="truncate max-md:overflow-visible max-md:whitespace-normal">
              <span className="max-md:text-muted-foreground max-md:block max-md:text-xs">{at.day}</span>
              <span className="max-md:sr-only"> · </span>
              <span className="max-md:block max-md:text-[15px] max-md:font-semibold">{at.time}</span>
              <span className="max-md:text-muted-foreground max-md:block max-md:text-xs"> IST</span>
            </p>
          </div>
          {showStudentTime ? (
            <div className="col-span-2 min-w-0 max-md:col-span-1 max-md:col-start-2 max-md:flex max-md:flex-wrap max-md:gap-x-1 max-md:text-sm">
              <p className="text-muted-foreground text-xs max-md:text-sm max-md:after:content-[':']">Student Time</p>
              <p className="truncate">
                <StudentTimeCell startsAt={booking.starts_at} timezone={booking.student_timezone} />
              </p>
            </div>
          ) : null}
          <div className="min-w-0 max-md:col-start-2 max-md:flex max-md:flex-wrap max-md:gap-x-1 max-md:text-sm">
            <p className="text-muted-foreground text-xs max-md:text-sm max-md:after:content-[':']">Tutor</p>
            <Tutor booking={booking} />
          </div>
          {canSeeConfirmation ? (
            <div className="min-w-0 max-md:col-start-2 max-md:mt-0.5">
              <p className="text-muted-foreground text-xs max-md:sr-only">Confirmation</p>
              <ParentConfirmationBadge status={booking.parent_confirmation} booked={booking.status === 'BOOKED'} />
            </div>
          ) : null}
        </div>
      </article>
    );
  };

  let content;
  if (failure?.status === 403) {
    content = (
      <AccessDeniedState
        title={failure.code === 'NOT_A_BDE' ? 'Bookings here belong to BDE accounts.' : `You don't have access to ${noun}.`}
        message={failure.message}
      />
    );
  } else {
    const rows = data?.results ?? [];
    const total = data?.count ?? 0;
    let list;
    if (!data && !failure) {
      list = <TableSkeleton columns={6} toolbar={false} />;
    } else if (!data) {
      list = <ErrorState message={failure.message} onRetry={() => setReloadKey((key) => key + 1)} pending={pending} />;
    } else {
      list = (
        <>
          {failure ? <ErrorState message={failure.message} onRetry={() => setReloadKey((key) => key + 1)} pending={pending} /> : null}
          {rows.length ? (
            <ResponsiveList
              label={title}
              columns={tablet ? tabletColumns : columns}
              rows={rows}
              pending={pending}
              minTableWidth={tablet ? 600 : 980}
              renderCard={renderCard}
            />
          ) : total > 0 ? (
            <EmptyState
              icon={SearchXIcon}
              title="Nothing on this page"
              description="This page is past the last one."
              action={
                <Button variant="outline" onClick={() => update({ page: null })}>
                  Go to the first page
                </Button>
              }
            />
          ) : filtered ? (
            <EmptyState
              icon={SearchXIcon}
              title={`No ${noun} match these filters`}
              description={
                from || to || when !== DEFAULT_WHEN
                  ? 'Try another search, status or dates, or clear the filters.'
                  : 'Try another search or status, or clear the filters.'
              }
              action={
                <Button variant="outline" onClick={clear}>
                  Clear all filters
                </Button>
              }
            />
          ) : (
            <EmptyState
              icon={icon}
              title={`No upcoming ${noun}`}
              description={`Upcoming ${noun} booked for your enquiries appear here. Earlier ones are under All Schedules.`}
              action={
                <Button variant="outline" onClick={() => update({ when: 'all' })}>
                  Show all schedules
                </Button>
              }
            />
          )}
          {total > 0 ? (
            <Pagination
              page={page}
              pageSize={PAGE_SIZE}
              total={total}
              pending={pending}
              onPageChange={(next) => update({ page: String(next) })}
            />
          ) : null}
        </>
      );
    }
    content = (
      <div className="flex flex-col gap-4">
        <BdeBookingFilters filters={filters} statuses={statuses} onChange={update} onClear={clear} />
        {list}
      </div>
    );
  }

  return (
    <Page>
      <PageHeader title={title} description={description} titleInAppBar />
      {content}
    </Page>
  );
}
