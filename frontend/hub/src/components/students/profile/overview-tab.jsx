import { useState } from 'react';
import { CalendarCheck, CalendarClock, ClipboardList, Loader2, Mail, Pencil, Phone, RefreshCw } from 'lucide-react';
import { format } from 'date-fns';

import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import api from '@/lib/api';
import { PERMISSIONS, can } from '@/lib/access';
import { cn } from '@/lib/utils';
import { DEFAULT_TIMEZONE } from '@/lib/timezone';
import { classMeetLink, classMeetMissing, examMeetLink, examMeetMissing } from '@/lib/meet-rooms';
import { BLOCKED_STATUSES } from '@/lib/student-status';
import { JoinMeetButton } from '@/components/bookings/meet-link';
import { EditStudentProfileDialog } from '../edit-student-profile-dialog';
import { ReassignStaffDialog } from '../reassign-staff-dialog';
import { EMPTY, FieldCard, StatTile } from './profile-primitives';

const DATE_TIME = "d MMM yyyy, h:mm a";

/** At most one decimal, and no trailing ".0" — how the quota is written. */
function formatNumber(value) {
  if (value == null) return EMPTY;
  const rounded = Math.round(value * 10) / 10;
  return Number.isInteger(rounded) ? String(rounded) : rounded.toFixed(1);
}

function plural(count, singular, pluralForm = `${singular}s`) {
  return `${count} ${count === 1 ? singular : pluralForm}`;
}

function formatDay(value) {
  if (!value) return EMPTY;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? EMPTY : format(date, 'd MMM yyyy');
}

function formatMoment(value) {
  if (!value) return EMPTY;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? EMPTY : format(date, DATE_TIME);
}

/**
 * Purchased comes from the enrolment sheet's "No of classes paid for" column
 * (synced hourly); used and remaining are hours of booked classes, exactly as
 * the scheduling sheet shows them. A prefilled student's hours attended before
 * Eduport Plus also count as used, and are shown apart from the booked ones.
 *
 * "Sync from sheet" asks the API to re-read the sheet for this student right
 * now, for when a payment has just been recorded and the hourly sync is too
 * slow to wait for. The API does the reading and the arithmetic; this only
 * reports what came back and asks the page to repaint.
 */
