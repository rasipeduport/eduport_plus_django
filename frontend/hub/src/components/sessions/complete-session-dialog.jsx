import { useState } from 'react';
import { CheckCircle2Icon } from 'lucide-react';

import api from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import { lifecycleError } from '@/lib/session-lifecycle';
import { ContentInput, contentError, contentPayload, contentStateFor } from './content-input';

/** Send the tutor's optional notes for a session just completed: an upload, or a new link. Nothing when none were given. */
async function sendNotes(session, notes) {
  const payload = contentPayload(notes);
  if (payload.kind === 'file') {
    const form = new FormData();
    form.append('file', payload.file);
    await api.post(`/api/sessions/${session.id}/files/notes/`, form);
  } else if (payload.kind === 'url' && payload.value && payload.value !== (session.notes_link || '')) {
    await api.put('/api/sessions/', { id: session.id, notes_link: payload.value });
  }
}

/**
 * Complete Session (POST /api/sessions/<id>/complete/) for the class's assigned tutor: their explicit statement
 * that they have taught it, any time once it has been started -- before or after its scheduled end. Its notes are
 * optional here and independent of the completion: they go only after the completion has been recorded, and a notes
 * upload that fails leaves the completion in place (the tutor submits them later from Submit Notes). Open while
 * `session` is set -- the caller keeps that object as it was when the dialog opened, so a refreshed list does not
 * reset it; `onOpenChange(false)` closes it; `onCompleted` hears that the list should be read again.
 */
export function CompleteSessionDialog({ session, onOpenChange, onCompleted }) {
  const open = Boolean(session);
  const [current, setCurrent] = useState(null);
  const [notes, setNotes] = useState(() => contentStateFor(null, 'notes'));
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  // The completion is in but its notes were not: the message, and only Close from here.
  const [notesFailure, setNotesFailure] = useState('');

  // Each opening starts afresh (state adjusted during render, React's alternative to a synchronising effect).
  if (session !== current) {
    setCurrent(session);
    if (session) {
      setNotes(contentStateFor(session, 'notes'));
      setPending(false);
      setError('');
      setNotesFailure('');
    }
  }

  const close = () => {
    if (!pending) onOpenChange(false);
  };

  const confirm = async () => {
    if (!current) return;
    const invalid = contentError(notes, { label: 'Session notes' });
    if (invalid) {
      setError(invalid);
      return;
    }
    setPending(true);
    setError('');
    try {
      await api.post(`/api/sessions/${current.id}/complete/`);
    } catch (err) {
      setError(lifecycleError(err, 'Could not complete this session. Please try again.').message);
      setPending(false);
      return;
    }
    try {
      await sendNotes(current, notes);
    } catch (err) {
      const reason = err?.response?.data?.error || err?.response?.data?.message || err?.message || 'the upload failed';
      setNotesFailure(`Session completed, but your notes could not be saved: ${reason}. You can submit them later from Submit Notes.`);
      setPending(false);
      onCompleted?.();
      return;
    }
    setPending(false);
    onCompleted?.();
    onOpenChange(false);
  };

  const studentName = current?.students?.full_name || current?.student?.full_name || '';

  // The dialog lays its rows out in a grid, whose rows grow to their widest unbreakable content by default: a long
  // file name (or title) would widen every row past the dialog and push the buttons out of view. `min-w-0` keeps each
  // row to the dialog's width -- the file name then truncates -- and `break-words` wraps long words in the text rows.
  return (
    <Dialog open={open} onOpenChange={(next) => (next ? null : close())}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Complete Session?</DialogTitle>
          <DialogDescription>Are you sure you have completed this session?</DialogDescription>
        </DialogHeader>

        {current ? (
          <p className="text-muted-foreground m-0 min-w-0 text-sm break-words">
            {[current.title, studentName].filter(Boolean).join(' · ')}
          </p>
        ) : null}

        {notesFailure ? (
          <div role="status" className="bg-warning/10 text-warning flex min-w-0 items-start gap-2 rounded-lg px-3 py-2 text-sm">
            <CheckCircle2Icon className="mt-0.5 size-4 shrink-0" aria-hidden="true" />
            <p className="m-0 min-w-0 break-words">{notesFailure}</p>
          </div>
        ) : (
          <div className="min-w-0 space-y-2">
            {/* The notes field is the Sessions page's own input, themed through the legacy wrapper it is written for. */}
            <div className="legacy-ui">
              <ContentInput label="Session Notes" optional value={notes} onChange={setNotes} disabled={pending} />
            </div>
            <p className="text-muted-foreground m-0 text-xs">
              Notes are not required to complete the session. You can also submit them later from Submit Notes.
            </p>
          </div>
        )}

        {error ? <p role="alert" className="text-destructive m-0 min-w-0 text-sm break-words">{error}</p> : null}

        <DialogFooter>
          {notesFailure ? (
            <Button type="button" onClick={() => onOpenChange(false)}>
              Close
            </Button>
          ) : (
            <>
              <Button type="button" variant="outline" onClick={close} disabled={pending}>
                Cancel
              </Button>
              <Button type="button" onClick={confirm} disabled={pending}>
                {pending ? 'Completing…' : 'Confirm Completion'}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
