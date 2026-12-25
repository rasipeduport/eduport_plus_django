import { useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  ArrowLeftIcon,
  CalendarClockIcon,
  CalendarX2Icon,
  FileTextIcon,
  RotateCcwIcon,
  SearchXIcon,
  UserRoundCogIcon,
  UserRoundPlusIcon,
} from 'lucide-react';

import api from '@/lib/api';
import { PERMISSIONS, can } from '@/lib/access';
import {
  bookingDemoInviteUrl,
  bookingError,
  bookingPagePath,
  bookingRedemoUrl,
  bookingStudentHistoryUrl,
  bookingUrl,
  bookingsPagePath,
  cancelReasonLabel,
  conducted,
  redemoPagePath,
  tutorChangeable,
} from '@/lib/bookings';
import { bookingTypeLabel, enquiryError, slotLabel } from '@/lib/enquiries';
import { leadNotesUrl, leadUrl } from '@/lib/leads';
import { useHistory } from '@/hooks/use-history';
import { useBookingCommunication } from '@/hooks/use-booking-communication';
import { useLiveRefresh } from '@/hooks/use-live-refresh';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { AssignTutorDialog } from '@/components/bookings/assign-tutor-dialog';
import { CancelBookingDialog } from '@/components/bookings/cancel-booking-dialog';
import { DemoInviteButton } from '@/components/bookings/demo-invite-button';
import { RequestRedemoDialog } from '@/components/bookings/request-redemo-dialog';
import { RescheduleBookingDialog } from '@/components/bookings/reschedule-booking-dialog';
import { BookingHeader } from '@/components/bookings/workspace/booking-header';
import { BookingOverview } from '@/components/bookings/workspace/booking-overview';
import { BookingsTab } from '@/components/bookings/workspace/bookings-tab';
import { CommunicationSection } from '@/components/communications/communication-section';
import { HistoryTimeline } from '@/components/history/history-timeline';
import { LeadNotes } from '@/components/notes/lead-notes';
import { EmptyState, Page } from '@/components/page/page';
import { AccessDeniedState, ErrorState, Notice } from '@/components/page/states';
import { AdminReportSection } from '@/components/reports/admin-report-section';
import { EnquiryPlanChoosing } from '@/components/enquiries/workspace/enquiry-plan-choosing';
import { EnquirySalesPayment } from '@/components/enquiries/workspace/enquiry-sales-payment';

const LISTS = { DEMO: 'Demo Bookings', DIAGNOSTIC: 'Diagnostic Bookings' };

function WorkspaceSkeleton() {
  return (
    <div className="flex flex-col gap-5" aria-busy="true">
      <Skeleton className="h-14 w-96 max-w-full" />
      <Skeleton className="h-9 w-full max-w-2xl" />
      <div className="grid gap-4 lg:grid-cols-3">
        <Skeleton className="h-56 rounded-xl" />
        <Skeleton className="h-56 rounded-xl" />
        <Skeleton className="h-56 rounded-xl" />
      </div>
    </div>
  );
}

