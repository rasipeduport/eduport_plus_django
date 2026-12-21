import { CalendarDays } from 'lucide-react';
import { format } from 'date-fns';

function greetingFor(date) {
  const hour = date.getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
}

/** The browser's zone plus its offset, e.g. "Asia/Dubai (GMT+4)". */
function zoneLabel(date) {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const offset = new Intl.DateTimeFormat('en-US', { timeZoneName: 'shortOffset' })
      .formatToParts(date)
      .find((part) => part.type === 'timeZoneName')?.value;
    return [zone, offset ? `(${offset})` : null].filter(Boolean).join(' ');
  } catch {
    return null;
  }
}

/**
 * Greeting + today's date. The name comes from the signed-in user the layout
 * already holds; the date and zone are the browser's, the same clock the
 * session times on this page are shown in. `actions` (a Refresh button, say)
 * sits beside the date, and `filter` (the dashboard's dates) before both,
 * sharing their row while it fits and taking its own on a phone.
 */
export function DashboardHeader({ user, subtitle = "Here's what's happening across Eduport Plus.", actions = null, filter = null }) {
  const now = new Date();
  const firstName = (user?.full_name || '').trim().split(' ')[0] || null;
  const zone = zoneLabel(now);

  return (
    <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3 bde:max-md:flex-col bde:max-md:gap-y-0.5">
      <div className="min-w-0">
        <h1 className="text-xl font-semibold">
          {greetingFor(now)}
          {firstName ? `, ${firstName}` : ''} <span aria-hidden="true">👋</span>
        </h1>
        <p className="text-muted-foreground mt-1 text-sm bde:max-md:hidden">{subtitle}</p>
      </div>
      <div className={filter ? 'flex min-w-0 flex-wrap items-start gap-x-5 gap-y-3 max-sm:w-full sm:justify-end' : 'contents'}>
        {filter}
        <div className="flex items-center gap-2.5">
          {actions}
          <span className="bg-muted text-muted-foreground flex size-8 shrink-0 items-center justify-center rounded-md bde:max-md:hidden">
            <CalendarDays className="size-4" />
          </span>
          {/* On a BDE's phone the date is one quiet line under the greeting. */}
          <div className="min-w-0 bde:max-md:flex bde:max-md:flex-wrap bde:max-md:items-baseline bde:max-md:gap-x-1.5 bde:max-md:text-muted-foreground">
            <p className="text-sm font-medium whitespace-nowrap bde:max-md:text-xs bde:max-md:font-normal">{format(now, 'EEEE, d MMM yyyy')}</p>
            {zone ? <p className="text-muted-foreground text-xs">{zone}</p> : null}
          </div>
        </div>
      </div>
    </div>
  );
}
