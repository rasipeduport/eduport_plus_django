import { ArrowRight, CalendarCheck, ExternalLink, Play, Star } from 'lucide-react';
import { Link } from 'react-router-dom';
import { MENTOR_TIMEZONE, formatShortDateInZone, formatTimeInZone } from '@/lib/timezone';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { JoinMeetButton } from '@/components/bookings/meet-link';
import { useClockTick } from '@/hooks/use-clock-tick';
import { HOMEWORK_STATUS_VARIANT, homeworkBadgeLabel } from '@/lib/homework-status';
import { classMeetLink, classMeetMissing } from '@/lib/meet-rooms';
import { classState, notesPending, outcomeReasonLabel, profileSessionAction, startsInLabel } from '@/lib/session-lifecycle';
import {
  SESSION_CONTENT_LABEL,
  classStateLabel,
  classStateNote,
  classStateVariant,
  sessionHours,
  sessionStatusKey,
} from '@/lib/session-status';
import { EMPTY, EmptyState, ProfileTable, SectionHeading, Td } from './profile-primitives';

const COLUMNS = [
  { key: 'when', label: 'When' },
  { key: 'title', label: 'Class' },
  { key: 'status', label: 'Status' },
  { key: 'tutor', label: 'Tutor' },
  { key: 'content', label: 'Content' },
  { key: 'homework', label: 'Homework' },
  { key: 'rating', label: 'Rating' },
  // Below lg the table scrolls sideways, so this column stays pinned at its right edge (as on the Sessions page):
  // the arrow is always in view. Its header matches the header row's tint (bg-muted/50 over the page).
  {
    key: 'actions',
    label: <span className="sr-only">Actions</span>,
    className:
      'w-px max-lg:sticky max-lg:right-0 max-lg:border-l max-lg:bg-[color-mix(in_oklab,var(--color-muted)_50%,var(--color-background))]',
  },
];

/**
 * The row's last cell: what the class offers right now (lib/session-lifecycle profileSessionAction -- never Start
 * Session itself, which stays on the Sessions page), then the arrow to its own row on the Sessions page, which every
 * row has whatever state it is in. Start in Sessions and Continue Session lead to that same row, where Start, Join
 * Meet and Complete Session already are.
 */
function ActionsCell({ session, studentId, user, now }) {
  const to = `/sessions?student_id=${studentId}&session=${session.id}`;
  const action = profileSessionAction(session, user, now);
  let offer = null;
  if (action?.kind === 'starts_in') {
    offer = <span className="text-muted-foreground text-xs whitespace-nowrap">{startsInLabel(action.at, now)}</span>;
  } else if (action?.kind === 'join') {
    offer = (
      <JoinMeetButton
        link={classMeetLink(session)}
        missingLabel={classMeetMissing(session)}
        label={`Join Meet: ${session.title}`}
        className="text-xs"
      />
    );
  } else if (action?.kind === 'start_in_sessions') {
    offer = (
      <Button variant="outline" size="sm" asChild>
        <Link to={to} aria-label={`Start in Sessions: ${session.title}`}>
          Start in Sessions
        </Link>
      </Button>
    );
  } else if (action?.kind === 'continue') {
    offer = (
      <Button size="sm" asChild>
        <Link to={to} aria-label={`Continue Session: ${session.title}`}>
          <Play />
          Continue Session
        </Link>
      </Button>
    );
  }
  return (
    <div className="flex items-center justify-end gap-2">
      {offer}
      <Button variant="ghost" size="icon-sm" asChild>
        <Link to={to} aria-label={`Open ${session.title} in Sessions`} title="Open in Sessions">
          <ArrowRight />
        </Link>
      </Button>
    </div>
  );
}

// Where the class stands (lib/session-lifecycle classState), with why it was
// cancelled or not conducted, or what an attended class's material still
// lacks on hover; a Notes Pending chip while its tutor's notes are missing;
// and, under a completed class still to be attended, "Tutor completed ·
// Awaiting mentor attendance".
function StatusCell({ session }) {
  const cell = <StatusBadgeCell session={session} />;
  const badges = notesPending(session) ? (
    <span className="flex flex-wrap items-center gap-1">
      {cell}
      <Badge variant="warning">Notes Pending</Badge>
    </span>
  ) : (
    cell
  );
  const note = classStateNote(classState(session, new Date()), session);
  if (!note) return badges;
  return (
    <div className="flex flex-col items-start gap-1">
      {badges}
      <span className="text-muted-foreground text-xs">{note}</span>
    </div>
  );
}

function StatusBadgeCell({ session }) {
  const state = classState(session, new Date());
  const badge = <Badge variant={classStateVariant(state, session)}>{classStateLabel(state, session)}</Badge>;
  let hint = null;
  if (state === 'cancelled' && session.cancellation_reason) {
    hint = session.cancellation_reason;
  } else if (state === 'not_conducted' && session.outcome_reason) {
    hint = [outcomeReasonLabel(session.outcome_reason), session.outcome_note].filter(Boolean).join(': ');
  } else if (sessionStatusKey(session) === 'pending' && session.missing_content?.length) {
    hint = `Still missing: ${session.missing_content.map((item) => SESSION_CONTENT_LABEL[item] || item).join(', ')}`;
  }
  if (!hint) return badge;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="cursor-help">{badge}</span>
      </TooltipTrigger>
      <TooltipContent>
        <p className="max-w-xs">{hint}</p>
      </TooltipContent>
    </Tooltip>
  );
}

