import { useEffect, useRef, useState } from 'react';
import { format } from 'date-fns';
import { AlertTriangleIcon, ChevronDownIcon, PlusIcon, XIcon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { ButtonGroup } from '@/components/ui/button-group';
import { Calendar } from '@/components/ui/calendar';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Separator } from '@/components/ui/separator';
import { Sheet, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { useMinuteClock } from '@/hooks/use-minute-clock';
import api from '@/lib/api';
import { describeApiError } from '@/lib/api-errors';
import { futureCalendarRange, futureSlotOptions, keepFuture, slotHasPassed, startInPastMessage } from '@/lib/future-slots';
import { classIndexIn, invalidParts, isTimeRefusal, revealError } from '@/lib/scheduling-errors';
import { cn, normalizeTitle } from '@/lib/utils';
import {
  DEFAULT_TIMEZONE,
  MENTOR_TIMEZONE,
  formatDateInZone,
  formatTimeInZone,
  timezoneShortLabel,
  zonedWallTimeToUtc,
} from '@/lib/timezone';

import { PlanDetailsButton } from './plan-details';
import { SchedulingError } from './scheduling-error';
import { TimeSelect } from './time-select';
import { TimezoneSelect } from './timezone-select';

const MAX_SERIES_ITEMS = 20;
const HOURS = Array.from({ length: 12 }, (_, i) => i + 1);
const MINUTES = Array.from({ length: 12 }, (_, i) => (i * 5).toString().padStart(2, '0'));
const DURATIONS = [0.5, 1, 1.5, 2];

const HOUR_OPTIONS = HOURS.map((h) => ({ value: String(h), label: String(h) }));
const MINUTE_OPTIONS = MINUTES.map((m) => ({ value: m, label: m }));
const DURATION_OPTIONS = DURATIONS.map((d) => ({ value: String(d), label: `${d}h` }));

const emptyClass = () => ({ date: undefined, hour: '', minute: '', meridiem: '', duration: 1 });

const nextDay = (d) => {
  const r = new Date(d);
  r.setDate(r.getDate() + 1);
  return r;
};

const prefilledFrom = (prev) => ({
  date: prev.date ? nextDay(prev.date) : undefined,
  hour: prev.hour,
  minute: prev.minute,
  meridiem: prev.meridiem,
  duration: prev.duration,
});

function to24Hour(hour12, meridiem) {
  if (meridiem === 'AM') return hour12 === 12 ? 0 : hour12;
  return hour12 === 12 ? 12 : hour12 + 12;
}

/**
 * The calendar day a picked `Date` represents, read from its LOCAL parts.
 * `toISOString().slice(0, 10)` would be wrong: the calendar hands back
 * midnight local, which in any zone ahead of UTC belongs to the previous day.
 */
function toLocalDateString(d) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** A completed row as the student's wall clock reads it. Null while incomplete. */
function wallTimeFor(c) {
  if (!c.date || c.hour === '' || c.minute === '' || c.meridiem === '') return null;
  const hour24 = to24Hour(Number(c.hour), c.meridiem);
  return { date: toLocalDateString(c.date), time: `${String(hour24).padStart(2, '0')}:${c.minute}` };
}

/**
 * The instant a row names, for previewing only; the API re-derives it from the
 * wall time and zone, and that result is what gets stored. Null when the row is
 * incomplete or the time falls in a DST gap (the submit path explains why).
 */
function startInstantFor(c, zone) {
  const wall = wallTimeFor(c);
  if (!wall) return null;
  try {
    return zonedWallTimeToUtc(wall, zone);
  } catch {
    return null;
  }
}

function formatCredits(value) {
  return Number.isInteger(value) ? value.toString() : value.toFixed(1);
}

function Switch({ checked, onCheckedChange, id, disabled }) {
  return (
    <button
      id={id}
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={cn(
        'relative inline-flex h-5 w-9 shrink-0 cursor-pointer items-center rounded-full border-2 border-transparent transition-colors',
        'focus-visible:ring-ring/50 focus-visible:outline-none focus-visible:ring-[3px]',
        'disabled:cursor-not-allowed disabled:opacity-50',
        checked ? 'bg-primary' : 'bg-input'
      )}
    >
      <span
        className={cn(
          'bg-background pointer-events-none inline-block size-4 rounded-full shadow-sm ring-0 transition-transform',
          checked ? 'translate-x-4' : 'translate-x-0'
        )}
      />
    </button>
  );
}

/**
 * One class's date / time / duration. Only a start strictly later than `now` may be picked, judged in `zone` -- the
 * student's zone the times are entered in, never the device's (lib/future-slots): days before today there are
 * disabled, and on today the hours, minutes and AM/PM already gone; a change that would still leave a past time
 * selected clears the part that has passed. Only the clock moving on can make a picked time pass, which the row
 * then says.
 *
 * `error`, an error about this class, is shown right above its date and time, and the parts it is about are marked
 * invalid -- the missing ones, or else all of them (lib/scheduling-errors) -- pointing at it (`errorId`).
 */
function ClassRowEditor({ row, index, compact, canRemove, onChange, onRemove, zone, now, error, errorId }) {
  const [calendarOpen, setCalendarOpen] = useState(false);
  const flagged = error ? invalidParts(row) : () => false;
  const errorProps = (part) => (flagged(part) ? { 'aria-invalid': true, 'aria-describedby': errorId } : {});
  const errorBox = error ? <SchedulingError id={errorId} error={error} /> : null;

  // Whatever order the parts are picked in, a part that would leave a past time selected is cleared (keepFuture).
  const set = (key, value) => onChange(keepFuture({ ...row, [key]: value }, zone, now, MINUTE_OPTIONS));
  const range = futureCalendarRange(zone, now);
  const offer = futureSlotOptions(row, zone, now, { hours: HOUR_OPTIONS, minutes: MINUTE_OPTIONS });
  // The row's own note that its time has passed gives way to an error shown for it (the same thing, said once).
  const passed = !error && slotHasPassed(row, zone, now);
  const passedNote = passed && (
    <p className="text-destructive m-0 text-xs" data-testid="slot-passed">
      {compact ? `Class ${index + 1}: this` : 'This'} time has already passed in {timezoneShortLabel(zone)}. Choose a
      later date or time.
    </p>
  );

  if (!compact) {
    return (
      <div className="flex flex-col gap-3" data-error-scope={error ? '' : undefined}>
        {errorBox}
        <div className="flex flex-wrap items-end gap-3">
          <div className="flex flex-col gap-1.5">
            <span className="text-muted-foreground text-xs">Date</span>
            <Popover modal open={calendarOpen} onOpenChange={setCalendarOpen}>
              <PopoverTrigger asChild>
                <Button type="button" variant="outline" className="w-48 justify-between font-normal dark:aria-invalid:border-destructive" {...errorProps('date')}>
                  <span className="truncate">{row.date ? format(row.date, 'PPP') : 'Select date'}</span>
                  <ChevronDownIcon className="shrink-0" />
                </Button>
              </PopoverTrigger>
              <PopoverContent className="w-auto overflow-hidden p-0" align="start">
                <Calendar
                  mode="single"
                  selected={row.date}
                  captionLayout="dropdown"
                  defaultMonth={row.date}
                  disabled={{ before: range.first }}
                  startMonth={range.first}
                  today={range.first}
                  endMonth={range.last}
                  onSelect={(date) => {
                    set('date', date);
                    setCalendarOpen(false);
                  }}
                />
              </PopoverContent>
            </Popover>
          </div>

          <div className="flex flex-col gap-1.5">
            <span className="text-muted-foreground text-xs">Time</span>
            <div className="flex items-center gap-1.5">
              <TimeSelect
                ariaLabel="Hour"
                value={row.hour}
                onValueChange={(v) => set('hour', v)}
                options={offer.hours}
                placeholder="HH"
                className="w-20"
                invalid={flagged('hour')}
                describedBy={errorId}
              />
              <span className="text-muted-foreground">:</span>
              <TimeSelect
                ariaLabel="Minute"
                value={row.minute}
                onValueChange={(v) => set('minute', v)}
                options={offer.minutes}
                placeholder="MM"
                className="w-20"
                invalid={flagged('minute')}
                describedBy={errorId}
              />
              <ButtonGroup className="ml-1">
                <Button
                  type="button"
                  size="sm"
                  variant={row.meridiem === 'AM' ? 'default' : 'outline'}
                  onClick={() => set('meridiem', 'AM')}
                  disabled={offer.amDisabled}
                  className="dark:aria-invalid:border-destructive"
                  {...errorProps('meridiem')}
                >
                  AM
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant={row.meridiem === 'PM' ? 'default' : 'outline'}
                  onClick={() => set('meridiem', 'PM')}
                  disabled={offer.pmDisabled}
                  className="dark:aria-invalid:border-destructive"
                  {...errorProps('meridiem')}
                >
                  PM
                </Button>
              </ButtonGroup>
            </div>
          </div>
        </div>

        {passedNote}

        <div className="flex flex-col gap-2">
          <Label>Duration</Label>
          <ButtonGroup>
            {DURATIONS.map((d) => (
              <Button
                key={d}
                type="button"
                size="sm"
                variant={row.duration === d ? 'default' : 'outline'}
                onClick={() => set('duration', d)}
              >
                {d === 1 ? '1 hour' : `${d} hours`}
              </Button>
            ))}
          </ButtonGroup>
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-1" data-error-scope={error ? '' : undefined}>
      <span className="text-muted-foreground text-xs">Class {index + 1}</span>
      {errorBox}
      <div className="flex flex-wrap items-center gap-1.5">
        <Popover modal open={calendarOpen} onOpenChange={setCalendarOpen}>
          <PopoverTrigger asChild>
            <Button type="button" variant="outline" size="sm" className="h-9 w-[88px] justify-between px-2 font-normal dark:aria-invalid:border-destructive" {...errorProps('date')}>
              <span className="truncate">{row.date ? format(row.date, 'd MMM') : 'Date'}</span>
              <ChevronDownIcon className="size-3.5 shrink-0" />
            </Button>
          </PopoverTrigger>
          <PopoverContent className="w-auto overflow-hidden p-0" align="start">
            <Calendar
              mode="single"
              selected={row.date}
              captionLayout="dropdown"
              defaultMonth={row.date}
              disabled={{ before: range.first }}
              startMonth={range.first}
              today={range.first}
              endMonth={range.last}
              onSelect={(date) => {
                set('date', date);
                setCalendarOpen(false);
              }}
            />
          </PopoverContent>
        </Popover>

        <TimeSelect
          ariaLabel="Hour"
          value={row.hour}
          onValueChange={(v) => set('hour', v)}
          options={offer.hours}
          placeholder="HH"
          className="w-16 px-2"
          invalid={flagged('hour')}
          describedBy={errorId}
        />
        <TimeSelect
          ariaLabel="Minute"
          value={row.minute}
          onValueChange={(v) => set('minute', v)}
          options={offer.minutes}
          placeholder="MM"
          className="w-16 px-2"
          invalid={flagged('minute')}
          describedBy={errorId}
        />
        <ButtonGroup>
          <Button
            type="button"
            size="sm"
            variant={row.meridiem === 'AM' ? 'default' : 'outline'}
            onClick={() => set('meridiem', 'AM')}
            disabled={offer.amDisabled}
            className="px-2 dark:aria-invalid:border-destructive"
            {...errorProps('meridiem')}
          >
            AM
          </Button>
          <Button
            type="button"
            size="sm"
            variant={row.meridiem === 'PM' ? 'default' : 'outline'}
            onClick={() => set('meridiem', 'PM')}
            disabled={offer.pmDisabled}
            className="px-2 dark:aria-invalid:border-destructive"
            {...errorProps('meridiem')}
          >
            PM
          </Button>
        </ButtonGroup>
        <TimeSelect
          ariaLabel="Duration (hours)"
          value={String(row.duration)}
          onValueChange={(v) => set('duration', Number(v))}
          options={DURATION_OPTIONS}
          placeholder="Dur"
          className="w-[72px] px-2"
        />
        {canRemove && (
          <Button type="button" variant="ghost" size="icon-sm" onClick={onRemove} aria-label={`Remove class ${index + 1}`}>
            <XIcon className="size-4" />
          </Button>
        )}
      </div>
      {passedNote}
    </div>
  );
}

/**
 * Right-side "New Session" drawer, ported from the Hub's NewSessionSheet.
 *
 * `student` is the row from GET /api/students/ the page is filtered on (id,
 * total_class_quota, tutor_profile, timezone); `creditsUsed` is the hours of
 * their non-cancelled sessions. The API enforces every rule again -- quota,
 * conflicts, tutor, zone -- this sheet only mirrors them for fast feedback.
 */
export function NewSessionSheet({ student, creditsUsed = 0, open, onOpenChange, onCreated }) {
  const studentId = student?.id ?? '';
  const classQuota = student?.total_class_quota ?? 0;
  const hasTutor = Boolean(student?.tutor_profile);
  // Raw column: null when unset, which the sheet surfaces.
  const studentTimezone = student?.timezone || null;
  // Times are entered in the student's zone. Falls back to IST when the
  // student has none set, which matches how sessions were scheduled before.
  const initialTimezone = studentTimezone ?? DEFAULT_TIMEZONE;

  const [title, setTitle] = useState('');
  const [isSeries, setIsSeries] = useState(false);
  const [classes, setClasses] = useState([emptyClass()]);
  const [timezone, setTimezone] = useState(initialTimezone);

  const [isSaving, setIsSaving] = useState(false);
  // What was refused and where it is shown (lib/scheduling-errors) -- one place only: beside the title
  // ({ at: 'title' }), above a class's date and time ({ at: 'class', index }), or, about no one field, right above
  // Create ({ at: 'form' }), outside the scrolling part so it is always in view.
  const [problem, setProblem] = useState(null);
  const fail = (at, error, index = null) => setProblem({ at, error, index });
  const classError = (index) => (problem?.at === 'class' && problem.index === index ? problem.error : null);
  // What may still be picked moves on with the clock while the sheet is open (only a time still to come).
  const now = useMinuteClock();
  const sheetRef = useRef(null);
  // Each error is brought into view as it is shown, with the focus on the field it is about.
  useEffect(() => {
    if (problem) revealError(sheetRef.current);
  }, [problem]);

  // The page mounts one sheet and the filtered student can change while it is
  // closed, so the form re-syncs from the student each time it opens.
  // Adjusting state during render, guarded by the previous open value, is
  // React's recommended alternative to a synchronising effect.
  const [prevOpen, setPrevOpen] = useState(open);
  if (open !== prevOpen) {
    setPrevOpen(open);
    if (open) {
      setTitle('');
      setIsSeries(false);
      setClasses([emptyClass()]);
      setTimezone(initialTimezone);
      setProblem(null);
    }
  }

  // Saving writes the zone back to the student, but only when the mentor
  // actually picks a different one. Compared against the RESOLVED initial
  // value, not the raw column: a student with no timezone opens on the IST
  // default, and treating that as a change would PUT on every booking.
  const timezoneChanged = timezone !== initialTimezone;

  const effective = isSeries ? classes : classes.slice(0, 1);
  const seriesCreditsTotal = effective.reduce((sum, c) => sum + c.duration, 0);
  const creditsRemaining = Math.max(0, classQuota - creditsUsed);
  const overBudget = seriesCreditsTotal > classQuota - creditsUsed + 1e-9;

  const normalizedTitle = normalizeTitle(title);
  const reachedCap = classes.length >= MAX_SERIES_ITEMS;

  const resetForm = () => {
    setTitle('');
    setIsSeries(false);
    setClasses([emptyClass()]);
    setTimezone(initialTimezone);
    setProblem(null);
  };

  const handleOpenChange = (value) => {
    if (isSaving) return;
    if (!value) resetForm();
    onOpenChange(value);
  };

  // An error about the classes goes once they change: the one about a class edited, or -- as the rows renumber,
  // switch between one and a series, or move to another zone -- any of them.
  const clearClassError = (index = null) =>
    setProblem((prev) => (prev?.at === 'class' && (index === null || prev.index === index) ? null : prev));

  const updateRow = (index, next) => {
    setClasses((prev) => prev.map((c, i) => (i === index ? next : c)));
    clearClassError(index);
  };

  const removeRow = (index) => {
    setClasses((prev) => prev.filter((_, i) => i !== index));
    clearClassError();
  };

  const changeSeries = (value) => {
    setIsSeries(value);
    clearClassError();
  };

  // Another zone moves "today": a class whose day or time has now passed there loses that part (keepFuture).
  const changeTimezone = (zone) => {
    setTimezone(zone);
    setClasses((prev) => prev.map((c) => keepFuture(c, zone, Date.now(), MINUTE_OPTIONS)));
    clearClassError();
  };

  const addRow = () => {
    if (reachedCap) return;
    setClasses((prev) => [...prev, prefilledFrom(prev[prev.length - 1])]);
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setProblem(null);

    if (!studentId) {
      fail('form', 'Missing student scope.');
      return;
    }
    if (!hasTutor) {
      fail('form', 'This student has no tutor assigned. Assign a tutor before creating a session.');
      return;
    }
    if (!normalizedTitle) {
      fail('title', 'Please enter a session title.');
      return;
    }

    // Wall clock + zone go to the API, which converts to UTC. The mentor's
    // browser zone is not involved in the stored value at any point.
    const items = [];
    for (let i = 0; i < effective.length; i++) {
      const row = effective[i];
      const label = isSeries ? `Class ${i + 1}` : 'this session';
      const wall = wallTimeFor(row);
      if (!wall) {
        fail('class', `Please complete date, hour, minute, and AM/PM for ${label}.`, i);
        return;
      }
      // Catches DST gaps before a round trip; the API re-checks anyway.
      let instant;
      try {
        instant = zonedWallTimeToUtc(wall, timezone);
      } catch (err) {
        fail('class', err instanceof Error ? `${label}: ${err.message}` : `${label}: invalid date and time.`, i);
        return;
      }
      // Every class must start strictly later than now (the API's START_IN_PAST), judged as instants -- the
      // student's zone decides which instant a wall time names, the device's zone never does.
      if (instant.getTime() <= Date.now()) {
        fail('class', startInPastMessage(isSeries ? `Class ${i + 1}` : 'This session', instant, timezone), i);
        return;
      }
      items.push({ local_date: wall.date, local_time: wall.time, duration_hours: row.duration });
    }

    if (overBudget) {
      fail('form', `Selected ${isSeries ? 'series' : 'duration'} exceeds the remaining quota balance.`);
      return;
    }

    setIsSaving(true);
    try {
      // Persist the zone first. Anything rendering from the student's zone
      // would otherwise show a session created in a zone the student does not
      // carry at the wrong hour. Fail closed rather than saving one.
      if (timezoneChanged) {
        try {
          await api.put('/api/students/', { id: studentId, timezone });
        } catch (err) {
          fail('form', err.response?.data?.message || err.response?.data?.error || "Failed to update the student's timezone.");
          return;
        }
      }

      try {
        await api.post('/api/sessions/', {
          student_id: studentId,
          base_title: title,
          series: isSeries,
          timezone,
          items,
        });
      } catch (err) {
        // A 409 names the session that blocks the slot (tutor or student);
        // the API's text and the conflict details are shown as they came --
        // above the class it is about when it is about a class's time (it has
        // passed, or clashes: "Class 2 ..." in a series), else by Create.
        if (!err.response) {
          fail('form', 'Network error. Please try again.');
          return;
        }
        const refused = describeApiError(err, 'Failed to create session(s).');
        const index = isTimeRefusal(refused) ? (isSeries ? classIndexIn(refused.message) : 0) : null;
        if (index !== null && index < effective.length) fail('class', refused, index);
        else fail('form', refused);
        return;
      }

      onCreated?.();
      resetForm();
      onOpenChange(false);
    } finally {
      setIsSaving(false);
    }
  };

  // For a series this is the first class -- the reference under the quota
  // line shows that one, since a row per class would bury the quota it sits
  // next to.
  const singleRow = effective[0];
  const singleStart = singleRow ? startInstantFor(singleRow, timezone) : null;
  const singleEnd = singleStart ? new Date(singleStart.getTime() + singleRow.duration * 60 * 60 * 1000) : null;

  return (
    <Sheet open={open} onOpenChange={handleOpenChange}>
      <SheetContent ref={sheetRef} side="right" className="flex flex-col sm:max-w-md">
        <SheetHeader>
          <SheetTitle>New Session</SheetTitle>
          <SheetDescription>Schedule a new 1-to-1 session for this student.</SheetDescription>
          <PlanDetailsButton studentId={studentId} />
        </SheetHeader>

        <form id="new-session-form" onSubmit={handleSubmit} className="flex flex-1 flex-col gap-6 overflow-y-auto px-4 py-2">
          {!hasTutor && (
            <div className="border-destructive/40 bg-destructive/5 text-destructive flex items-start gap-2 rounded-md border px-3 py-2 text-sm">
              <AlertTriangleIcon className="mt-0.5 size-4 shrink-0" />
              <span>This student has no tutor assigned. Assign a tutor before scheduling a session.</span>
            </div>
          )}

          <div className="flex flex-col gap-2" data-error-scope={problem?.at === 'title' ? '' : undefined}>
            <Label htmlFor="session-title">Session Title</Label>
            {problem?.at === 'title' && <SchedulingError id="session-title-error" error={problem.error} />}
            <Input
              id="session-title"
              value={title}
              onChange={(e) => {
                setTitle(e.target.value);
                setProblem((prev) => (prev?.at === 'title' ? null : prev));
              }}
              placeholder="e.g. Real Numbers"
              aria-invalid={problem?.at === 'title' || undefined}
              aria-describedby={problem?.at === 'title' ? 'session-title-error' : undefined}
            />
            {normalizedTitle && (
              <p className="text-muted-foreground text-xs">
                Saved as:{' '}
                <span className="text-foreground font-medium">
                  {normalizedTitle}
                  {isSeries ? ' - Class N' : ''}
                </span>
              </p>
            )}
          </div>

          <Separator />

          <label htmlFor="series-toggle" className="flex cursor-pointer items-center justify-between gap-3">
            <div className="flex flex-col">
              <span className="text-sm font-medium">Schedule as a series</span>
              <span className="text-muted-foreground text-xs">Book multiple recurring classes at once.</span>
            </div>
            <Switch id="series-toggle" checked={isSeries} onCheckedChange={changeSeries} disabled={isSaving} />
          </label>

          <div className="flex flex-col gap-3">
            {/* One zone governs every class in a series: it belongs to the
                student, not to an individual booking. */}
            <div className="flex flex-wrap items-center justify-between gap-2">
              <Label>Date &amp; Time</Label>
              <TimezoneSelect value={timezone} onValueChange={changeTimezone} disabled={isSaving} className="w-56" />
            </div>
            <p className="text-muted-foreground -mt-1 text-xs">
              {!studentTimezone
                ? 'This student has no timezone set. Enter times in the timezone you pick — saving will store it on the student.'
                : timezoneChanged
                  ? "Enter the student's local time. Saving will update the student's timezone to this."
                  : "Enter the student's local time. Changing this updates the student's timezone."}
            </p>
            {!isSeries ? (
              <ClassRowEditor
                row={classes[0]}
                index={0}
                compact={false}
                canRemove={false}
                onChange={(next) => updateRow(0, next)}
                onRemove={() => {}}
                zone={timezone}
                now={now}
                error={classError(0)}
                errorId="class-1-error"
              />
            ) : (
              <div className="flex flex-col gap-3">
                {classes.map((c, i) => (
                  <ClassRowEditor
                    key={i}
                    row={c}
                    index={i}
                    compact
                    canRemove={classes.length > 1}
                    onChange={(next) => updateRow(i, next)}
                    onRemove={() => removeRow(i)}
                    zone={timezone}
                    now={now}
                    error={classError(i)}
                    errorId={`class-${i + 1}-error`}
                  />
                ))}
                <Button type="button" variant="outline" onClick={addRow} disabled={reachedCap} className="w-full border-dashed">
                  <PlusIcon className="size-4" />
                  {reachedCap ? `Series cap reached (${MAX_SERIES_ITEMS})` : `Add Class ${classes.length + 1}`}
                </Button>
              </div>
            )}
          </div>

          {!isSeries && singleStart && singleEnd && (
            <div className="bg-muted/40 text-muted-foreground rounded-md border px-3 py-2 text-xs">
              Session scheduled: <span className="text-foreground font-medium">{formatDateInZone(singleStart, timezone)}</span>{' '}
              ·{' '}
              <span className="text-foreground font-medium">
                {formatTimeInZone(singleStart, timezone)} – {formatTimeInZone(singleEnd, timezone)}
              </span>{' '}
              {timezoneShortLabel(timezone)}
            </div>
          )}

          {isSeries && (
            <div className="bg-muted/40 text-muted-foreground rounded-md border px-3 py-2 text-xs">
              Series total:{' '}
              <span className="text-foreground font-medium">
                {classes.length} {classes.length === 1 ? 'class' : 'classes'}
              </span>{' '}
              ·{' '}
              <span className={cn('font-medium', overBudget ? 'text-destructive' : 'text-foreground')}>
                {formatCredits(seriesCreditsTotal)} credits
              </span>
            </div>
          )}
        </form>

        <div className="mt-auto px-4 pb-3">
          <p
            className={cn(
              'text-center text-xs',
              overBudget || creditsRemaining <= 0 ? 'text-destructive font-medium' : 'text-muted-foreground'
            )}
          >
            Quota balance: {formatCredits(creditsRemaining)} / {classQuota} credits left
          </p>

          {/* Reference only, never an input: confirms what the mentor typed
              against their own clock, so a Gulf 5 PM class is visibly a
              6:30 PM IST commitment before it is booked. */}
          {singleStart && (
            <div className="text-muted-foreground mt-2 space-y-0.5 text-center text-xs">
              <p>
                Student time:{' '}
                <span className="text-foreground font-medium">
                  {formatTimeInZone(singleStart, timezone)} {timezoneShortLabel(timezone)}
                </span>
                {isSeries && effective.length > 1 && <span> · first of {effective.length}</span>}
              </p>
              <p>
                Mentor time:{' '}
                <span className="text-foreground font-medium">
                  {formatTimeInZone(singleStart, MENTOR_TIMEZONE)} {timezoneShortLabel(MENTOR_TIMEZONE)}
                </span>
              </p>
            </div>
          )}
        </div>

        {/* About no one field: right above Create, outside the scrolling form, so it is in view as it appears. */}
        {problem?.at === 'form' && (
          <div className="px-4 pb-3">
            <SchedulingError error={problem.error} />
          </div>
        )}

        <SheetFooter className="border-t p-4 sm:p-4">
          <Button type="button" variant="outline" onClick={() => handleOpenChange(false)} disabled={isSaving}>
            Cancel
          </Button>
          <Button type="submit" form="new-session-form" disabled={isSaving || overBudget || !hasTutor || !studentId}>
            {isSaving
              ? 'Creating…'
              : isSeries
                ? `Create ${classes.length} ${classes.length === 1 ? 'Class' : 'Classes'}`
                : 'Create Session'}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}
