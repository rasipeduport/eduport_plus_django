import { CheckIcon } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { META_ACCEPTANCE_NOTE, acceptedByMeta, messageState, parentConfirmationState, taskState } from '@/lib/communications';

/** The parent's answer to the confirmation request (`booked`: whether it is still to follow up); "—" when none is shown. */
export function ParentConfirmationBadge({ status, booked }) {
  const state = parentConfirmationState(status, booked);
  if (!state) return <span className="text-muted-foreground">—</span>;
  return <Badge variant={state.variant}>{state.label}</Badge>;
}

/** A task's state; the pre-activity BDE reminder's by its `booking` too (lib/communications reminderState). */
export function TaskStateBadge({ task, booking }) {
  const state = taskState(task, booking);
  return <Badge variant={state.variant}>{state.label}</Badge>;
}

export function MessageStateBadge({ message }) {
  const state = messageState(message);
  const accepted = acceptedByMeta(message);
  return (
    <Badge variant={state.variant} title={accepted ? META_ACCEPTANCE_NOTE : undefined}>
      {state.label}
      {accepted ? <CheckIcon role="img" aria-label={META_ACCEPTANCE_NOTE} /> : null}
    </Badge>
  );
}
