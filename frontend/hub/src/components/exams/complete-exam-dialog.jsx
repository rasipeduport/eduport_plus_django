import { useState } from 'react';

import api from '@/lib/api';
import { FormDialog } from '@/components/form-dialog';
import { lifecycleError } from '@/lib/session-lifecycle';

/**
 * Mark as Completed (POST /api/exams/<id>/complete/) for the student's mentor or an administrator: their explicit
 * statement that the exam is over, any time once it has been started -- before or after its scheduled end. It
 * moves the exam to Completed with its result still pending; the score, recording and question papers are
 * recorded afterwards with Record Result and are never touched here. A second completion -- another tab, another
 * person -- changes nothing. Open while `exam` is set (the caller keeps that object as it was when the dialog
 * opened); `onOpenChange(false)` closes it; `onCompleted` hears that the list should be read again.
 */
export function CompleteExamDialog({ exam, onOpenChange, onCompleted }) {
  const open = Boolean(exam);
  const [current, setCurrent] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(null);

  // Each opening starts afresh (state adjusted during render, React's alternative to a synchronising effect).
  if (exam !== current) {
    setCurrent(exam);
    if (exam) {
      setPending(false);
      setError(null);
    }
  }

  const changeOpen = (next) => {
    if (!next && !pending) onOpenChange(false);
  };

  const confirm = async () => {
    if (!current) return;
    setPending(true);
    setError(null);
    try {
      await api.post(`/api/exams/${current.id}/complete/`);
    } catch (err) {
      setError(lifecycleError(err, 'Could not mark this exam completed. Please try again.').message);
      setPending(false);
      return;
    }
    setPending(false);
    onOpenChange(false);
    onCompleted?.();
  };

  return (
    <FormDialog
      open={open}
      onOpenChange={changeOpen}
      title="Mark as Completed?"
      description={current ? `${current.chapter_name} · ${current.students?.full_name || 'the student'}` : undefined}
      error={error}
      onConfirm={confirm}
      confirmLabel="Mark as Completed"
      pendingLabel="Completing…"
      cancelLabel="Not yet"
      pending={pending}
    >
      <p className="text-muted-foreground text-sm">
        This records that the exam is over and moves it to Completed. It cannot be undone. Its result (the score,
        recording and question paper) is recorded afterwards with Record Result.
      </p>
    </FormDialog>
  );
}
