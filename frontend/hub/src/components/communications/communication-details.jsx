import { Fragment, useState } from 'react';

import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import {
  confirmationRequest,
  istMoment,
  joined,
  messageLine,
  messageMoments,
  messageStatus,
  sentByHandLine,
  stepLabel,
  stepLine,
  unplannedText,
} from '@/lib/communications';
import { MessageStateBadge, ParentConfirmationBadge, TaskStateBadge } from './communication-badges';
import { useClockTick } from '@/hooks/use-clock-tick';

function Detail({ label, children }) {
  return (
    <div className="grid grid-cols-[8rem_1fr] gap-3 py-2 text-sm">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="min-w-0 font-medium break-words">{children || <span className="text-muted-foreground">—</span>}</dd>
    </div>
  );
}

function Heading({ children }) {
  return <h4 className="pt-1 text-sm font-medium">{children}</h4>;
}

function MessageItem({ message }) {
  const [open, setOpen] = useState(false);
  const label = stepLabel(message);
  // Sent by hand: who said they sent it and when, never what WhatsApp did with it.
  const line = sentByHandLine(message) ?? messageLine(message);
  // Why it failed, or why it is being tried again -- inline, never elsewhere.
  const status = messageStatus(message);
  const review = status === 'NEEDS_REVIEW';
  const failure = status === 'FAILED' || review || message.next_attempt_at
    ? message.failure_reason || message.problem?.label : '';
  const moments = messageMoments(message);
  return (
    <li className="py-2 text-sm">
      <div className="flex items-start justify-between gap-2">
        <span className="font-medium">{label}</span>
        <MessageStateBadge message={message} />
      </div>
      {line ? <p className="text-muted-foreground mt-0.5 text-xs">{line}</p> : null}
      {failure ? (
        <p className={`mt-0.5 text-xs ${review ? 'text-warning' : 'text-destructive'}`}>
          {failure}
          {message.failure_code ? ` (${message.failure_code})` : ''}
        </p>
      ) : null}
      {message.text || moments.length ? (
        <Button
          variant="ghost"
          size="sm"
          className="mt-1 -ml-2 h-7"
          onClick={() => setOpen((shown) => !shown)}
          aria-expanded={open}
          aria-label={`${open ? 'Hide' : 'Show'} the details of the ${label.toLowerCase()}`}
        >
          {open ? 'Hide details' : 'Show details'}
        </Button>
      ) : null}
      {open ? (
        <div className="mt-1 flex flex-col gap-2 text-xs">
          {/* The text exactly as WhatsApp shows it, as the preview did. */}
          {message.text ? <p className="bg-muted rounded-md p-2 whitespace-pre-wrap">{message.text}</p> : null}
          <dl className="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-0.5">
            {moments.map(([name, value]) => (
              <Fragment key={name}>
                <dt className="text-muted-foreground">{name}</dt>
                <dd>{value}</dd>
              </Fragment>
            ))}
            {message.attempt_count ? (
              <>
                <dt className="text-muted-foreground">Attempts</dt>
                <dd>{message.attempt_count}</dd>
              </>
            ) : null}
            {message.created_by ? (
              <>
                <dt className="text-muted-foreground">Requested by</dt>
                <dd>{message.created_by.full_name}</dd>
              </>
            ) : null}
            {message.sent_by ? (
              <>
                <dt className="text-muted-foreground">Sent by</dt>
                <dd>{message.sent_by.full_name}</dd>
              </>
            ) : null}
          </dl>
        </div>
      ) : null}
    </li>
  );
}

/**
 * A booking's parent communication (backend communications.overview), in
 * three parts: the parent's confirmation -- the request sent from the
 * caller's own WhatsApp and marked as sent, and the answer recorded, here
 * when the API's `actions` allow it and the caller handles it
 * (`onOpenWhatsApp`, `onRecordAnswer`) -- the five steps of PRD 3.11,
 * each with its status and its moment, and the WhatsApp messages with their
 * status and, inline, why one failed. Every moment is in Indian time. Shared
 * by the administrators' booking sheet and the BDE's communication sheet;
 * nothing here changes anything itself.
 */
