import { useCallback, useEffect, useRef, useState } from 'react';
import { CircleCheckIcon, ClockIcon, ListOrderedIcon, MailIcon, SendIcon } from 'lucide-react';

import api from '@/lib/api';
import { ToneIcon } from '@/components/dashboard/dashboard-primitives';
import { TableSkeleton } from '@/components/table-skeleton';
import { InvitationsTable } from '@/components/invitations/invitations-table';
import { NewInvitation } from '@/components/invitations/new-invitation';
import { Page, PageHeader } from '@/components/page/page';
import { ErrorState } from '@/components/page/states';

// The counts above the list, from the invitations it lists (and their WhatsApp messages).
const STATS = [
  { key: 'total', label: 'Total Invitations', icon: MailIcon, tone: 'info', count: (rows) => rows.length },
  {
    key: 'activated',
    label: 'Activated',
    icon: CircleCheckIcon,
    tone: 'success',
    count: (rows) => rows.filter((invitation) => invitation.status === 'ACCEPTED').length,
  },
  {
    key: 'pending',
    label: 'Pending',
    icon: ClockIcon,
    tone: 'warning',
    count: (rows) => rows.filter((invitation) => !invitation.legacy && invitation.status === 'PENDING').length,
  },
  {
    key: 'queue',
    label: 'WhatsApp Queue',
    icon: ListOrderedIcon,
    tone: 'default',
    count: (rows) => rows.reduce((sum, invitation) => sum + (invitation.whatsapp?.queued_count ?? 0), 0),
  },
  {
    key: 'sent',
    label: 'Messages Sent',
    icon: SendIcon,
    tone: 'success',
    count: (rows) => rows.reduce((sum, invitation) => sum + (invitation.whatsapp?.sent_count ?? 0), 0),
  },
];

function InvitationStats({ invitations }) {
  return (
    <ul aria-label="Invitation counts" className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-5">
      {STATS.map((stat) => (
        <li key={stat.key} className="bg-card flex items-center gap-3 rounded-xl border p-4">
          <ToneIcon icon={stat.icon} tone={stat.tone} />
          <div className="min-w-0">
            <p className="text-2xl font-semibold tabular-nums">{invitations ? stat.count(invitations) : '–'}</p>
            <p className="text-muted-foreground text-xs font-medium">{stat.label}</p>
          </div>
        </li>
      ))}
    </ul>
  );
}

/**
 * Invitations: the students invited to Eduport Plus and where each invitation
 * stands, with their initial Learn credentials for whoever may reveal them and
 * their WhatsApp messages. Invitations are created by enrollment only:
 * "Invite Student" just says so.
 * Staff are no longer invited: their accounts are made in Team. The API
 * enforces every rule.
 *
 * Until the list has loaded once, a failed read shows only its error (never an
 * empty table that reads as "no invitations"); after that, a failed read keeps
 * the table with the error above it. Try again turns while it reads.
 */
export default function InvitationsPage({ user }) {
  // null until the list has loaded once.
  const [invitations, setInvitations] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  // Only the latest read counts (a retry, or the re-read after an action); none after the page goes.
  const seq = useRef(0);

  const fetchInvitations = useCallback(async () => {
    const mine = ++seq.current;
    setPending(true);
    try {
      const response = await api.get('/api/invitations/');
      if (mine !== seq.current) return;
      setInvitations(response.data);
      setError('');
    } catch (err) {
      if (mine !== seq.current) return;
      setError(err.response?.data?.message || 'Failed to fetch invitations.');
    } finally {
      if (mine === seq.current) setPending(false);
    }
  }, []);

  useEffect(() => {
    fetchInvitations();
    return () => {
      seq.current += 1;
    };
  }, [fetchInvitations]);

  return (
    <Page>
      <PageHeader
        title={
          <span className="flex items-center gap-2">
            <MailIcon className="text-primary size-6" aria-hidden="true" />
            Invitations
          </span>
        }
        description="Manage student invitations, credentials and WhatsApp messages."
        actions={<NewInvitation />}
      />

      <InvitationStats invitations={invitations} />

      {error ? <ErrorState message={error} onRetry={fetchInvitations} pending={pending} /> : null}

      {invitations ? (
        <InvitationsTable data={invitations} user={user} onChanged={fetchInvitations} />
      ) : error ? null : (
        <TableSkeleton toolbar={false} />
      )}
    </Page>
  );
}