/**
 * One Demo or Diagnostic booking (`type`) in full, for administrators -- a
 * page of its own, laid out as a BDE's enquiry workspace is, with everything
 * the booking's former side sheet held:
 *
 *   Overview        the parent, the student and the enquiry, then -- for
 *                   holders of accounts.view_all_leads -- the enquiry's
 *                   journey and every booking made for the child (the
 *                   booking's own facts -- its slot in IST, where it stands,
 *                   its start, seat, how it came in, any move, cancellation
 *                   or Re-Demo -- head the page, in BookingHeader)
 *   Bookings        every Demo and Diagnostic booking made for the child, as
 *                   a BDE's enquiry lists them -- when, type, status, the
 *                   parent's confirmation, the tutor and Meet link, when
 *                   booked -- this one highlighted (accounts.view_all_leads)
 *   Communication   the parent's confirmation, the communication workflow
 *                   and every message, call and task, as the BDE's
 *                   communication sheet lays them out, to read only
 *                   (accounts.view_all_communications)
 *   Tutor Feedback  its report, read-only, with its PDF and every version
 *   Notes           the enquiry's notes, shared with its BDE and its tutors
 *                   (bookings.LeadNote, accounts.view_all_leads)
 *   History         the student's whole history (backend bookings.timeline):
 *                   every change to their bookings, with who and why --
 *                   this booking and the ones it replaced first, every
 *                   booking a choice away (?tab=activity, its former name,
 *                   still opens it)
 *
 * The header messages the parent on WhatsApp and offers what the booking allows:
 * one tutor action -- Assign Tutor, or Change Tutor once it has one
 * (accounts.assign_booking_tutor, while the API says its tutor may change) --
 * Reschedule and Cancel booking (the API's actions), Request Re-Demo for a
 * completed Demo and Send Demo Invitation for a Diagnostic whose report is in.
 * Every rule is the API's (GET /api/bookings/<type>/<id>/ and the routes
 * under it); the tab is kept in the URL (?tab=), and the way back is the list
 * it was opened from (location.state.from), else its type's list.
 */
