import { useId, useState } from 'react';

import api from '@/lib/api';
import { salesError } from '@/lib/sales';
import { issueLabel, issueMoney, resolveReviewUrl, stripeObject } from '@/lib/payments';
import { FormDialog } from '@/components/form-dialog';
import { Button } from '@/components/ui/button';
import { Label } from '@/components/ui/label';
import { Textarea } from '@/components/ui/textarea';

// The note as the API keeps it: whitespace runs collapsed, at least 5 characters (backend sales.review resolve).
const MIN_NOTE = 5;
const tidy = (text) => text.split(/\s+/).filter(Boolean).join(' ');

/**
 * Marks one payment issue resolved, for an administrator only (backend sales.review resolve, action DISMISS), with
 * what they found or did. It records that decision -- who, when and why, kept for good -- and nothing else: no money
 * moves, nothing is refunded or credited, and no EMI, class or balance changes.
 */
export function ResolveIssue({ issue, onChanged }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>Mark as resolved</Button>
    {open ? <ResolveIssueDialog issue={issue} onChanged={onChanged} onClose={() => setOpen(false)} /> : null}
  </>;
}

function ResolveIssueDialog({ issue, onChanged, onClose }) {
  const id = useId();
  const [note, setNote] = useState('');
  const [problem, setProblem] = useState(null);
  // Already resolved: by another administrator, or by an earlier request of this one whose answer never came.
  const [settled, setSettled] = useState(false);
  const [pending, setPending] = useState(false);
  const close = () => {
    onClose();
    if (settled) onChanged();
  };
  const send = async () => {
    setPending(true);
    setProblem(null);
    try {
      await api.post(resolveReviewUrl(issue.id), { action: 'DISMISS', note: tidy(note) });
      onClose();
      onChanged();
    } catch (err) {
      const refused = salesError(err, 'Could not resolve this issue.');
      if (refused.code === 'ALREADY_RESOLVED') {
        setSettled(true);
        setProblem('This issue is already resolved, so this note was not saved. Close this dialog to see its resolution.');
      } else {
        setProblem(refused.message);
      }
    } finally {
      setPending(false);
    }
  };
  const details = [issueMoney(issue), stripeObject(issue)].filter(Boolean).join(' · ');
  return <FormDialog open onOpenChange={(next) => { if (!next) close(); }} title={`Resolve issue: ${issueLabel(issue)}`}
    description="Record what you found or did about this payment. The issue then moves to Resolved issues, with your name, the time and your note."
    onConfirm={send} pending={pending} pendingLabel="Saving…" confirmLabel="Mark as resolved" cancelLabel={settled ? 'Close' : 'Cancel'}
    confirmDisabled={settled || tidy(note).length < MIN_NOTE}>
    <div className="flex min-w-0 flex-col gap-4 text-sm">
      <div className="bg-muted/40 flex flex-col gap-1 rounded-lg border px-3 py-3">
        <p>{issue.summary}</p>
        {details ? <p className="text-muted-foreground text-xs wrap-anywhere">{details}</p> : null}
      </div>
      <p>Resolving only records your decision. Nothing is refunded or credited, and no EMI, class or balance changes.</p>
      <div className="flex flex-col gap-1.5">
        <Label htmlFor={`${id}-note`}>Resolution note (required)</Label>
        <Textarea id={`${id}-note`} value={note} maxLength={2000} disabled={pending || settled} aria-describedby={`${id}-note-hint`}
          onChange={(event) => setNote(event.target.value)} />
        <p id={`${id}-note-hint`} className="text-muted-foreground text-xs">At least {MIN_NOTE} characters. Shown with the issue on the student’s
          Finance tab, to their mentor too, and kept in the audit trail. It can’t be changed later.</p>
      </div>
      {problem ? <p role="alert" className="text-destructive wrap-anywhere">{problem}</p> : null}
    </div>
  </FormDialog>;
}