/** The three post-session links as small chips; absent ones are muted. */
function ContentCell({ session }) {
  const attended = (session.status || '').toLowerCase() === 'attended';
  const items = Object.entries(SESSION_CONTENT_LABEL).map(([field, label]) => {
    const url = (session[`${field}_link`] || '').trim();
    return { field, label, url };
  });
  if (!attended && !items.some((item) => item.url)) {
    return <span className="text-muted-foreground">{EMPTY}</span>;
  }
  return (
    <div className="flex flex-wrap gap-1">
      {items.map((item) =>
        item.url ? (
          <a
            key={item.field}
            href={item.url}
            target="_blank"
            rel="noopener noreferrer"
            className="hover:bg-accent inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 text-xs transition-colors"
          >
            {item.label}
            <ExternalLink className="size-3 opacity-60" />
          </a>
        ) : (
          <span
            key={item.field}
            className="text-muted-foreground/60 inline-flex items-center rounded-md border border-dashed px-1.5 py-0.5 text-xs"
          >
            {item.label}
          </span>
        )
      )}
    </div>
  );
}

/**
 * Sessions tab: this student's classes, read-only. Booking, rescheduling and
 * marking attended stay on /sessions — the one place those flows live — so
 * this panel reports rather than duplicating them.
 */
export function SessionsTab({ sessions, studentId, user, onOpenHomework }) {
  // The countdown and the 5-minute window move with the clock while the tab stays open (it reads nothing).
  const now = useClockTick(15_000);
  const attendedHours = sessions
    .filter((session) => (session.status || '').toLowerCase() !== 'cancelled')
    .reduce((total, session) => total + sessionHours(session), 0);

  return (
    <div className="flex flex-col gap-4">
      <SectionHeading
        title={`${sessions.length} ${sessions.length === 1 ? 'class' : 'classes'}`}
        description={`${Math.round(attendedHours * 10) / 10} hrs booked against the quota. Cancelled classes are not counted.`}
        action={
          <Button variant="outline" size="sm" asChild>
            <Link to={`/sessions?student_id=${studentId}`}>Manage in Sessions</Link>
          </Button>
        }
      />
      {sessions.length === 0 ? (
        <EmptyState
          icon={CalendarCheck}
          message="No classes booked yet."
          hint="Book the first one from the Sessions page."
        />
      ) : (
        <ProfileTable
          columns={COLUMNS}
          rows={sessions}
          keyOf={(session) => session.id}
          emptyMessage="No classes booked yet."
          renderRow={(session) => (
            <>
              <Td className="whitespace-nowrap">
                <span className="block text-sm">{formatShortDateInZone(session.start_time, MENTOR_TIMEZONE)}</span>
                <span className="text-muted-foreground text-xs">
                  {formatTimeInZone(session.start_time, MENTOR_TIMEZONE)} – {formatTimeInZone(session.end_time, MENTOR_TIMEZONE)}
                </span>
              </Td>
              <Td>
                <span className="block max-w-56 truncate font-medium" title={session.title}>
                  {session.title}
                </span>
                {session.class_number ? (
                  <span className="text-muted-foreground text-xs">Class {session.class_number} of a series</span>
                ) : null}
              </Td>
              <Td>
                <StatusCell session={session} />
              </Td>
              <Td className="text-muted-foreground max-w-40 truncate text-sm">
                {session.tutor_profile?.full_name || session.tutor_profile?.email || EMPTY}
              </Td>
              <Td>
                <ContentCell session={session} />
              </Td>
              <Td>
                {session.homework ? (
                  <button
                    type="button"
                    onClick={() => onOpenHomework(session.homework.id)}
                    className="cursor-pointer"
                  >
                    <Badge variant={HOMEWORK_STATUS_VARIANT[session.homework.status] || 'secondary'}>
                      {homeworkBadgeLabel(session.homework)}
                    </Badge>
                  </button>
                ) : (
                  <span className="text-muted-foreground">{EMPTY}</span>
                )}
              </Td>
              <Td className="whitespace-nowrap">
                {session.rating ? (
                  <span className="inline-flex items-center gap-1 text-sm tabular-nums">
                    <Star className="size-3.5 fill-current opacity-70" />
                    {session.rating}
                  </span>
                ) : (
                  <span className="text-muted-foreground">{EMPTY}</span>
                )}
              </Td>
              <Td className="bg-background py-2 whitespace-nowrap max-lg:sticky max-lg:right-0 max-lg:border-l lg:bg-transparent">
                <ActionsCell session={session} studentId={studentId} user={user} now={now} />
              </Td>
            </>
          )}
        />
      )}
    </div>
  );
}
