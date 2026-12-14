import { ArchiveIcon, CircleCheckIcon, CirclePauseIcon, ClockIcon } from 'lucide-react';

import { ToneIcon } from '@/components/dashboard/dashboard-primitives';
import { cn } from '@/lib/utils';

// Each status's icon, and its badge colour (lib/student-status.js) as a ToneIcon tone and
// the selected card's border. The Invitations page uses the same icons for Pending and Activated.
const LOOK = {
  pending: { icon: ClockIcon, tone: 'info', selected: 'border-info bg-info/5' },
  activated: { icon: CircleCheckIcon, tone: 'success', selected: 'border-success bg-success/5' },
  inactive: { icon: CirclePauseIcon, tone: 'warning', selected: 'border-warning bg-warning/5' },
  expired: { icon: ArchiveIcon, tone: 'default', selected: 'border-foreground/30 bg-muted/40' },
};

/**
 * How many of the listed students are in each status (`statuses`, the ones the
 * caller can be served), as cards like the Invitations page's counts. Each card
 * is the status filter too: picking one shows only those students, picking the
 * selected one again shows them all (`onSelect('')`). `counts` and `selected`
 * are the table's own, so the cards and the status dropdown always agree.
 */
export function StatusCards({ statuses, counts, selected, onSelect }) {
  return (
    <ul
      aria-label="Students by status"
      className={cn('grid grid-cols-2 gap-3', statuses.length === 4 ? 'lg:grid-cols-4' : 'lg:grid-cols-3')}
    >
      {statuses.map((status) => {
        const look = LOOK[status.value];
        const active = selected === status.value;
        return (
          <li key={status.value}>
            <button
              type="button"
              aria-pressed={active}
              onClick={() => onSelect(active ? '' : status.value)}
              className={cn(
                'bg-card hover:bg-muted/40 flex w-full items-center gap-3 rounded-xl border p-4 text-left transition-colors',
                'focus-visible:ring-ring/50 outline-none focus-visible:ring-[3px]',
                active && look.selected
              )}
            >
              <ToneIcon icon={look.icon} tone={look.tone} />
              <div className="min-w-0">
                <p className="text-2xl font-semibold tabular-nums">{counts[status.value] ?? 0}</p>
                <p className="text-muted-foreground text-xs font-medium">{status.label}</p>
              </div>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
