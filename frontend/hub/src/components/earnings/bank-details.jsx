import { useEffect, useState } from 'react';
import { HistoryIcon, LandmarkIcon } from 'lucide-react';

import api from '@/lib/api';
import { earningsError, stampLabel } from '@/lib/earnings';
import { BANK_FIELDS, NO_BANK_DETAILS, accountLabel, bankDetailsUrl, bankProblems, bankValues, hasBankDetails } from '@/lib/tutor-payments';
import { useOnOpen } from '@/hooks/use-on-open';
import { FormDialog } from '@/components/form-dialog';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Skeleton } from '@/components/ui/skeleton';
import { Panel } from '@/components/dashboard/dashboard-primitives';
import { ErrorState } from '@/components/page/states';
import { RateFieldError } from '@/components/earnings/parts';
import { cn } from '@/lib/utils';

/**
 * Where a tutor is paid -- the bank holder, the bank, its IFSC and the account
 * number, each optional -- for administrators and Finance (backend
 * earnings.bank_details), who alone read and correct them. Every change keeps
 * who made it and each value before and after.
 */

/** The four bank inputs, for the edit dialog and Team's new-tutor form alike. `errors` names the refused ones. */
export function BankFields({ idPrefix, values, onChange, errors = {}, disabled }) {
  return (
    <div className="grid gap-4 sm:grid-cols-2">
      {BANK_FIELDS.map((field) => {
        const id = `${idPrefix}-${field.name}`;
        const error = errors[field.name];
        return (
          <div key={field.name} className="grid content-start gap-2">
            <Label htmlFor={id}>{field.label}</Label>
            <Input
              id={id}
              value={values[field.name]}
              onChange={(event) => onChange(field.name, event.target.value)}
              maxLength={field.maxLength}
              autoComplete="off"
              spellCheck={false}
              disabled={disabled}
              className={field.code ? 'font-mono' : undefined}
              aria-invalid={error ? true : undefined}
              aria-describedby={error ? `${id}-error` : undefined}
            />
            {field.hint ? <p className="text-muted-foreground text-xs">{field.hint}</p> : null}
            <RateFieldError id={`${id}-error`} message={error} />
          </div>
        );
      })}
    </div>
  );
}

