import { CalendarDays, Clock, Layers, Trophy } from 'lucide-react';
import { cn } from '../../lib/utils';

/** Hours as the API sends them: 62 or 61.5 (an overdraft with a real minus sign, −1.5). */
function formatHours(value) {
  const hours = Number(value);
  return (Number.isInteger(hours) ? String(hours) : hours.toFixed(1)).replace('-', '−');
}

const TILE_STYLES = {
  remaining: { tile: 'border-info/15 bg-info-subtle', icon: 'text-info', number: 'text-info', label: 'text-info/75' },
  over: { tile: 'border-danger/15 bg-danger-light', icon: 'text-danger', number: 'text-danger', label: 'text-danger/75' },
  purchased: { tile: 'border-border-light bg-surface-muted', icon: 'text-text-secondary', number: 'text-text-primary', label: 'text-text-secondary' },
  used: { tile: 'border-warning/15 bg-warning-subtle', icon: 'text-warning', number: 'text-warning', label: 'text-warning/80' },
};

/** One hours tile: icon above the figure on phones, beside it from sm up. */
function HoursTile({ icon: Icon, value, label, styles }) {
  return (
    <div
      className={cn(
        'flex min-w-0 flex-col items-center justify-center gap-1 rounded-2xl border px-2 py-3 text-center',
        'sm:flex-row sm:gap-3 sm:px-4 sm:py-4 sm:text-left',
        styles.tile
      )}
    >
      <span className="flex shrink-0 items-center justify-center sm:h-10 sm:w-10 sm:rounded-full sm:bg-white/70">
        <Icon className={cn('h-5 w-5', styles.icon)} aria-hidden="true" />
      </span>
      <span className="min-w-0">
        <span className={cn('block text-xl leading-tight font-bold tabular-nums sm:text-3xl', styles.number)}>
          {value}
          <span className="ml-0.5 text-xs font-semibold sm:ml-1 sm:text-lg">hrs</span>
        </span>
        <span className={cn('block text-xs font-medium sm:mt-0.5 sm:text-sm', styles.label)}>{label}</span>
      </span>
    </div>
  );
}

function ClassCount({ icon: Icon, value, one, many, className }) {
  const count = Number(value) || 0;
  return (
    <div className={cn('flex min-w-0 items-center gap-2', className)}>
      <Icon className="text-text-secondary h-4 w-4 shrink-0 sm:h-5 sm:w-5" aria-hidden="true" />
      <span className="text-text-secondary min-w-0 text-xs leading-snug sm:text-sm">
        <span className="text-text-primary text-sm font-bold tabular-nums sm:text-base">{count}</span> {count === 1 ? one : many}
      </span>
    </div>
  );
}

/**
 * Your Classes: remaining, purchased and used class hours, the usage bar, and
 * the classes scheduled / attended. Hours are the backend's (``quota_hours``
 * on /api/student/dashboard/ = students.services.quota_stats, the Hub
 * profile's quota card), never worked out here; scheduled and attended count
 * classes, not hours. Hours attended before Eduport Plus (a prefilled
 * student's history) count as used and are explained on their own line.
 */
export function ClassesSection({
  totalClassQuota,
  quotaHours = null,
  scheduledCount,
  attendedCount,
  historicalAttendedHours = null,
}) {
  const purchased = Number(quotaHours?.purchased ?? totalClassQuota) || 0;
  const known = quotaHours != null && quotaHours.used_hours != null && quotaHours.remaining_hours != null;
  const used = known ? Number(quotaHours.used_hours) : null;
  const remaining = known ? Number(quotaHours.remaining_hours) : null;
  const over = known && remaining < 0;
  const usedPct = known && purchased > 0 ? Math.min(100, Math.max(0, (used / purchased) * 100)) : 0;
  const historical = Number(historicalAttendedHours) || 0;

  return (
    <section>
      <h2 className="text-text-primary text-base font-semibold">Your Classes</h2>
      <p className="text-text-secondary mt-1 mb-3 text-sm">A snapshot of your class credits.</p>

      <div className="relative z-10 grid grid-cols-3 gap-2 sm:gap-3">
        <HoursTile icon={Clock} value={known ? formatHours(remaining) : '–'} label="Remaining" styles={over ? TILE_STYLES.over : TILE_STYLES.remaining} />
        <HoursTile icon={Layers} value={formatHours(purchased)} label="Purchased" styles={TILE_STYLES.purchased} />
        <HoursTile icon={Layers} value={known ? formatHours(used) : '–'} label="Used" styles={TILE_STYLES.used} />
      </div>

      {/* Tucked under the tiles: usage, then the class counts. */}
      <div className="border-border-light bg-surface-elevated shadow-card -mt-3 rounded-2xl border px-4 pt-6 pb-4 sm:px-5">
        <div className="flex items-baseline justify-between gap-3 text-xs sm:text-sm">
          <span className="text-text-secondary">
            <span className="text-text-primary font-semibold tabular-nums">{known ? formatHours(used) : '–'}</span> of{' '}
            <span className="text-text-primary font-semibold tabular-nums">{formatHours(purchased)}</span> hrs used
          </span>
          {known && purchased > 0 && <span className="text-text-secondary tabular-nums">{Math.round(usedPct)}%</span>}
        </div>
        <div
          className="bg-surface-muted mt-2 h-2 overflow-hidden rounded-full"
          role="progressbar"
          aria-label="Class hours used"
          aria-valuemin={0}
          aria-valuemax={purchased}
          aria-valuenow={known ? Math.max(0, used) : undefined}
          aria-valuetext={known ? `${formatHours(used)} of ${formatHours(purchased)} hours used` : undefined}
        >
          <div className={cn('h-full rounded-full transition-[width] duration-500', over ? 'bg-danger' : 'bg-info')} style={{ width: `${usedPct}%` }} />
        </div>

        <div className="border-border-light mt-4 grid grid-cols-2 border-t pt-3">
          <ClassCount icon={CalendarDays} value={scheduledCount} one="class scheduled" many="classes scheduled" className="pr-3" />
          <ClassCount icon={Trophy} value={attendedCount} one="class attended" many="classes attended" className="border-border-light border-l pl-3 sm:pl-5" />
        </div>
      </div>

      {historical > 0 ? (
        <p className="border-border text-text-secondary mt-3 rounded-2xl border px-4 py-3 text-sm">
          <span className="text-text-primary font-semibold tabular-nums">{formatHours(historical)} hrs</span> attended
          before Eduport Plus. They count as used hours, but not in the classes attended above.
        </p>
      ) : null}
    </section>
  );
}
