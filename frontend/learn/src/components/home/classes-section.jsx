import { cn } from '../../lib/utils';

const cards = [
  {
    key: 'purchased',
    label: 'Purchased',
    bgClass: 'bg-info-subtle',
    borderClass: 'border-info/15',
    numberClass: 'text-info',
    labelClass: 'text-info/65'
  },
  {
    key: 'scheduled',
    label: 'Scheduled',
    bgClass: 'bg-primary-subtle',
    borderClass: 'border-primary/15',
    numberClass: 'text-primary-hover',
    labelClass: 'text-primary-hover/65'
  },
  {
    key: 'attended',
    label: 'Attended',
    bgClass: 'bg-warning-subtle',
    borderClass: 'border-warning/15',
    numberClass: 'text-warning',
    labelClass: 'text-warning/65'
  }
];

/** Hours as the API sends them: 62 or 61.5. */
function formatHours(value) {
  const hours = Number(value);
  return Number.isInteger(hours) ? String(hours) : hours.toFixed(1);
}

/**
 * Purchased is the class quota in hours; Scheduled and Attended count this
 * student's classes in Eduport Plus. Hours attended before Eduport Plus
 * (a prefilled student's history) are shown on their own line, never added to
 * Attended.
 */
export function ClassesSection({
  totalClassQuota,
  scheduledCount,
  attendedCount,
  historicalAttendedHours = null,
  loading
}) {
  const values = [totalClassQuota, scheduledCount, attendedCount];
  const historical = Number(historicalAttendedHours) || 0;

  return (
    <section>
      <h2 className="text-text-primary text-base font-semibold">
        Your Classes
      </h2>
      <p className="text-text-secondary mt-1 mb-3 text-sm">
        A snapshot of your class credits.
      </p>
      <div className="grid grid-cols-3 gap-3">
        {cards.map((card, i) => (
          <div
            key={card.key}
            className={cn(
              'flex flex-col items-center justify-center gap-1 rounded-2xl border px-3 py-4',
              card.bgClass,
              card.borderClass
            )}
          >
            <span
              className={cn(
                'text-3xl font-bold tabular-nums',
                card.numberClass
              )}
            >
              {loading && i > 0 ? '–' : values[i]}
            </span>
            <span
              className={cn(
                'text-xs font-medium',
                card.labelClass
              )}
            >
              {card.label}
            </span>
          </div>
        ))}
      </div>
      {historical > 0 ? (
        <p className="border-border text-text-secondary mt-3 rounded-2xl border px-4 py-3 text-sm">
          <span className="text-text-primary font-semibold tabular-nums">{formatHours(historical)} hrs</span> attended
          before Eduport Plus. They are part of your class credits and are not counted in Attended above.
        </p>
      ) : null}
    </section>
  );
}
