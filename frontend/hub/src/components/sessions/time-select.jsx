import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';

/**
 * One dropdown of the HH / MM / duration trio in the scheduling sheet. An option carrying `disabled: true` is shown
 * but cannot be picked (a time that has already passed, lib/future-slots). `invalid` marks the dropdown as what an
 * error is about, `describedBy` naming that error.
 */
export function TimeSelect({ value, onValueChange, options, placeholder, ariaLabel, className, disabled, invalid, describedBy }) {
  return (
    <Select value={value} onValueChange={onValueChange} disabled={disabled}>
      <SelectTrigger
        aria-label={ariaLabel}
        aria-invalid={invalid || undefined}
        aria-describedby={invalid ? describedBy : undefined}
        size="sm"
        className={className}
      >
        <SelectValue placeholder={placeholder} />
      </SelectTrigger>
      <SelectContent position="popper">
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value} disabled={Boolean(o.disabled)}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}
