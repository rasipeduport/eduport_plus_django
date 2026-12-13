import { useState } from 'react';

import { FormDialog } from '@/components/form-dialog';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';
import api from '@/lib/api';
import { ACTION_LABELS, studentStatus } from '@/lib/student-status';

// backend students.lifecycle.REASON_MAX_LENGTH
const REASON_MAX_LENGTH = 500;

const KEEPS_RECORDS = 'Nothing is deleted, and scheduled classes and exams are not cancelled.';

/** What the action will do to `student`, in the words the admin confirms. */
function describe(action, student) {
  const name = student.full_name;
  const back = student.restores_to ? studentStatus(student.restores_to).label : null;
  const returnsTo = back ? ` Their status returns to ${back}.` : ' Their status returns to what it was before.';
  const stillPending =
    student.restores_to === 'pending' ? ' They still need to finish their first sign-in to Learn.' : '';
  switch (action) {
    case 'activate':
      return `${name} has not finished their first sign-in yet. Activating marks the account as in use now; their invitation and password do not change.`;
    case 'inactivate':
      return `${name} will be signed out of Learn and cannot sign in until the account is reactivated. ${KEEPS_RECORDS}`;
    case 'expire':
      return `${name}'s access to Learn ends. Every record is kept, including sessions, payments, homework and exams, and the account can be restored later. Scheduled classes and exams are not cancelled.`;
    case 'reactivate':
      return `${name} can use Learn again.${returnsTo}${stillPending}`;
    case 'restore':
      return `${name}'s account comes back with all its records.${returnsTo}${stillPending}`;
    default:
      return '';
  }
}

/**
 * Confirm one account-status change (POST /api/students/:id/status/) with the
 * reason it is recorded under. The API checks the status the admin saw
 * (`current_status`), so a change made meanwhile is refused, not overwritten;
 * the list is then re-read so the menu offers what is possible now.
 * `onSaved(message)` gets the API's confirmation.
 */
export function StudentStatusDialog({ student, action, open, onOpenChange, onSaved }) {
  const [reason, setReason] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(null);

  // Start afresh each time the dialog opens (state adjusted during render,
  // guarded by the previous value, as in the other student dialogs).
  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setReason('');
      setError(null);
    }
  }

  const label = ACTION_LABELS[action] ?? 'Change status';
  const trimmed = reason.trim();

  async function handleConfirm() {
    setPending(true);
    setError(null);
    try {
      const { data } = await api.post(`/api/students/${student.id}/status/`, {
        action,
        reason: trimmed,
        current_status: student.status,
      });
      onOpenChange(false);
      onSaved?.(data?.message || `${student.full_name}'s status was updated.`);
    } catch (err) {
      const code = err.response?.data?.error;
      setError(err.response?.data?.message || 'Could not change the status. Please try again.');
      // Someone else changed it first: show the status as it is now.
      if (code === 'STATUS_CHANGED' || code === 'TRANSITION_NOT_ALLOWED') onSaved?.();
    } finally {
      setPending(false);
    }
  }

  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={`${label} ${student.full_name}?`}
      description={describe(action, student)}
      error={error}
      onConfirm={handleConfirm}
      confirmLabel={label}
      pendingLabel={`${label.replace(/e$/, '')}ing…`}
      confirmVariant={action === 'expire' ? 'destructive' : 'default'}
      confirmDisabled={!trimmed || trimmed.length > REASON_MAX_LENGTH}
      pending={pending}
      size="md"
    >
      <div className="flex flex-col gap-1.5 py-2">
        <Label htmlFor="status-reason">Reason</Label>
        <Textarea
          id="status-reason"
          value={reason}
          onChange={(event) => setReason(event.target.value)}
          placeholder="Why is this change being made?"
          maxLength={REASON_MAX_LENGTH}
          disabled={pending}
          required
        />
        <p className="text-muted-foreground text-xs">
          Required. Kept in the student's history with your name and the time. {trimmed.length}/{REASON_MAX_LENGTH}
        </p>
      </div>
    </FormDialog>
  );
}
