import { useEffect, useState } from 'react';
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
 * open. It reads the preview first -- the configured template filled for the
 * student with the password masked, the number it goes to, and why it cannot
 * go or would send the same details again -- then sends on confirmation, with
 * the template version shown so a template changed meanwhile is refused, and
 * says how the send went. Login details already sent (or maybe sent) go again
 * only from here, after that warning. The password is never read or shown:
 * the server fills it in as it hands the message to WhatsApp. `onChanged`
 * reads the list again after a send.
 */
export function SendWhatsAppDialog({ invitation, mode, onClose, onChanged }) {
  const [preview, setPreview] = useState(null);
  const [loadError, setLoadError] = useState('');
  const [sendError, setSendError] = useState('');
  const [result, setResult] = useState(null);
  const [pending, setPending] = useState(false);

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
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <WhatsAppIcon className="text-success size-5" />
            {title}
          </DialogTitle>
          <DialogDescription>
            Send the Learn login details of {invitation.student_name} ({invitation.student_code}) on WhatsApp.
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
          <div className="min-w-0 space-y-3">
            <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
              <dt className="text-muted-foreground">To</dt>
              <dd className="min-w-0 break-words">{preview.recipient || 'No mobile number'}</dd>
              <dt className="text-muted-foreground">Template</dt>
              <dd className="min-w-0 break-words">
                {preview.template ? `${preview.template.name} (v${preview.template.version})` : 'None configured'}
              </dd>
            </dl>
            {preview.preview ? (
              <div className="border-success/20 bg-success/5 rounded-lg border p-3">
                <p className="text-muted-foreground mb-2 text-xs font-medium">Message preview</p>
                <pre className="font-sans text-sm break-words whitespace-pre-wrap">{preview.preview}</pre>
              </div>
            ) : null}
            <p className="text-muted-foreground text-xs">
              The temporary password is filled in when the message is sent. It is never shown here or stored with the
              message.
            </p>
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
