import { useEffect, useRef, useState } from 'react';
import { HistoryIcon, PlusIcon, Trash2Icon } from 'lucide-react';

import api from '@/lib/api';
import {
  CLASS_TYPES,
  CONVERSION,
  CONVERSION_NOTE,
  EARNINGS_API,
  RATE_LIMIT_HINT,
  conversionFloorProblem,
  earningsError,
  formatInr,
  globalRateReach,
  rateLabel,
  rateProblem,
  stampLabel,
  unitPhrase,
} from '@/lib/earnings';
import { RateChangeList, RateFieldError } from '@/components/earnings/parts';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { ErrorState } from '@/components/page/states';

const blankRates = () => Object.fromEntries(CLASS_TYPES.map((type) => [type.value, '']));
const trimAmount = (value) => (value === null || value === undefined ? '' : String(value).replace(/\.00$/, ''));
const typed = (value) => String(value ?? '').trim();
// A rate input's aria-describedby: its error when it has one, then the form's maximum-rate hint.
const describedBy = (message, errorId, hintId) => (message ? `${errorId} ${hintId}` : hintId);

/**
 * Focus the field an API refusal is shown under once the form is enabled again: it brings the field, and the
 * message, into view however far the sheet is scrolled.
 */
function useFocusRefused(refusal) {
  useEffect(() => {
    if (refusal?.target) document.getElementById(refusal.target)?.focus();
  }, [refusal]);
}

/** The rate history: every version, newest first, and who saved it, when and why. */
function History({ versions }) {
  if (!versions.length) return <p className="text-muted-foreground text-sm">No rates yet.</p>;
  return (
    <ul className="flex flex-col divide-y text-sm">
      {versions.map((version) => (
        <li key={version.id} className="py-2">
          <p className="font-medium">
            {CLASS_TYPES.find((type) => type.value === version.class_type)?.label}:{' '}
            {version.amount ? rateLabel(version.amount, version.unit) : 'back to the global rate'}
            {version.initial ? (
              <Badge variant="outline" className="ml-2">
                Initial pricing
              </Badge>
            ) : null}
          </p>
          <p className="text-muted-foreground text-xs">
            From {stampLabel(version.effective_from)} · saved {stampLabel(version.created_at)} by {version.created_by?.name}
            {version.reason ? ` · ${version.reason}` : ''}
          </p>
        </li>
      ))}
    </ul>
  );
}

/**
 * Start pricing, once: the global rate of every class type and of Demo
 * Conversion (required) and any tutors' own rates, all in effect from the
 * activation -- so they price every eligible class, and every Demo whose
 * student enrolled, since then. Confirmed explicitly: it cannot be undone.
 */
