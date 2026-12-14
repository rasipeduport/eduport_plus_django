import { Badge } from '@/components/ui/badge';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { EXAM_STATE_VARIANT, examState, examStatusLabel } from '@/lib/exam-status';

/**
 * A chapter exam's status (lib/exam-status examState) -- Scheduled, In Progress, Awaiting Completion, Not Started,
 * Completed, Scored or Cancelled -- with a "Result Pending" chip beside Completed while its score is still to be
 * recorded, and why it was cancelled on hover. The Exams table and the student profile's Exams tab both show it.
 */
export function ExamStatusBadge({ exam, now }) {
  const state = examState(exam, now);
  const badge = <Badge variant={EXAM_STATE_VARIANT[state]}>{examStatusLabel(exam, now)}</Badge>;
  if (state === 'completed') {
    return (
      <span className="inline-flex flex-wrap items-center gap-1">
        {badge}
        <Badge variant="warning">Result Pending</Badge>
      </span>
    );
  }
  if (state === 'cancelled' && exam.cancellation_reason) {
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <span className="cursor-help">{badge}</span>
        </TooltipTrigger>
        <TooltipContent>
          <p className="max-w-xs">{exam.cancellation_reason}</p>
        </TooltipContent>
      </Tooltip>
    );
  }
  return badge;
}
