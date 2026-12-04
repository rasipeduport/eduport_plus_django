import { useState } from 'react';
import { PlayIcon } from 'lucide-react';

import api from '@/lib/api';
import { Button } from '@/components/ui/button';
import { FormDialog } from '@/components/form-dialog';
import { examMeetLink, openMeetTab, showMeet } from '@/lib/meet-rooms';
import { lifecycleError } from '@/lib/session-lifecycle';

/**
 * Start Exam (POST /api/exams/<id>/start/), for the student's mentor or an administrator (Record Exam Results; the
 * API also checks the student is theirs), shown by the Exams table only from 5 minutes before the exam until it
 * ends. Confirmed first: the start is recorded, with who gave it, by the server's clock and cannot be undone here.
 * Once started, the exam's room -- its mentor's Meet link, never the student's or a tutor's -- opens in a new tab,
 * an administrator's start included, and `onStarted` hears it; a refusal is shown in the dialog, and `onRefresh`
 * reads the list again once it closes.
 */
export function StartExamButton({ exam, onStarted, onRefresh }) {
  const [open, setOpen] = useState(false);
  const [error, setError] = useState(null);
  const [pending, setPending] = useState(false);
  const [refused, setRefused] = useState(false);

  const meetLink = examMeetLink(exam);
  const studentName = exam.students?.full_name || 'the student';

  function changeOpen(next) {
    setOpen(next);
    if (next) {
      setError(null);
      setRefused(false);
    } else if (refused) {
      onRefresh?.();
    }
  }

  async function start() {
    setPending(true);
    setError(null);
    const meetTab = openMeetTab(meetLink);
    try {
      const response = await api.post(`/api/exams/${exam.id}/start/`);
      const started = response.data.exam;
      showMeet(meetTab, examMeetLink(started));
      setOpen(false);
      onStarted?.(started);
    } catch (err) {
      meetTab?.close();
      const failure = lifecycleError(err, 'Could not start this exam. Please try again.');
      setError(failure.message);
      // Refused for good: what the table shows is out of date.
      setRefused(failure.status === 403 || failure.status === 404 || failure.status === 409);
    } finally {
      setPending(false);
    }
  }

  return (
    <>
      <Button size="sm" onClick={() => changeOpen(true)} aria-label={`Start Exam: ${exam.chapter_name}`}>
        <PlayIcon className="size-4" />
        Start Exam
      </Button>
      <FormDialog
        open={open}
        onOpenChange={changeOpen}
        title="Start Exam?"
        description={`${exam.chapter_name} · ${studentName}`}
        error={error}
        onConfirm={start}
        confirmLabel="Start Exam"
        pendingLabel="Starting…"
        confirmDisabled={refused}
        cancelLabel="Not yet"
        pending={pending}
      >
        <p className="text-muted-foreground text-sm">
          This records that the exam has started now. It cannot be undone. When the exam is over, use Mark as
          Completed.{' '}
          {meetLink
            ? "Google Meet opens in a new tab, in the mentor's room."
            : "This exam's mentor has no Meet link yet, so Google Meet will not open. An administrator can add it in Team."}
        </p>
      </FormDialog>
    </>
  );
}