function QuotaBar({ quota, studentId, canSync, onSynced, paymentManaged = false, additional = null }) {
  const [syncing, setSyncing] = useState(false);
  // { tone: 'success' | 'warning' | 'destructive', text } or null. Inline
  // rather than a toast, matching how every dialog in the Hub reports.
  const [notice, setNotice] = useState(null);

  const purchased = quota.purchased || 0;
  const used = quota.used_hours || 0;
  // A prefilled student's hours attended before Eduport Plus count against the quota, but they were never
  // booked here: they are shown on their own, never as booked hours (backend students.StudentOpeningBalance).
  const historical = Number(quota.historical_attended_hours) || 0;
  const booked = Math.max(0, used - historical);
  const over = quota.remaining_hours < 0;
  const pct = purchased > 0 ? Math.min(100, (used / purchased) * 100) : 0;
  const historicalPct = purchased > 0 ? Math.min(100, (historical / purchased) * 100) : 0;
  const bookedPct = purchased > 0 ? Math.min(100 - historicalPct, (booked / purchased) * 100) : 0;

  const handleSync = async () => {
    setSyncing(true);
    setNotice(null);
    try {
      const res = await api.post(`/api/students/${studentId}/sync-quota/`);
      setNotice({
        tone: res.data.status === 'no_value' ? 'warning' : 'success',
        text: res.data.message,
      });
      // Refetch the profile so every quota-derived number (this card, the
      // headline tile) comes from the same response, not a local patch.
      onSynced?.();
    } catch (err) {
      setNotice({
        tone: 'destructive',
        text: err.response?.data?.message || 'Could not sync the quota from the enrolment sheet.',
      });
    } finally {
      setSyncing(false);
    }
  };

  return (
    <FieldCard
      title="Class quota"
      action={
        studentId && canSync ? (
          <Button variant="outline" size="sm" onClick={handleSync} disabled={syncing}>
            {syncing ? <Loader2 className="animate-spin" /> : <RefreshCw />}
            {syncing ? 'Syncing…' : 'Sync from sheet'}
          </Button>
        ) : null
      }
      fields={[
        // With additional hours (sales.additional_hours) part of the quota may still be owed for: no longer all "paid".
        { label: paymentManaged ? (additional ? 'Class quota' : 'Paid quota') : 'Purchased', value: `${formatNumber(purchased)} hrs` },
        ...(historical > 0
          ? [
              { label: 'Attended before Eduport Plus', value: `${formatNumber(historical)} hrs` },
              { label: 'Booked in Eduport Plus', value: `${formatNumber(booked)} hrs` },
            ]
          : [{ label: 'Used', value: `${formatNumber(used)} hrs` }]),
        {
          label: 'Remaining',
          value: (
            <span className={cn('font-medium', over ? 'text-destructive' : 'text-foreground')}>
              {formatNumber(quota.remaining_hours)} hrs
            </span>
          ),
        },
      ]}
    >
      <div className="mt-4">
        {historical > 0 && !over ? (
          <div className="bg-muted flex h-2 w-full overflow-hidden rounded-full">
            <div className="bg-muted-foreground/40 h-full" style={{ width: `${historicalPct}%` }} title="Attended before Eduport Plus" />
            <div className="bg-primary h-full transition-all" style={{ width: `${bookedPct}%` }} title="Booked in Eduport Plus" />
          </div>
        ) : (
          <div className="bg-muted h-2 w-full overflow-hidden rounded-full">
            <div
              className={cn('h-full rounded-full transition-all', over ? 'bg-destructive' : 'bg-primary')}
              style={{ width: `${over ? 100 : pct}%` }}
            />
          </div>
        )}
        <p className="text-muted-foreground mt-2 text-xs">
          {purchased === 0
            ? paymentManaged ? 'No paid class quota available.' : 'Nothing paid for yet — set "No of classes paid for" in the enrolment sheet before booking classes.'
            : over
              ? `Over the ${paymentManaged ? 'paid' : 'purchased'} quota by ${formatNumber(Math.abs(quota.remaining_hours))} hrs.`
              : historical > 0
                ? `${formatNumber(historical)} hrs attended before Eduport Plus · ${formatNumber(booked)} hrs booked in Eduport Plus. Cancelled classes are not counted.`
                : `${formatNumber(used)} of ${formatNumber(purchased)} hrs booked. Cancelled classes are not counted.`}
        </p>
        {additional ? (
          <p className="text-muted-foreground mt-1 text-xs">
            {`Includes ${formatNumber(additional.active_hours)} additional hrs`}
            {Number(additional.payment_pending_hours) > 0 ? `, ${formatNumber(additional.payment_pending_hours)} hrs with payment pending.` : ', paid for.'}
          </p>
        ) : null}
        {notice ? (
          <p
            role="status"
            className={cn(
              'mt-2 text-xs',
              notice.tone === 'destructive' && 'text-destructive',
              notice.tone === 'warning' && 'text-warning',
              notice.tone === 'success' && 'text-success'
            )}
          >
            {notice.text}
          </p>
        ) : null}
      </div>
    </FieldCard>
  );
}

/**
 * The next class, the last one held and the next exam, when there are any.
 * The next class joins its assigned tutor's Meet room, the next exam its
 * assigned mentor's; without one, the row says so.
 */
