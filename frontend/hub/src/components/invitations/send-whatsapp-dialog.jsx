import { useEffect, useId, useState } from 'react';
import { CircleAlertIcon, CircleCheckIcon, InfoIcon, TriangleAlertIcon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import api from '@/lib/api';
import { cn } from '@/lib/utils';
import { WhatsAppIcon } from './whatsapp-icon';

const errorMessage = (err, fallback) => err.response?.data?.message || err.response?.data?.detail || fallback;

const TONES = {
  success: { box: 'border-success/30 bg-success/5', icon: CircleCheckIcon, iconClass: 'text-success' },
  info: { box: 'border-info/20 bg-info/5', icon: InfoIcon, iconClass: 'text-info' },
  warning: { box: 'border-warning/30 bg-warning/5', icon: TriangleAlertIcon, iconClass: 'text-warning' },
  error: { box: 'border-destructive/30 bg-destructive/5', icon: CircleAlertIcon, iconClass: 'text-destructive' },
};
// How each send outcome (backend invitations.whatsapp.SendReport) reads.
const OUTCOME_TONES = { SENT: 'success', RETRYING: 'info', BLOCKED: 'info', BUSY: 'info', CANCELLED: 'warning' };

function Notice({ tone, children, role = 'status' }) {
  const shown = TONES[tone];
  return (
    <div role={role} className={cn(shown.box, 'flex gap-3 rounded-lg border p-3 text-sm')}>
      <shown.icon className={cn(shown.iconClass, 'mt-0.5 size-4 shrink-0')} aria-hidden="true" />
      <p className="min-w-0 break-words">{children}</p>
    </div>
  );
}

/**
 * Send WhatsApp / Resend Invitation (`mode`, 'send' or 'resend'): the Learn
 * login details on WhatsApp (backend invitations.whatsapp). Mounted only while
 * open. Kept to the student, the number it goes to and the message as it will
 * read (the server's preview, password masked), with a notice only when
 * something stops the send -- sending switched off, a number not allowed -- or
 * when the same details would go again. It sends on confirmation against the
 * previewed template version (not shown), so a template changed meanwhile is
 * refused, and says how the send went. Login details already sent (or maybe
 * sent) go again only from here, after that warning. The password is never
 * read or shown: the server fills it in as it hands the message to WhatsApp.
 * `onChanged` reads the list again after a send.
 */
export function SendWhatsAppDialog({ invitation, mode, onClose, onChanged }) {
  const [preview, setPreview] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [sendError, setSendError] = useState('');
  const [result, setResult] = useState(null);
  const [pending, setPending] = useState(false);
  const previewHeading = useId();

  useEffect(() => {
    let current = true;
    api.get(`/api/invitations/${invitation.id}/whatsapp/`).then(
      (response) => current && setPreview(response.data),
      (err) => current && setLoadError(errorMessage(err, 'Could not load the WhatsApp message.'))
    );
    return () => {
      current = false;
    };
  }, [invitation.id]);

  const duplicate = preview?.duplicate;
  const blocked = Boolean(preview?.problem) || duplicate?.code === 'ALREADY_QUEUED';
  // Login details already sent go again only once this warning was shown.
  const resend = Boolean(duplicate);

  const send = async () => {
    setPending(true);
    setSendError('');
    try {
      const response = await api.post(`/api/invitations/${invitation.id}/whatsapp/`, {
        resend,
        template_version: preview.template?.version ?? null,
      });
      setResult(response.data);
    } catch (err) {
      setSendError(errorMessage(err, 'Could not send the WhatsApp message.'));
    } finally {
      setPending(false);
      onChanged?.();
    }
  };

  const title = mode === 'resend' ? 'Resend Invitation' : 'Send WhatsApp';
  return (
    <Dialog
      open
      onOpenChange={(next) => {
        if (!next && !pending) onClose();
      }}
    >
      {/* A column whose message preview takes the room left, so Cancel and Send stay in view on a short screen. */}
      <DialogContent className="flex flex-col sm:max-w-lg">
        <DialogHeader className="text-left">
          <DialogTitle className="flex items-center gap-2">
            <WhatsAppIcon className="text-success size-5" />
            {title}
          </DialogTitle>
          <DialogDescription className="break-words">
            {[invitation.student_name, invitation.student_code].filter(Boolean).join(' · ')}
          </DialogDescription>
        </DialogHeader>

        {!preview && !loadError ? (
          <p role="status" className="text-muted-foreground text-sm">
            Preparing the message…
          </p>
        ) : null}
        {loadError ? (
          <Notice tone="error" role="alert">
            {loadError}
          </Notice>
        ) : null}

        {preview ? (
          <div className="flex min-h-0 min-w-0 flex-col gap-4">
            <dl className="flex min-w-0 items-baseline gap-3 text-sm">
              <dt className="text-muted-foreground shrink-0">To</dt>
              <dd className="min-w-0 font-medium break-words tabular-nums">{preview.recipient || 'No mobile number'}</dd>
            </dl>
            {preview.preview ? (
              <section aria-labelledby={previewHeading} className="flex min-h-0 min-w-0 flex-col gap-1.5">
                <h3 id={previewHeading} className="text-muted-foreground text-xs font-medium">
                  Message Preview
                </h3>
                <pre
                  tabIndex={0}
                  aria-labelledby={previewHeading}
                  className="border-success/20 bg-success/5 min-h-24 overflow-y-auto rounded-lg border p-3 font-sans text-sm break-words whitespace-pre-wrap"
                >
                  {preview.preview}
                </pre>
              </section>
            ) : null}
            {preview.problem ? (
              <Notice tone="error" role="alert">
                {preview.problem.message}
              </Notice>
            ) : null}
            {duplicate && !result ? <Notice tone="warning">{duplicate.message}</Notice> : null}
          </div>
        ) : null}

        {result ? <Notice tone={OUTCOME_TONES[result.outcome] ?? 'error'}>{result.message}</Notice> : null}
        {sendError ? (
          <Notice tone="error" role="alert">
            {sendError}
          </Notice>
        ) : null}

        <DialogFooter>
          <Button variant="outline" disabled={pending} onClick={onClose}>
            {result ? 'Close' : 'Cancel'}
          </Button>
          {result ? null : (
            <Button disabled={!preview || blocked || pending} onClick={send}>
              <WhatsAppIcon />
              {pending ? 'Sending…' : resend ? 'Send Again' : 'Send WhatsApp'}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