export function CommunicationDetails({ communication, onOpenWhatsApp, onRecordAnswer }) {
  // Its time labels move with the clock while the page stays open.
  useClockTick();
  const { booking, parent_confirmation: confirmation, tasks, messages, actions = {} } = communication;
  const canOpen = Boolean(actions.open_whatsapp && onOpenWhatsApp);
  const canRecord = Boolean(actions.record_confirmation && onRecordAnswer);
  const requestSent = sentByHandLine(confirmationRequest(communication));
  return (
    <div className="flex flex-col gap-3">
      <div>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Heading>Parent confirmation</Heading>
          {canOpen || canRecord ? (
            <div className="flex flex-wrap gap-2">
              {canOpen ? (
                <Button variant="outline" size="sm" onClick={onOpenWhatsApp}>
                  Open WhatsApp
                </Button>
              ) : null}
              {canRecord ? (
                <Button size="sm" onClick={onRecordAnswer}>
                  Record answer
                </Button>
              ) : null}
            </div>
          ) : null}
        </div>
        <dl className="divide-y">
          <Detail label="Status">
            <ParentConfirmationBadge status={confirmation.status} booked={booking.status === 'BOOKED'} />
          </Detail>
          {confirmation.at ? (
            <Detail label="Recorded">{joined(istMoment(confirmation.at), confirmation.by && `by ${confirmation.by.full_name}`)}</Detail>
          ) : null}
          {confirmation.reason ? <Detail label="Reason">{confirmation.reason.label}</Detail> : null}
          {requestSent ? <Detail label="Request">{requestSent}</Detail> : null}
        </dl>
      </div>
      {communication.planned ? (
        <>
          <div>
            <Heading>Communication steps</Heading>
            <ol className="divide-y">
              {tasks.map((task) => (
                <li key={task.id} className="py-2 text-sm">
                  <div className="flex items-start justify-between gap-2">
                    <span className="font-medium">{stepLabel(task)}</span>
                    <TaskStateBadge task={task} booking={booking} />
                  </div>
                  {stepLine(task, booking) ? (
                    <p className="text-muted-foreground mt-0.5 text-xs">{stepLine(task, booking)}</p>
                  ) : null}
                </li>
              ))}
            </ol>
          </div>
          <div>
            <Heading>Message history</Heading>
            {messages.length ? (
              <ol className="divide-y">
                {messages.map((message) => (
                  <MessageItem key={message.id} message={message} />
                ))}
              </ol>
            ) : (
              <p className="text-muted-foreground py-2 text-sm">No messages yet.</p>
            )}
          </div>
        </>
      ) : communication.redemo ? (
        // A Re-Demo (backend bookings.redemos) has no plan: nothing is ever sent to its parent.
        <p className="text-muted-foreground text-sm">
          No messages are sent for a Re-Demo: the BDE contacts the parent directly with its date, time and tutor.
        </p>
      ) : (
        <p className="text-muted-foreground text-sm">{unplannedText(communication)}</p>
      )}
    </div>
  );
}

/** CommunicationDetails once read (useBookingCommunication), or why it could not be. */
export function CommunicationBody({ communication, failure, retry, onOpenWhatsApp, onRecordAnswer }) {
  if (failure && (failure.status === 403 || failure.status === 404)) {
    return (
      <p className="text-muted-foreground py-2 text-sm">
        {failure.status === 404
          ? 'No communication found for this booking.'
          : "You don't have access to this booking's communication."}
      </p>
    );
  }
  if (failure) {
    return (
      <div className="flex flex-wrap items-center gap-3 pt-2">
        <p className="text-destructive text-sm">{failure.message}</p>
        <Button variant="outline" size="sm" onClick={retry}>
          Try again
        </Button>
      </div>
    );
  }
  if (!communication) return <Skeleton className="mt-2 h-40" aria-busy="true" />;
  return (
    <CommunicationDetails
      communication={communication}
      onOpenWhatsApp={onOpenWhatsApp}
      onRecordAnswer={onRecordAnswer}
    />
  );
}