function InitialPricingForm({ data, onSaved }) {
  const [rates, setRates] = useState(blankRates);
  const [tutors, setTutors] = useState([]);
  const [reason, setReason] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  // Global rates left blank after a visit: required, so said so once the field is left.
  const [touched, setTouched] = useState({});
  // An API refusal of one field: `key` the field ('global.DEMO', 'tutor.0.DEMO', 'tutor.0', 'reason'), `target` the
  // element to focus. Any change clears it; a refusal of no field here shows above the button instead.
  const [refusal, setRefusal] = useState(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  useFocusRefused(refusal);

  // The API's rules, before sending: every global rate, and each tutor rate entered, within RATE_MAX (all are newly
  // set); the global Demo Conversion at least the global Demo; each tutor's pair as it resolves (their own rate, else
  // the global one) likewise -- a rate in a pair compared only once it passes its own checks.
  const problems = Object.fromEntries(CLASS_TYPES.map((type) => [type.value, rateProblem(rates[type.value])]));
  const globalRate = (type) => (problems[type] ? null : rates[type]);
  const floor = conversionFloorProblem(globalRate('DEMO'), globalRate(CONVERSION));
  const rows = tutors.map((row) => {
    const own = (type) => typed(row.rates[type]);
    const rowProblems = Object.fromEntries(
      CLASS_TYPES.map((type) => [type.value, rateProblem(row.rates[type.value], { required: false })])
    );
    const side = (type) => (own(type) ? (rowProblems[type] ? null : own(type)) : globalRate(type));
    return {
      problems: rowProblems,
      // A tutor with neither rate of their own pairs the global rates, checked above.
      floor: own('DEMO') || own(CONVERSION) ? conversionFloorProblem(side('DEMO'), side(CONVERSION)) : '',
    };
  });
  const invalid =
    Object.values(problems).some(Boolean) ||
    Boolean(floor) ||
    rows.some((row) => row.floor || Object.values(row.problems).some(Boolean));
  const ready = !invalid && tutors.every((row) => row.tutor) && confirmed;
  const taken = new Set(tutors.map((row) => row.tutor));

  const refused = (key) => (refusal?.key === key ? refusal.message : '');
  const globalMessage = (type) =>
    (typed(rates[type]) || touched[type] ? problems[type] : '') || (type === CONVERSION ? floor : '') || refused(`global.${type}`);
  const tutorMessage = (index, type) =>
    rows[index].problems[type] || (type === CONVERSION ? rows[index].floor : '') || refused(`tutor.${index}.${type}`);
  const edit = (apply) => {
    setRefusal(null);
    apply();
  };

  const save = async (event) => {
    event.preventDefault();
    setPending(true);
    setError('');
    setRefusal(null);
    // Only the tutors with a rate entered are sent: the API's `tutors.<n>` counts these, not the rows on the form.
    const sent = tutors
      .map((row, index) => ({
        index,
        tutor: row.tutor,
        rates: Object.fromEntries(Object.entries(row.rates).filter(([, value]) => value && value.trim())),
      }))
      .filter((row) => Object.keys(row.rates).length);
    try {
      const response = await api.post(`${EARNINGS_API}/rates/initial/`, {
        global: Object.fromEntries(CLASS_TYPES.map((type) => [type.value, rates[type.value].trim()])),
        tutors: sent.map(({ tutor, rates: own }) => ({ tutor, rates: own })),
        reason: reason.trim(),
        confirm: true,
      });
      onSaved(response.data);
    } catch (err) {
      const answer = earningsError(err, 'Could not start pricing.');
      const field = answer.field || '';
      const overall = /^global\.(\w+)$/.exec(field);
      const tutor = /^tutors\.(\d+)(?:\.rates\.(\w+))?$/.exec(field);
      const index = tutor ? sent[Number(tutor[1])]?.index : undefined;
      if (overall && overall[1] in problems) {
        setRefusal({ key: `global.${overall[1]}`, message: answer.message, target: `initial-${overall[1]}` });
      } else if (index !== undefined && (!tutor[2] || tutor[2] in problems)) {
        const key = tutor[2] ? `tutor.${index}.${tutor[2]}` : `tutor.${index}`;
        setRefusal({ key, message: answer.message, target: tutor[2] ? `initial-tutor-${index}-${tutor[2]}` : `initial-tutor-${index}` });
      } else if (field === 'reason') {
        setRefusal({ key: 'reason', message: answer.message, target: 'initial-reason' });
      } else {
        setError(answer.message);
      }
    } finally {
      setPending(false);
    }
  };

  return (
    <form onSubmit={save} className="grid gap-4" noValidate>
      <p className="bg-muted/50 rounded-lg px-3 py-2 text-sm">
        Eligible classes since the activation are counted and wait for rates. These initial rates price every one of
        them; nothing is priced or owed until pricing starts.
      </p>
      <fieldset className="grid gap-3 rounded-lg border p-3" disabled={pending}>
        <legend className="px-1 text-sm font-medium">Global rates (required)</legend>
        <p id="initial-rates-limit" className="text-muted-foreground text-xs">
          {RATE_LIMIT_HINT}
        </p>
        <p className="text-muted-foreground text-xs">Demo Conversion: {CONVERSION_NOTE} At least the Demo rate.</p>
        {CLASS_TYPES.map((type) => {
          const message = globalMessage(type.value);
          return (
            <div key={type.value} className="grid gap-1.5">
              <div className="flex items-center justify-between gap-3">
                <Label htmlFor={`initial-${type.value}`} required>
                  {type.label} · {unitPhrase(type.unit)}
                </Label>
                <Input
                  id={`initial-${type.value}`}
                  inputMode="decimal"
                  className="w-32"
                  placeholder="₹"
                  value={rates[type.value]}
                  onChange={(event) => {
                    const { value } = event.target;
                    edit(() => setRates((current) => ({ ...current, [type.value]: value })));
                  }}
                  onBlur={() => setTouched((current) => ({ ...current, [type.value]: true }))}
                  aria-invalid={message ? true : undefined}
                  aria-describedby={describedBy(message, `initial-${type.value}-error`, 'initial-rates-limit')}
                />
              </div>
              <RateFieldError id={`initial-${type.value}-error`} message={message} />
            </div>
          );
        })}
      </fieldset>
      <fieldset className="grid gap-3 rounded-lg border p-3" disabled={pending}>
        <legend className="px-1 text-sm font-medium">Tutor rates (optional)</legend>
        {tutors.map((row, index) => (
          <div key={index} className="grid gap-2 rounded-md border p-2">
            <div className="flex items-center gap-2">
              <Select
                value={row.tutor}
                onValueChange={(value) =>
                  edit(() => setTutors((current) => current.map((item, at) => (at === index ? { ...item, tutor: value } : item))))
                }
              >
                <SelectTrigger
                  id={`initial-tutor-${index}`}
                  aria-label="Tutor"
                  className="min-w-0 flex-1"
                  aria-invalid={refused(`tutor.${index}`) ? true : undefined}
                  aria-describedby={refused(`tutor.${index}`) ? `initial-tutor-${index}-error` : undefined}
                >
                  <SelectValue placeholder="Choose a tutor" />
                </SelectTrigger>
                <SelectContent>
                  {data.tutors
                    .filter((tutor) => tutor.active && (!taken.has(tutor.id) || tutor.id === row.tutor))
                    .map((tutor) => (
                      <SelectItem key={tutor.id} value={tutor.id}>
                        {tutor.name}
                      </SelectItem>
                    ))}
                </SelectContent>
              </Select>
              <Button
                type="button"
                variant="ghost"
                size="icon"
                aria-label="Remove this tutor rate"
                onClick={() => edit(() => setTutors((current) => current.filter((_, at) => at !== index)))}
              >
                <Trash2Icon />
              </Button>
            </div>
            <RateFieldError id={`initial-tutor-${index}-error`} message={refused(`tutor.${index}`)} />
            <div className="grid items-start gap-2 sm:grid-cols-2">
              {CLASS_TYPES.map((type) => {
                const id = `initial-tutor-${index}-${type.value}`;
                const message = tutorMessage(index, type.value);
                return (
                  <div key={type.value} className="grid gap-1">
                    <Input
                      id={id}
                      aria-label={`${type.label} tutor rate`}
                      inputMode="decimal"
                      placeholder={`${type.label}${type.unit === 'HOUR' ? ' / h' : ''}`}
                      title={`${type.label} · ${unitPhrase(type.unit)}`}
                      value={row.rates[type.value] || ''}
                      onChange={(event) => {
                        const { value } = event.target;
                        edit(() =>
                          setTutors((current) =>
                            current.map((item, at) => (at === index ? { ...item, rates: { ...item.rates, [type.value]: value } } : item))
                          )
                        );
                      }}
                      aria-invalid={message ? true : undefined}
                      aria-describedby={describedBy(message, `${id}-error`, 'initial-rates-limit')}
                    />
                    <RateFieldError id={`${id}-error`} message={message} />
                  </div>
                );
              })}
            </div>
          </div>
        ))}
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="self-start"
          onClick={() => edit(() => setTutors((current) => [...current, { tutor: '', rates: {} }]))}
        >
          <PlusIcon />
          Add tutor rate
        </Button>
        <p className="text-muted-foreground text-xs">Leave a class type blank to use the global rate.</p>
      </fieldset>
      <div className="grid gap-2">
        <Label htmlFor="initial-reason">Reason (optional)</Label>
        <Textarea
          id="initial-reason"
          rows={2}
          maxLength={500}
          value={reason}
          onChange={(event) => {
            const { value } = event.target;
            edit(() => setReason(value));
          }}
          aria-invalid={refused('reason') ? true : undefined}
          aria-describedby={refused('reason') ? 'initial-reason-error' : undefined}
        />
        <RateFieldError id="initial-reason-error" message={refused('reason')} />
      </div>
      <label className="flex items-start gap-2 text-sm">
        <input type="checkbox" className="accent-primary mt-0.5 size-4" checked={confirmed} onChange={(event) => setConfirmed(event.target.checked)} />
        Pricing starts once and cannot be undone. Changes after this apply only to classes ending after they are saved.
      </label>
      {error ? <p className="text-destructive text-sm">{error}</p> : null}
      <Button type="submit" disabled={!ready || pending}>
        {pending ? 'Starting…' : 'Start pricing'}
      </Button>
    </form>
  );
}

// Under a changed global rate in its review: who the change reaches among the current tutors.
const reachNote = ({ global, own }) =>
  `${global} ${global === 1 ? 'tutor uses' : 'tutors use'} the global rate · ${own} ${own === 1 ? 'keeps' : 'keep'} their own rate`;

/**
 * A change of the global rates, from now on, with its reason; only the rates
 * that differ become new versions. A rate with no version yet (Demo
 * Conversion, where pricing started before it existed) may stay blank.
 * Nothing is sent from the form: Review changes shows each changed rate, old
 * → new, and who it reaches, and only Confirm new rates saves. `onPending`
 * hears when a save is under way, for the sheet to stay open meanwhile.
 */
function GlobalRatesForm({ data, onSaved, onPending }) {
  const current = Object.fromEntries(data.rates.map((row) => [row.class_type, trimAmount(row.amount)]));
  const [rates, setRates] = useState(current);
  const [reason, setReason] = useState('');
  // A rate cleared and left: one in effect cannot be removed, so said so once the field is left.
  const [touched, setTouched] = useState({});
  // An API refusal of one field: `key` the field ('rates.DEMO_CONVERSION', 'reason'), `target` the element to focus.
  // Any change clears it; a refusal of no field here shows on the review instead.
  const [refusal, setRefusal] = useState(null);
  const [error, setError] = useState('');
  const [pending, setPending] = useState(false);
  // 'form', or 'review': the changes as they would be saved, before anything is sent.
  const [step, setStep] = useState('form');
  const reviewPanel = useRef(null);
  const reviewButton = useRef(null);
  // Back from the review gives the focus to Review changes; a refusal of a field gives it to that field instead.
  const returning = useRef(false);
  // A save under way: a second Confirm sends nothing, however quickly it comes.
  const sending = useRef(false);
  useFocusRefused(refusal);
  useEffect(() => {
    if (step === 'review') {
      // The review from its heading, however far down the sheet Review changes was.
      reviewPanel.current?.scrollIntoView?.({ block: 'start' });
    } else if (returning.current) {
      returning.current = false;
      reviewButton.current?.focus();
    }
  }, [step]);

  // The API's rules, before sending. A rate with no version yet (Demo Conversion) may stay blank; one in effect may not.
  // A rate changed is held to RATE_MAX; the rate in effect, left as it is, is not (it may predate the limit).
  const problems = Object.fromEntries(
    data.rates.map((row) => [
      row.class_type,
      rateProblem(rates[row.class_type], { required: Boolean(current[row.class_type]), current: current[row.class_type] }),
    ])
  );
  const changes = Object.fromEntries(
    Object.entries(rates).filter(([type, value]) => typed(value) && !problems[type] && Number(value) !== Number(current[type]))
  );
  // A change of Demo or Demo Conversion keeps the Demo Conversion at least the Demo -- the global pair, and each
  // current tutor's pair with a rate of their own in it (the API checks those too, and names the tutor).
  let floor = '';
  if ('DEMO' in changes || CONVERSION in changes) {
    const after = (type) => (type in changes ? changes[type] : current[type]);
    floor = conversionFloorProblem(after('DEMO'), after(CONVERSION));
    for (const tutor of data.tutors || []) {
      if (floor || !tutor.active || !tutor.own_rates?.length) continue;
      const own = Object.fromEntries(tutor.own_rates.map((rate) => [rate.class_type, rate.amount]));
      floor = conversionFloorProblem(own.DEMO ?? after('DEMO'), own[CONVERSION] ?? after(CONVERSION), tutor.name);
    }
  }
  const invalid = Object.values(problems).some(Boolean) || Boolean(floor);
  const ready = Object.keys(changes).length > 0 && !invalid && reason.trim();

  const refused = (key) => (refusal?.key === key ? refusal.message : '');
  const messageFor = (type) =>
    (typed(rates[type]) || touched[type] ? problems[type] : '') || (type === CONVERSION ? floor : '') || refused(`rates.${type}`);
  const edit = (apply) => {
    setRefusal(null);
    apply();
  };

  // Review changes -- or Enter in a field -- opens the review; it sends nothing.
  const review = (event) => {
    event.preventDefault();
    if (!ready || pending) return;
    setError('');
    setStep('review');
  };

  const back = () => {
    returning.current = true;
    setError('');
    setStep('form');
  };

  const confirm = async () => {
    if (sending.current) return;
    sending.current = true;
    setPending(true);
    onPending?.(true);
    setError('');
    setRefusal(null);
    try {
      const response = await api.post(`${EARNINGS_API}/rates/`, { rates: changes, reason: reason.trim() });
      setReason('');
      setStep('form');
      onSaved(response.data);
    } catch (err) {
      const answer = earningsError(err, 'Could not save the rates.');
      const type = /^rates\.(\w+)$/.exec(answer.field || '')?.[1];
      // A refusal of a field goes back to the form, under that field and focused; any other stays on the review.
      if (type && type in problems) {
        setStep('form');
        setRefusal({ key: answer.field, message: answer.message, target: `global-${type}` });
      } else if (answer.field === 'reason') {
        setStep('form');
        setRefusal({ key: 'reason', message: answer.message, target: 'global-reason' });
      } else {
        setError(answer.message);
      }
    } finally {
      sending.current = false;
      setPending(false);
      onPending?.(false);
    }
  };

  if (step === 'review') {
    const count = Object.keys(changes).length;
    const rows = data.rates
      .filter((row) => row.class_type in changes)
      .map((row) => ({
        classType: row.class_type,
        unit: row.unit,
        before: { amount: current[row.class_type] },
        after: { amount: changes[row.class_type] },
        note: reachNote(globalRateReach(data.tutors, row.class_type)),
      }));
    return (
      <section ref={reviewPanel} aria-labelledby="global-review-title" className="grid scroll-mt-4 gap-4">
        <h3 id="global-review-title" className="font-semibold">
          Change {count} global {count === 1 ? 'rate' : 'rates'}?
        </h3>
        <p className="bg-muted/50 rounded-lg px-3 py-2 text-sm">
          <strong>These changes affect every tutor using the global rate</strong>, for classes that end (and, for Demo
          Conversion, students who enroll) after you confirm. Tutors with their own rate for a class type keep it.
        </p>
        <RateChangeList changes={rows} />
        <dl className="grid grid-cols-[4.5rem_minmax(0,1fr)] gap-x-2 rounded-lg border px-3 py-2.5 text-sm">
          <dt className="text-muted-foreground">Reason</dt>
          <dd className="break-words whitespace-pre-line">{reason.trim()}</dd>
        </dl>
        <p className="text-muted-foreground text-xs">
          Classes and conversions already earned keep their rate. Every rate version is kept in the rate history; none
          is edited.
        </p>
        {error ? (
          <p role="alert" className="text-destructive text-sm">
            {error}
          </p>
        ) : null}
        <div className="grid grid-cols-2 gap-2">
          {/* Back is focused, and Confirm deaf to the second click of a double-click: what opened the review never saves. */}
          <Button key="back" type="button" variant="outline" onClick={back} disabled={pending} autoFocus>
            Back
          </Button>
          <Button key="confirm" type="button" onClick={(event) => event.detail < 2 && confirm()} disabled={pending}>
            {pending ? 'Saving…' : 'Confirm new rates'}
          </Button>
        </div>
      </section>
    );
  }

  return (
    <form onSubmit={review} className="grid gap-4" noValidate>
      <fieldset className="grid gap-3 rounded-lg border p-3" disabled={pending}>
        <legend className="px-1 text-sm font-medium">Global rates</legend>
        <p id="global-rates-limit" className="text-muted-foreground text-xs">
          {RATE_LIMIT_HINT}
        </p>
        {data.rates.map((row) => {
          const type = CLASS_TYPES.find((item) => item.value === row.class_type);
          const message = messageFor(row.class_type);
          return (
            <div key={row.class_type} className="grid gap-1.5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0 flex-1">
                  <Label htmlFor={`global-${row.class_type}`}>
                    {type?.label} <span className="text-muted-foreground font-normal">· {unitPhrase(row.unit)}</span>
                  </Label>
                  <p className="text-muted-foreground text-xs">
                    {row.amount ? `Now ${rateLabel(row.amount, row.unit)}` : 'Not set yet: nothing is paid for it until it is'}
                  </p>
                  {row.class_type === CONVERSION ? (
                    <p className="text-muted-foreground text-xs">{CONVERSION_NOTE} At least the Demo rate.</p>
                  ) : null}
                </div>
                <Input
                  id={`global-${row.class_type}`}
                  inputMode="decimal"
                  className="w-32"
                  value={rates[row.class_type] ?? ''}
                  onChange={(event) => {
                    const { value } = event.target;
                    edit(() => setRates((before) => ({ ...before, [row.class_type]: value })));
                  }}
                  onBlur={() => setTouched((before) => ({ ...before, [row.class_type]: true }))}
                  aria-invalid={message ? true : undefined}
                  aria-describedby={describedBy(message, `global-${row.class_type}-error`, 'global-rates-limit')}
                />
              </div>
              <RateFieldError id={`global-${row.class_type}-error`} message={message} />
            </div>
          );
        })}
      </fieldset>
      <div className="grid gap-2">
        <Label htmlFor="global-reason" required>
          Reason
        </Label>
        <Textarea
          id="global-reason"
          rows={2}
          maxLength={500}
          value={reason}
          onChange={(event) => {
            const { value } = event.target;
            edit(() => setReason(value));
          }}
          aria-invalid={refused('reason') ? true : undefined}
          aria-describedby={refused('reason') ? 'global-reason-error' : undefined}
        />
        <RateFieldError id="global-reason-error" message={refused('reason')} />
      </div>
      <p className="bg-muted/50 rounded-lg px-3 py-2 text-sm">
        <strong>Takes effect when saved</strong>, for classes ending (and, for Demo Conversion, students enrolling) from
        then on, for every tutor on the global rate. Classes and conversions already earned keep their rate; tutors with
        their own rate are not affected.
      </p>
      <Button ref={reviewButton} type="submit" disabled={!ready || pending}>
        Review changes
      </Button>
    </form>
  );
}

/**
 * The global rates, for administrators (GET /api/earnings/rates/): before
 * pricing starts, the initial rates; after, a change of the global rates and
 * the whole history. `canManage` (accounts.manage_tutor_rates) offers the
 * forms; `onSaved` reloads the page behind.
 */
export function RatesSheet({ open, onOpenChange, canManage, onSaved }) {
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState(null);
  const [reloadKey, setReloadKey] = useState(0);
  // A read under way: Try again turns and waits for it.
  const [loading, setLoading] = useState(false);
  // A change of the global rates being saved: the sheet stays open until it is.
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return undefined;
    let active = true;
    setLoading(true);
    api
      .get(`${EARNINGS_API}/rates/`)
      .then((response) => {
        if (!active) return;
        setData(response.data);
        setFailure(null);
      })
      .catch((err) => {
        if (active) setFailure(earningsError(err, 'Could not load the rates.'));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [open, reloadKey]);

  const saved = (answer) => {
    setData(answer);
    onSaved?.();
  };

  let body;
  if (failure && !data) {
    body = <ErrorState message={failure.message} onRetry={() => setReloadKey((key) => key + 1)} pending={loading} />;
  } else if (!data) {
    body = <Skeleton className="h-64 w-full rounded-xl" />;
  } else if (!data.activated_at) {
    body = <p className="text-muted-foreground text-sm">Tutor Earnings is not activated, so there is nothing to price yet.</p>;
  } else if (!data.pricing) {
    body = canManage ? (
      <InitialPricingForm data={data} onSaved={saved} />
    ) : (
      <p className="text-muted-foreground text-sm">Pricing has not started yet.</p>
    );
  } else {
    body = (
      <div className="grid gap-6">
        <p className="text-muted-foreground text-sm">
          Pricing started {stampLabel(data.pricing.started_at)} by {data.pricing.started_by?.name}. Global rates now:{' '}
          {data.rates.map((row) => `${CLASS_TYPES.find((type) => type.value === row.class_type)?.label} ${formatInr(row.amount)}`).join(' · ')}.
        </p>
        {canManage ? <GlobalRatesForm key={data.history.length} data={data} onSaved={saved} onPending={setSaving} /> : null}
        <section className="grid gap-2">
          <h3 className="flex items-center gap-2 text-sm font-semibold">
            <HistoryIcon className="size-4" aria-hidden="true" />
            Rate history
          </h3>
          <History versions={data.history} />
        </section>
      </div>
    );
  }

  return (
    <Sheet open={open} onOpenChange={(next) => (next || !saving) && onOpenChange(next)}>
      <SheetContent className="w-full overflow-y-auto sm:max-w-lg">
        <SheetHeader>
          <SheetTitle>{data && !data.pricing ? 'Start pricing Tutor Earnings' : 'Global rates'}</SheetTitle>
          <SheetDescription>
            In Indian rupees. Every rate version is kept as history; none is ever edited.
          </SheetDescription>
        </SheetHeader>
        <div className="px-4 pb-6">{body}</div>
      </SheetContent>
    </Sheet>
  );
}