/** The four values on file, "Not given" where there is none. */
export function BankDetailsList({ bank, className }) {
  return (
    <dl className={cn('grid grid-cols-[8.5rem_minmax(0,1fr)] gap-y-2 text-sm', className)}>
      {BANK_FIELDS.map((field) => (
        <div key={field.name} className="contents">
          <dt className="text-muted-foreground">{field.label}</dt>
          <dd className={cn('break-words', bank[field.name] ? field.code && 'font-mono' : 'text-muted-foreground')}>
            {bank[field.name] || 'Not given'}
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** Each bank field a change touched, before and after: `changes` as the API keeps them. */
function BankChanges({ changes }) {
  return (
    <ul className="grid gap-0.5 text-xs">
      {BANK_FIELDS.filter((field) => changes?.[field.name]).map((field) => (
        <li key={field.name} className="break-words">
          {field.label}: <span className="text-muted-foreground line-through">{changes[field.name].old || 'Not given'}</span>{' '}
          <span aria-hidden="true">→</span>
          <span className="sr-only">changed to</span> <span className="font-medium">{changes[field.name].new || 'Removed'}</span>
        </li>
      ))}
    </ul>
  );
}

/**
 * Correct `tutor`'s bank details (PUT /api/earnings/tutors/<id>/bank-details/),
 * `bank` as they were read. When someone else has changed them since, the API
 * refuses: the form then shows theirs, to correct again. `onSaved(bank)` gets
 * them as saved.
 */
export function BankDetailsDialog({ tutor, bank, open, onOpenChange, onSaved }) {
  // What the edit is made from: the details as last read.
  const [base, setBase] = useState(bank);
  const [values, setValues] = useState(() => ({ ...NO_BANK_DETAILS, ...bankValues(bank) }));
  const [errors, setErrors] = useState({});
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  const startFrom = (details) => {
    setBase(details);
    setValues(bankValues(details));
    setErrors({});
  };
  useOnOpen(open, () => {
    startFrom(bank);
    setError('');
  });

  const given = bankValues(values);
  const stored = bankValues(base);
  const changed = BANK_FIELDS.some((field) => given[field.name] !== stored[field.name]);

  const save = async (event) => {
    event.preventDefault();
    const problems = bankProblems(values);
    setErrors(problems);
    setError('');
    if (Object.keys(problems).length || !changed) return;
    setPending(true);
    try {
      const response = await api.put(bankDetailsUrl(tutor.id), { ...given, seen: base?.updated_at ?? null });
      onOpenChange(false);
      onSaved?.(response.data);
    } catch (err) {
      const refused = earningsError(err, 'Could not save the bank details.');
      if (refused.code === 'BANK_DETAILS_CHANGED') {
        try {
          startFrom((await api.get(bankDetailsUrl(tutor.id))).data);
          setError(`${refused.message} The latest are shown above; make your correction again.`);
        } catch {
          setError(refused.message);
        }
      } else if (refused.field in given) setErrors({ [refused.field]: refused.message });
      else setError(refused.message);
    } finally {
      setPending(false);
    }
  };

  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => !pending && onOpenChange(next)}
      title={`Bank details of ${tutor.name}`}
      description="Each is optional. The change is kept in the history with your name, and the values before and after."
      error={error}
      formId="bank-details-form"
      confirmLabel="Save bank details"
      confirmDisabled={!changed}
      pending={pending}
      size="lg"
    >
      <form id="bank-details-form" onSubmit={save} noValidate>
        <BankFields
          idPrefix="bank-details"
          values={values}
          onChange={(field, value) => setValues((current) => ({ ...current, [field]: value }))}
          errors={errors}
          disabled={pending}
        />
      </form>
    </FormDialog>
  );
}

/**
 * `tutor`'s bank details on their own card, with Edit and their changes. Read
 * again whenever `refreshKey` changes; `onSaved(bank)` hears of a correction.
 */
export function BankDetailsCard({ tutor, refreshKey = 0, onSaved, className }) {
  const [bank, setBank] = useState(null);
  const [failure, setFailure] = useState(null);
  const [loading, setLoading] = useState(false);
  const [retryKey, setRetryKey] = useState(0);
  const [editing, setEditing] = useState(false);
  const [showHistory, setShowHistory] = useState(false);

  useEffect(() => {
    let active = true;
    setLoading(true);
    api
      .get(bankDetailsUrl(tutor.id))
      .then((response) => {
        if (!active) return;
        setBank(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, 'Could not load the bank details.'));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [tutor.id, refreshKey, retryKey]);

  // One tutor's details are never shown under another's name while theirs load.
  const shown = bank?.tutor?.id === tutor.id ? bank : null;
  const history = shown?.history || [];

  return (
    <Panel
      icon={LandmarkIcon}
      title="Bank details"
      subtitle="Where the tutor is paid. Seen by Admin and Finance only."
      className={className}
      action={
        shown ? (
          <Button size="sm" variant="outline" onClick={() => setEditing(true)}>
            {hasBankDetails(shown) ? 'Edit' : 'Add'}
          </Button>
        ) : null
      }
    >
      {failure ? <ErrorState message={failure.message} onRetry={() => setRetryKey((key) => key + 1)} pending={loading} className="mb-3" /> : null}
      {!shown && !failure ? <Skeleton className="h-28 w-full rounded-lg" /> : null}
      {shown ? (
        <>
          <BankDetailsList bank={shown} />
          {history.length ? (
            <div className="mt-auto pt-3">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="-mx-2 px-2"
                aria-expanded={showHistory}
                onClick={() => setShowHistory((value) => !value)}
              >
                <HistoryIcon className="text-muted-foreground" aria-hidden="true" />
                Change history ({history.length})
              </Button>
              {showHistory ? (
                <ol aria-label="Bank details changes" className="mt-2 flex max-h-64 flex-col divide-y overflow-y-auto text-sm">
                  {history.map((change) => (
                    <li key={change.id} className="grid gap-1 py-2">
                      <p>
                        <span className="font-medium">{accountLabel(change.changed_by)}</span>{' '}
                        <span className="text-muted-foreground text-xs">{stampLabel(change.changed_at)}</span>
                      </p>
                      <BankChanges changes={change.changes} />
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="text-muted-foreground mt-1 text-xs">
                  Last changed by {accountLabel(shown.updated_by)}, {stampLabel(shown.updated_at)}
                </p>
              )}
            </div>
          ) : null}
          <BankDetailsDialog
            tutor={tutor}
            bank={shown}
            open={editing}
            onOpenChange={setEditing}
            onSaved={(saved) => {
              setBank(saved);
              onSaved?.(saved);
            }}
          />
        </>
      ) : null}
    </Panel>
  );
}
