import { SlotEditor } from '@/components/exams/slot-editor';
import { useMinuteClock } from '@/hooks/use-minute-clock';

/**
 * The date / time / duration of a class being moved or added -- Reschedule and a series' make-up class -- offering
 * only a start strictly later than now in `zone`, the student's zone (SlotEditor's futureOnly, lib/future-slots), on a
 * clock that moves on as each minute begins.
 */
export function FutureSlotEditor({ zone, ...props }) {
  const now = useMinuteClock();
  return <SlotEditor {...props} futureOnly zone={zone} now={now} />;
}