function NextUp({ highlights, onOpenTab }) {
  const rows = [
    highlights.next_session && {
      key: 'next_session',
      icon: CalendarClock,
      label: 'Next class',
      title: highlights.next_session.title,
      when: formatMoment(highlights.next_session.start_time),
      tab: 'sessions',
      join: {
        link: classMeetLink(highlights.next_session),
        missing: classMeetMissing(highlights.next_session),
        label: `Join the class ${highlights.next_session.title}`,
      },
    },
    highlights.last_session && {
      key: 'last_session',
      icon: CalendarCheck,
      label: 'Last class held',
      title: highlights.last_session.title,
      when: formatMoment(highlights.last_session.start_time),
      tab: 'sessions',
    },
    highlights.next_exam && {
      key: 'next_exam',
      icon: ClipboardList,
      label: 'Next exam',
      title: highlights.next_exam.chapter_name,
      when: formatMoment(highlights.next_exam.start_time),
      tab: 'exams',
      join: {
        link: examMeetLink(highlights.next_exam),
        missing: examMeetMissing(highlights.next_exam),
        label: `Join the exam ${highlights.next_exam.chapter_name}`,
      },
    },
  ].filter(Boolean);

  if (rows.length === 0) return null;

  // With nothing booked ahead, "Next up" would be a lie: the card then just
  // reports the last class that happened.
  const ahead = Boolean(highlights.next_session || highlights.next_exam);

  return (
    <FieldCard title={ahead ? 'Next up' : 'Most recent'} fields={[]} className="sm:col-span-2">
      <ul className="divide-y">
        {rows.map((row) => (
          <li key={row.key} className="flex items-center gap-3 py-2.5 first:pt-0 last:pb-0">
            <row.icon className="text-muted-foreground size-4 shrink-0" />
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{row.title}</p>
              <p className="text-muted-foreground text-xs">
                {row.label}
                <span className="sm:hidden"> · {row.when}</span>
              </p>
            </div>
            <span className="text-muted-foreground hidden shrink-0 text-xs whitespace-nowrap sm:inline">{row.when}</span>
            {row.join ? (
              <JoinMeetButton
                link={row.join.link}
                missingLabel={row.join.missing}
                label={row.join.label}
                className="shrink-0 text-xs"
              />
            ) : null}
            <Button variant="ghost" size="sm" className="shrink-0" onClick={() => onOpenTab(row.tab)}>
              Open
            </Button>
          </li>
        ))}
      </ul>
    </FieldCard>
  );
}

function StaffLine({ profile }) {
  if (!profile) return <span className="text-muted-foreground">Not assigned</span>;
  const name = profile.full_name || profile.email;
  return (
    <span className="block truncate" title={profile.email}>
      {name}
      {profile.full_name && profile.email ? (
        <span className="text-muted-foreground"> · {profile.email}</span>
      ) : null}
    </span>
  );
}

