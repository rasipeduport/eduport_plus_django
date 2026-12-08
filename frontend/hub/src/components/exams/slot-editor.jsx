import { useState } from 'react';
import { format } from 'date-fns';
import { ChevronDownIcon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { ButtonGroup } from '@/components/ui/button-group';
import { Calendar } from '@/components/ui/calendar';
import { Label } from '@/components/ui/label';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { TimeSelect } from '@/components/sessions/time-select';
import { futureCalendarRange, futureSlotOptions, keepFuture, slotHasPassed } from '@/lib/future-slots';
import { invalidParts } from '@/lib/scheduling-errors';
import { timezoneShortLabel, utcToZonedWallTime } from '@/lib/timezone';

// Date / time / duration controls for one exam slot -- the same trio the New
// Session sheet uses for a class, so an exam is scheduled the way a class is.
const HOURS = Array.from({ length: 12 }, (_, i) => i + 1);
const MINUTES = Array.from({ length: 12 }, (_, i) => (i * 5).toString().padStart(2, '0'));
export const DURATIONS = [0.5, 1, 1.5, 2];

const HOUR_OPTIONS = HOURS.map((h) => ({ value: String(h), label: String(h) }));
/** The 5-minute grid every scheduling form offers. */
export const MINUTE_OPTIONS = MINUTES.map((m) => ({ value: m, label: m }));

export const emptySlot = () => ({ date: undefined, hour: '', minute: '', meridiem: '', duration: 1 });

function to24Hour(hour12, meridiem) {
  if (meridiem === 'AM') return hour12 === 12 ? 0 : hour12;
  return hour12 === 12 ? 12 : hour12 + 12;
}

function toLocalDateString(d) {
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** A completed slot as the student's wall clock reads it. Null while incomplete. */
export function wallTimeFor(slot) {
  if (!slot.date || slot.hour === '' || slot.minute === '' || slot.meridiem === '') return null;
  const hour24 = to24Hour(Number(slot.hour), slot.meridiem);
  return { date: toLocalDateString(slot.date), time: `${String(hour24).padStart(2, '0')}:${slot.minute}` };
}

/** The slot an existing exam occupies, read back in `zone` (for rescheduling). */
export function slotFromExam(exam, zone) {
  const wall = utcToZonedWallTime(exam.start_time, zone);
  const [y, m, d] = wall.date.split('-').map(Number);
  const [hour24, minute] = wall.time.split(':').map(Number);
  const meridiem = hour24 >= 12 ? 'PM' : 'AM';
  const hour12 = hour24 % 12 === 0 ? 12 : hour24 % 12;
  const minutes = Math.round(minute / 5) * 5;
  const hours = (new Date(exam.end_time) - new Date(exam.start_time)) / 3600000;
  return {
    date: new Date(y, m - 1, d),
    hour: String(hour12),
    minute: String(minutes >= 60 ? 55 : minutes).padStart(2, '0'),
    meridiem,
    duration: DURATIONS.includes(hours) ? hours : 1,
  };
}

// `minuteOptions` defaults to the 5-minute grid; a caller editing an existing
// slot may pass a list that also carries that slot's exact minute.
//
// `futureOnly` (opt-in; the session Reschedule and make-up pickers set it,
// exams do not) offers only a start strictly later than `now`, judged in
// `zone` -- the student's zone (lib/future-slots): days before today there
// are disabled, and on today the hours, minutes and AM/PM that have already
// passed; any change that would still leave a past time selected (a day
// picked after its time, a half of the day switched) clears the part that
// has passed. Only the clock moving on can make a picked time pass, which
// the slot then says.
//
// `invalid` (opt-in, the session forms only) marks the parts an error about
// this slot points at -- the missing ones, or else all of them
// (lib/scheduling-errors invalidParts) -- `describedBy` naming that error.
export function SlotEditor({
  slot,
  onChange,
  disabled = false,
  minuteOptions = MINUTE_OPTIONS,
  futureOnly = false,
  zone,
  now,
  invalid = false,
  describedBy,
}) {
  const [calendarOpen, setCalendarOpen] = useState(false);
  const flagged = invalid ? invalidParts(slot) : () => false;
  const errorProps = (part) => (flagged(part) ? { 'aria-invalid': true, 'aria-describedby': describedBy } : {});
  const set = (key, value) => {
    const next = { ...slot, [key]: value };
    onChange(futureOnly ? keepFuture(next, zone, now, minuteOptions) : next);
  };

  const range = futureOnly ? futureCalendarRange(zone, now) : null;
  const calendarLimits = range ? { disabled: { before: range.first }, startMonth: range.first, endMonth: range.last, today: range.first } : {};
  const offer = futureOnly
    ? futureSlotOptions(slot, zone, now, { hours: HOUR_OPTIONS, minutes: minuteOptions })
    : { hours: HOUR_OPTIONS, minutes: minuteOptions, amDisabled: false, pmDisabled: false };
  const passed = futureOnly && !invalid && slotHasPassed(slot, zone, now);  // an error shown for it says it once

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="flex flex-col gap-1.5">
          <span className="text-muted-foreground text-xs">Date</span>
          <Popover modal open={calendarOpen} onOpenChange={setCalendarOpen}>
            <PopoverTrigger asChild>
              <Button type="button" variant="outline" className="w-48 justify-between font-normal dark:aria-invalid:border-destructive" disabled={disabled} {...errorProps('date')}>
                <span className="truncate">{slot.date ? format(slot.date, 'PPP') : 'Select date'}</span>
                <ChevronDownIcon className="shrink-0" />
              </Button>
            </PopoverTrigger>
            <PopoverContent className="w-auto overflow-hidden p-0" align="start">
              <Calendar
                mode="single"
                selected={slot.date}
                captionLayout="dropdown"
                defaultMonth={slot.date}
                {...calendarLimits}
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
            <TimeSelect ariaLabel="Hour" value={slot.hour} onValueChange={(v) => set('hour', v)} options={offer.hours} placeholder="HH" className="w-20" disabled={disabled} invalid={flagged('hour')} describedBy={describedBy} />
            <span className="text-muted-foreground">:</span>
            <TimeSelect ariaLabel="Minute" value={slot.minute} onValueChange={(v) => set('minute', v)} options={offer.minutes} placeholder="MM" className="w-20" disabled={disabled} invalid={flagged('minute')} describedBy={describedBy} />
            <ButtonGroup className="ml-1">
              <Button type="button" size="sm" variant={slot.meridiem === 'AM' ? 'default' : 'outline'} onClick={() => set('meridiem', 'AM')} disabled={disabled || offer.amDisabled} className="dark:aria-invalid:border-destructive" {...errorProps('meridiem')}>
                AM
              </Button>
              <Button type="button" size="sm" variant={slot.meridiem === 'PM' ? 'default' : 'outline'} onClick={() => set('meridiem', 'PM')} disabled={disabled || offer.pmDisabled} className="dark:aria-invalid:border-destructive" {...errorProps('meridiem')}>
                PM
              </Button>
            </ButtonGroup>
          </div>
        </div>
      </div>

      {passed && (
        <p className="text-destructive m-0 text-xs" data-testid="slot-passed">
          This time has already passed in {timezoneShortLabel(zone)}. Choose a later date or time.
        </p>
      )}

      <div className="flex flex-col gap-2">
        <Label>Duration</Label>
        <ButtonGroup>
          {DURATIONS.map((d) => (
            <Button key={d} type="button" size="sm" variant={slot.duration === d ? 'default' : 'outline'} onClick={() => set('duration', d)} disabled={disabled}>
              {d === 1 ? '1 hour' : `${d} hours`}
            </Button>
          ))}
        </ButtonGroup>
      </div>
    </div>
  );
}