export default function BookingWorkspacePage({ user, type }) {
  const { bookingId } = useParams();
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const canAssign = can(user, PERMISSIONS.assignBookingTutor);
  const canViewCommunication = can(user, PERMISSIONS.viewAllCommunications);
  const canViewLead = can(user, PERMISSIONS.viewAllLeads);
  // The enquiry's Plan Choosing and Sales & Payment, as the BDE has them: the API gives an administrator every enquiry.
  const canChoosePlan = canViewLead && can(user, PERMISSIONS.viewSalesCatalogue) && can(user, PERMISSIONS.createSalesQuotes);
  const canManageSales = canViewLead && can(user, PERMISSIONS.manageInitialSales);
  const back = location.state?.from ?? { to: bookingsPagePath(type), label: LISTS[type] };

  const [booking, setBooking] = useState(null);
  const [failure, setFailure] = useState(null);
  const [lead, setLead] = useState(null);
  const [leadFailure, setLeadFailure] = useState(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [notice, setNotice] = useState(null);
  const [assigning, setAssigning] = useState(null);
  const [cancelling, setCancelling] = useState(null);
  const [rescheduling, setRescheduling] = useState(null);
  const [requestingRedemo, setRequestingRedemo] = useState(null);

  // A notice belongs to its booking: another one opens without it, but the
  // replacement a move opens shows the move's (handed over in `carried`).
  const carried = useRef(null);
  const [noticeFor, setNoticeFor] = useState(bookingId);
  if (noticeFor !== bookingId) {
    setNoticeFor(bookingId);
    setNotice(carried.current);
    carried.current = null;
  }

  const reload = () => setReloadKey((key) => key + 1);
  // After a change: say what happened, and read the booking and everything under it again --
  // its communication once more about 20 seconds on, once the backend's outbox has applied the change.
  const changed = (message) => {
    setNotice(message);
    reload();
    communication.refreshLater();
  };

  useEffect(() => {
    let active = true;
    setFailure(null);
    api
      .get(bookingUrl(type, bookingId))
      .then((response) => {
        if (active) setBooking(response.data);
      })
      .catch((err) => {
        if (active) setFailure(bookingError(err, 'Could not load this booking.'));
      });
    return () => {
      active = false;
    };
  }, [type, bookingId, reloadKey]);

  // Nothing of another booking shows while this one loads.
  const shown = booking && booking.id === bookingId && booking.booking_type === type ? booking : null;
  const leadId = shown?.lead?.id ?? null;

  // The enquiry the booking belongs to: its journey and its other bookings.
  useEffect(() => {
    if (!canViewLead || !leadId) return undefined;
    let active = true;
    setLeadFailure(null);
    api
      .get(leadUrl(leadId))
      .then((response) => {
        if (active) setLead(response.data);
      })
      .catch((err) => {
        if (active) setLeadFailure(enquiryError(err, "Could not load this booking's enquiry."));
      });
    return () => {
      active = false;
    };
  }, [canViewLead, leadId, reloadKey]);
  const shownLead = lead && lead.id === leadId ? lead : null;

  // Kept open while staff work elsewhere: read again on coming back to the tab, at most every 30 seconds.
  useLiveRefresh(reload, { minGapMs: 30_000, enabled: Boolean(shown) });
  // Its class ending changes what it offers (No-show, the report): read it again then.
  const endsAt = shown?.status === 'BOOKED' ? shown.slot?.ends_at : null;
  useEffect(() => {
    if (!endsAt) return undefined;
    const wait = new Date(endsAt).getTime() - Date.now() + 1000;
    if (!(wait > 0 && wait < 2 ** 31)) return undefined;
    const timer = setTimeout(() => setReloadKey((key) => key + 1), wait);
    return () => clearTimeout(timer);
  }, [endsAt]);

  // Cancel opens at once, then reads the booking as it now stands -- No-show turns on once its class has started.
  const openCancel = () => {
    const id = shown.id;
    setCancelling(shown);
    api
      .get(bookingUrl(type, id))
      .then((response) => {
        setBooking((current) => (current?.id === id ? response.data : current));
        setCancelling((current) => (current?.id === id ? response.data : current));
      })
      .catch(() => {});
  };

  const history = useHistory(shown ? bookingStudentHistoryUrl(type, shown.id) : null, reloadKey);
  const communication = useBookingCommunication(canViewCommunication && shown ? type : null, shown?.id, reloadKey);

  const tabs = [
    { key: 'overview', label: 'Overview' },
    { key: 'bookings', label: 'Bookings' },
    ...(canViewCommunication ? [{ key: 'communication', label: 'Communication' }] : []),
    { key: 'feedback', label: 'Tutor Feedback' },
    ...(canChoosePlan ? [{ key: 'plan-choosing', label: 'Plan Choosing' }] : []),
    ...(canManageSales ? [{ key: 'sales', label: 'Sales & Payment' }] : []),
    ...(canViewLead ? [{ key: 'notes', label: 'Notes' }] : []),
    { key: 'history', label: 'History' },
  ];
  // The History tab was the Activity tab: its links still open it.
  const requested = searchParams.get('tab') === 'activity' ? 'history' : searchParams.get('tab');
  const tab = tabs.some((entry) => entry.key === requested) ? requested : 'overview';
  const setTab = (next) => {
    const params = new URLSearchParams(searchParams);
    if (next === 'overview') params.delete('tab');
    else params.set('tab', next);
    setSearchParams(params, { replace: true, state: location.state });
  };

  // Another booking of the chain or the child's, in its own workspace, with the same way back.
  const openBooking = (id, bookingType = type) => navigate(bookingPagePath(bookingType, id), { state: location.state });
  // A Re-Demo request, in its own workspace, with the way back to this booking (`schedule`: on its Scheduling tab).
  const openRedemo = (id, { schedule = false } = {}) => {
    navigate(redemoPagePath(id, schedule ? 'scheduling' : ''), {
      state: { from: { to: `${location.pathname}${location.search}`, label: `${shown?.student_name ?? 'The'}'s booking` } },
    });
  };
  const typeOf = (entry) => bookingTypeLabel(entry.booking_type).toLowerCase();

  // A move answers the replacement booking, opened next (Q24: whether the tutor came too).
  const moved = ({ booking: replacement, tutor }) => {
    let tutorNote = '';
    if (tutor?.carried_over) tutorNote = ` ${tutor.tutor.full_name} still teaches it.`;
    else if (tutor?.tutor) tutorNote = ` ${tutor.tutor.full_name} isn't free then, so it needs a tutor.`;
    carried.current = `Moved ${replacement.student_name}'s ${typeOf(replacement)} to ${slotLabel(replacement.slot)}.${tutorNote}`;
    openBooking(replacement.id);
  };

  let content;
  if (failure && failure.status === 404) {
    content = (
      <EmptyState
        icon={SearchXIcon}
        title="Booking not found"
        description={`It may be a mistyped link, or a ${bookingTypeLabel(type).toLowerCase()} booking that does not exist.`}
        action={
          <Button variant="outline" asChild>
            <Link to={bookingsPagePath(type)}>Go to {LISTS[type]}</Link>
          </Button>
        }
      />
    );
  } else if (failure && failure.status === 403) {
    content = <AccessDeniedState title="You don't have access to bookings." message={failure.message} />;
  } else if (failure && !shown) {
    content = <ErrorState message={failure.message} onRetry={reload} />;
  } else if (!shown) {
    content = <WorkspaceSkeleton />;
  } else {
    const leadBrief = shown.lead ?? {};
    const actions = shown.actions ?? {};
    const tutorChange = canAssign && tutorChangeable(shown);
    const headerActions = [
      tutorChange ? (
        <Button key="tutor" size="sm" onClick={() => setAssigning(shown)}>
          {shown.tutor ? <UserRoundCogIcon /> : <UserRoundPlusIcon />}
          {shown.tutor ? 'Change Tutor' : 'Assign Tutor'}
        </Button>
      ) : null,
      actions.reschedule ? (
        <Button key="reschedule" variant="outline" size="sm" onClick={() => setRescheduling(shown)}>
          <CalendarClockIcon />
          Reschedule
        </Button>
      ) : null,
      // A completed Demo, to be taught again: a reason, shown back, then the request.
      actions.request_redemo ? (
        <Button key="redemo" variant="outline" size="sm" onClick={() => setRequestingRedemo(shown)}>
          <RotateCcwIcon />
          Request Re-Demo
        </Button>
      ) : null,
      // The parent's invitation to book a Demo, from a Diagnostic whose report is in.
      actions.demo_invite ? (
        <DemoInviteButton
          key="invite"
          inviteUrl={bookingDemoInviteUrl(type, shown.id)}
          recipient={{ dialCode: leadBrief.phone_dial_code, number: leadBrief.phone_number }}
          onRefused={reload}
        />
      ) : null,
      actions.cancel ? (
        <Button key="cancel" variant="destructive" size="sm" onClick={openCancel}>
          <CalendarX2Icon />
          Cancel booking
        </Button>
      ) : null,
    ].filter(Boolean);

    content = (
      <>
        <BookingHeader
          booking={shown}
          actions={headerActions.length ? headerActions : null}
          onOpenBooking={openBooking}
          onOpenRedemo={openRedemo}
        />
        <Tabs value={tab} onValueChange={setTab}>
          <TabsList>
            {tabs.map((entry) => (
              <TabsTrigger key={entry.key} value={entry.key}>
                {entry.label}
              </TabsTrigger>
            ))}
          </TabsList>

          <TabsContent value="overview">
            <BookingOverview
              booking={shown}
              lead={shownLead}
              leadFailure={leadFailure}
              onRetryLead={reload}
              showLead={canViewLead}
              onOpenBooking={openBooking}
              user={user}
              onDetailsSaved={(updated, message) => {
                setLead(updated);
                changed(message);
              }}
            />
          </TabsContent>

          <TabsContent value="bookings">
            {/* To read only: the booking's tutor is given or changed from the header. */}
            <BookingsTab
              booking={shown}
              lead={shownLead}
              leadFailure={leadFailure}
              onRetryLead={reload}
              showLead={canViewLead}
              showConfirmation={canViewCommunication}
            />
          </TabsContent>

          {canViewCommunication ? (
            <TabsContent value="communication">
              <CommunicationSection state={communication} />
            </TabsContent>
          ) : null}

          <TabsContent value="feedback">
            {/* Only a booked or completed booking has a report to write or read. */}
            {shown.status === 'BOOKED' || conducted(shown) ? (
              <AdminReportSection booking={shown} reloadKey={reloadKey} />
            ) : (
              <EmptyState
                icon={FileTextIcon}
                title="No report for this booking"
                description={
                  shown.status === 'RESCHEDULED'
                    ? 'It was moved to another slot: the report belongs to the booking that replaced it.'
                    : 'It was cancelled, so no class was taught and no report is written.'
                }
              />
            )}
          </TabsContent>

          {canChoosePlan ? (
            <TabsContent value="plan-choosing">
              {shownLead ? (
                <EnquiryPlanChoosing key={shownLead.id} enquiry={shownLead} user={user} />
              ) : leadFailure ? (
                <ErrorState message={leadFailure.message} onRetry={reload} />
              ) : (
                <Skeleton className="h-56 rounded-xl" />
              )}
            </TabsContent>
          ) : null}

          {canManageSales ? (
            <TabsContent value="sales">
              {shownLead ? (
                <EnquirySalesPayment key={shownLead.id} enquiryId={shownLead.id} enquiry={shownLead} user={user} onChanged={reload} />
              ) : leadFailure ? (
                <ErrorState message={leadFailure.message} onRetry={reload} />
              ) : (
                <Skeleton className="h-56 rounded-xl" />
              )}
            </TabsContent>
          ) : null}

          {canViewLead ? (
            <TabsContent value="notes">
              <LeadNotes
                url={leadNotesUrl(leadBrief.id)}
                emptyDescription="Notes the BDE, the tutors and the administrators add to this enquiry appear here, oldest first. Its Demo and Diagnostic bookings share them."
                placeholder="Write a note for the BDE and the tutors…"
                loadError="Could not load this enquiry's notes."
              />
            </TabsContent>
          ) : null}

          <TabsContent value="history">
            <HistoryTimeline state={history} />
          </TabsContent>
        </Tabs>
      </>
    );
  }

  return (
    <Page>
      <Button variant="ghost" size="sm" className="text-muted-foreground -ml-2 self-start" asChild>
        <Link to={back.to}>
          <ArrowLeftIcon className="size-4" />
          {back.label}
        </Link>
      </Button>
      {notice ? <Notice onDismiss={() => setNotice(null)}>{notice}</Notice> : null}
      {content}

      {canAssign ? (
        <AssignTutorDialog
          booking={assigning}
          open={Boolean(assigning)}
          onOpenChange={(open) => {
            if (!open) setAssigning(null);
          }}
          onAssigned={(updated) => changed(`${updated.tutor?.full_name} now teaches ${updated.student_name}'s ${typeOf(updated)}.`)}
          onRefused={reload}
        />
      ) : null}

      <RescheduleBookingDialog
        booking={rescheduling}
        open={Boolean(rescheduling)}
        onOpenChange={(open) => {
          if (!open) setRescheduling(null);
        }}
        onRescheduled={moved}
        onRefused={reload}
      />

      <CancelBookingDialog
        booking={cancelling}
        open={Boolean(cancelling)}
        onOpenChange={(open) => {
          if (!open) setCancelling(null);
        }}
        onCancelled={(updated) =>
          changed(`Cancelled ${updated.student_name}'s ${typeOf(updated)} (${cancelReasonLabel(updated.cancel_reason_code)}).`)
        }
        onRefused={reload}
      />

      <RequestRedemoDialog
        booking={requestingRedemo}
        open={Boolean(requestingRedemo)}
        onOpenChange={(open) => {
          if (!open) setRequestingRedemo(null);
        }}
        requestUrl={requestingRedemo ? bookingRedemoUrl(requestingRedemo.booking_type, requestingRedemo.id) : ''}
        onRefused={reload}
        onRequested={(redemo) =>
          changed(
            <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
              Asked for a Re-Demo of {requestingRedemo.student_name}&apos;s demo. It is now Re-Demo required.
              {redemo?.actions?.schedule ? (
                <Button variant="link" size="sm" className="text-success h-auto p-0 underline" onClick={() => openRedemo(redemo.id, { schedule: true })}>
                  Schedule it now
                </Button>
              ) : null}
            </span>
          )
        }
      />
    </Page>
  );
}