/** A card's pencil: opens that card's own edit dialog. */
function EditButton({ label, onClick }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="ghost" size="icon" className="size-7" onClick={onClick} aria-label={label}>
          <Pencil className="size-3.5" />
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/**
 * Overview tab: the whole student on one screen, without becoming a
 * dashboard. Four counters, then the enrolment facts as definition lists,
 * then quota and what happens next. Fields the caller is not served (a tutor
 * gets no contact details or quota) are dropped, not blanked.
 */
export function OverviewTab({ student, stats, highlights, user, onOpenTab, onSynced, onChanged }) {
  // Email and state are oversight columns on the students table (view all
  // students); the profile keeps them so.
  const isAdmin = can(user, PERMISSIONS.viewAllStudents);
  // Contact, Academic and Assigned staff each carry their own edit, behind the
  // permission the API checks for it (the header menu's Edit Profile and
  // Reassign Mentor / Tutor stay too). Both are administrators' only.
  const canEditDetails = can(user, PERMISSIONS.changeStudentDetails);
  const canReassign = can(user, PERMISSIONS.reassignStudentStaff);
  // Which card's editor is open: 'contact', 'academic' or 'staff'.
  const [editing, setEditing] = useState(null);
  const closeEditor = (open) => {
    if (!open) setEditing(null);
  };
  const has = (key) => key in student;
  const quota = stats.quota ?? null;
  const exams = stats.exams ?? null;
  const sessions = stats.sessions ?? {};
  const homework = stats.homework ?? {};

  const historicalHours = Number(quota?.historical_attended_hours) || 0;
  const toReview = homework.submitted ?? 0;
  const missingContent = sessions.pending ?? 0;
  // Ended classes still waiting: their tutor's completion, or (nobody started them) their outcome.
  const awaiting = (sessions.notes_due ?? 0) + (sessions.not_started ?? 0);

  // Four counters, each a different question. The quota tile is the headline
  // where there is a quota to report; a tutor, who is served none, leads with
  // the classes instead — never the same number twice.
  const tiles = [
    quota
      ? {
          label: 'Quota remaining',
          value: `${formatNumber(quota.remaining_hours)} hrs`,
          hint: student.additional_hours
            ? `of ${formatNumber(quota.purchased)} hrs, incl. ${formatNumber(student.additional_hours.active_hours)} additional`
            : `of ${formatNumber(quota.purchased)} hrs ${student.quota_source === 'PAYMENTS' ? 'paid' : 'purchased'}`,
          tone: quota.remaining_hours <= 0 ? 'destructive' : quota.remaining_hours <= 2 ? 'warning' : 'default',
        }
      : {
          label: 'Classes booked',
          value: sessions.total ?? 0,
          hint: `${sessions.cancelled ?? 0} cancelled · ${sessions.not_conducted ?? 0} not conducted`,
        },
    {
      // Classes attended in Eduport Plus (a count of sessions); a prefilled student's earlier hours are on their own line.
      label: historicalHours > 0 ? 'Classes attended in Eduport Plus' : 'Classes attended',
      value: sessions.attended ?? 0,
      hint: historicalHours > 0 ? (
        <>
          {`${sessions.upcoming ?? 0} upcoming`}
          <span className="block">{`${formatNumber(historicalHours)} hrs attended before Eduport Plus`}</span>
        </>
      ) : `${sessions.upcoming ?? 0} upcoming`,
    },
    exams
      ? {
          label: 'Exam average',
          value: exams.chapter.average_pct != null ? `${formatNumber(exams.chapter.average_pct)}%` : EMPTY,
          hint: `${exams.chapter.scored} of ${plural(exams.chapter.total, 'exam')} scored`,
        }
      : {
          label: 'Homework scored',
          value: homework.scored ?? 0,
          hint: `of ${plural(homework.total ?? 0, 'assignment')}`,
        },
    {
      label: 'Needs attention',
      value: toReview + missingContent + awaiting,
      hint: `${plural(toReview, 'homework', 'homework')} to review · ${plural(missingContent, 'class', 'classes')} missing content · ${plural(awaiting, 'class', 'classes')} awaiting completion or outcome`,
      tone: toReview + missingContent + awaiting > 0 ? 'warning' : 'default',
    },
  ];

  const contactFields = [
    {
      label: 'Email',
      value: student.profile?.email,
      // Email is an admin column on the students table; the profile keeps it so.
      hidden: !isAdmin || !student.profile,
      title: student.profile?.email,
    },
    { label: 'Mobile', value: student.mobile_number, hidden: !has('mobile_number') },
    { label: 'Country', value: student.country, hidden: !has('country') },
    // State is an admin column too.
    { label: 'State', value: student.state, hidden: !isAdmin || !has('state') },
  ];
  const showContact = contactFields.some((field) => !field.hidden);

  const academicFields = [
    { label: 'School', value: student.school_name, hidden: !has('school_name') },
    { label: 'Grade', value: student.grade },
    { label: 'Syllabus', value: student.syllabus },
    { label: 'Admission date', value: formatDay(student.admission_date), hidden: !has('admission_date') },
    { label: 'Joined', value: formatDay(student.created_at) },
    {
      label: 'Time zone',
      value: student.timezone || `${DEFAULT_TIMEZONE} (default)`,
    },
  ];

  const staffFields = [
    { label: 'Mentor', value: <StaffLine profile={student.mentor_profile} />, full: true },
    { label: 'Tutor', value: <StaffLine profile={student.tutor_profile} />, full: true },
  ];

  return (
    <div className="flex flex-col gap-6">
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {tiles.map((tile) => (
          <StatTile key={tile.label} {...tile} />
        ))}
      </div>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        {showContact ? (
          <FieldCard
            title="Contact"
            fields={contactFields}
            action={
              student.mobile_number || student.profile?.email || canEditDetails ? (
                <div className="text-muted-foreground flex gap-1">
                  {student.profile?.email && isAdmin ? (
                    <Button variant="ghost" size="icon" className="size-7" asChild>
                      <a href={`mailto:${student.profile.email}`} aria-label="Email student">
                        <Mail className="size-3.5" />
                      </a>
                    </Button>
                  ) : null}
                  {student.mobile_number ? (
                    <Button variant="ghost" size="icon" className="size-7" asChild>
                      <a href={`tel:${student.mobile_number}`} aria-label="Call student">
                        <Phone className="size-3.5" />
                      </a>
                    </Button>
                  ) : null}
                  {canEditDetails ? <EditButton label="Edit contact" onClick={() => setEditing('contact')} /> : null}
                </div>
              ) : null
            }
          />
        ) : null}
        <FieldCard
          title="Academic"
          fields={academicFields}
          action={
            canEditDetails ? (
              <div className="text-muted-foreground flex gap-1">
                <EditButton label="Edit academic details" onClick={() => setEditing('academic')} />
              </div>
            ) : null
          }
        />
        <FieldCard
          title="Assigned staff"
          fields={staffFields}
          action={
            canReassign ? (
              <div className="text-muted-foreground flex gap-1">
                <EditButton label="Reassign mentor / tutor" onClick={() => setEditing('staff')} />
              </div>
            ) : null
          }
        />
        {quota ? (
          <QuotaBar
            paymentManaged={student.quota_source === 'PAYMENTS'}
            additional={student.additional_hours ?? null}
            quota={quota}
            studentId={student.id}
            canSync={student.quota_source !== 'PAYMENTS' && can(user, PERMISSIONS.syncStudentQuota)}
            onSynced={onSynced}
          />
        ) : null}
        <NextUp highlights={highlights} onOpenTab={onOpenTab} />
        {has('remarks_for_mentor') && student.remarks_for_mentor ? (
          <FieldCard title="Remarks for mentor" fields={[]} className="sm:col-span-2">
            <p className="text-sm leading-relaxed whitespace-pre-wrap">{student.remarks_for_mentor}</p>
          </FieldCard>
        ) : null}
        {BLOCKED_STATUSES.has(student.status) && student.status_note ? (
          <FieldCard
            title={`Why this student is ${student.status}`}
            fields={[]}
            className="sm:col-span-2"
          >
            <p className="text-sm leading-relaxed whitespace-pre-wrap">{student.status_note}</p>
          </FieldCard>
        ) : null}
      </div>

      {canEditDetails ? (
        <>
          <EditStudentProfileDialog
            student={student}
            section="contact"
            open={editing === 'contact'}
            onOpenChange={closeEditor}
            onSaved={onChanged}
          />
          <EditStudentProfileDialog
            student={student}
            section="academic"
            open={editing === 'academic'}
            onOpenChange={closeEditor}
            onSaved={onChanged}
          />
        </>
      ) : null}
      {canReassign ? (
        <ReassignStaffDialog student={student} open={editing === 'staff'} onOpenChange={closeEditor} onSaved={onChanged} />
      ) : null}
    </div>
  );
}
