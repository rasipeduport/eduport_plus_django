import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ChevronLeftIcon,
  ChevronRightIcon,
  MailIcon,
  SearchXIcon,
  XIcon,
} from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { EmptyState } from '@/components/page/page';
import { FilterSelect, SearchField } from '@/components/page/list-toolbar';
import { ResponsiveList } from '@/components/page/responsive-list';
import { useListParams } from '@/hooks/use-list-params';
import { canOpenPage } from '@/lib/access';
import { STUDENT_STATUSES, studentStatus } from '@/lib/student-status';
import { StudentStatusBadge } from '@/components/students/profile/profile-primitives';
import { InvitationActionCell } from './invitation-action-cell';

const dateTimeFormatter = new Intl.DateTimeFormat('en-US', {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit',
});

// Where an invitation stands (backend invitations.InvitationStatusChoices).
const STATUSES = [
  { value: 'LEGACY', label: 'Credentials not issued', variant: 'secondary' },
  { value: 'PENDING', label: 'Pending', variant: 'warning' },
  { value: 'ACCEPTED', label: 'Activated', variant: 'success' },
  { value: 'EXPIRED', label: 'Expired', variant: 'secondary' },
];

const accountStatus = (invitation) => invitation.legacy ? 'LEGACY' : invitation.status;

// The linked student's own account status (Pending, Activated, Inactive, Expired), served
// from the student record (`student_status`) and never derived from the invitation's: an
// accepted invitation and an inactive account can go together. Empty without a student.
const studentStatusOf = (invitation) => (invitation.student_status ? studentStatus(invitation.student_status).value : '');

const PAGE_SIZES = [10, 25, 50];

/**
 * Rows per page and where this page sits ("1 – 10 of 13"), with the previous
 * and next page. The list is paged here, after searching and filtering.
 */
function TablePager({ page, pageSize, total, onPageChange, onPageSizeChange }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  const first = total === 0 ? 0 : (page - 1) * pageSize + 1;
  const last = Math.min(page * pageSize, total);
  return (
    <nav aria-label="Pagination" className="flex flex-wrap items-center justify-end gap-x-6 gap-y-2 text-sm">
      <div className="flex items-center gap-2">
        <span className="text-muted-foreground">Rows per page</span>
        <Select value={String(pageSize)} onValueChange={(value) => onPageSizeChange(Number(value))}>
          <SelectTrigger aria-label="Rows per page" size="sm" className="w-18">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {PAGE_SIZES.map((size) => (
              <SelectItem key={size} value={String(size)}>
                {size}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <p role="status" className="text-muted-foreground tabular-nums whitespace-nowrap">
        {first} – {last} of {total}
      </p>
      <div className="flex items-center gap-1">
        <Button variant="outline" size="icon-sm" aria-label="Previous page" disabled={page <= 1} onClick={() => onPageChange(page - 1)}>
          <ChevronLeftIcon />
        </Button>
        <Button variant="outline" size="icon-sm" aria-label="Next page" disabled={page >= pages} onClick={() => onPageChange(page + 1)}>
          <ChevronRightIcon />
        </Button>
      </div>
    </nav>
  );
}

// A native checkbox that also shows "some selected".
function SelectBox({ checked, indeterminate = false, ...props }) {
  const ref = useRef(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate;
  }, [indeterminate]);
  return <input ref={ref} type="checkbox" className="accent-primary size-4 align-middle" checked={checked} {...props} />;
}

function StatusBadge({ status }) {
  const shown = STATUSES.find((option) => option.value === status);
  return shown ? <Badge variant={shown.variant}>{shown.label}</Badge> : <span className="text-muted-foreground">—</span>;
}

function Role({ role }) {
  return (
    <span className="flex items-center gap-2">
      <span className="capitalize">{role ? role.toLowerCase() : 'N/A'}</span>
      {/* Staff are no longer invited (accounts are made in Team); these
          rows are kept on record and can only be withdrawn. */}
      {role && role !== 'STUDENT' ? (
        <Badge variant="outline" title="Staff are no longer invited: create their account in Team.">
          Legacy
        </Badge>
      ) : null}
    </span>
  );
}

// The student's name, a link to their profile (Students) when the invitation has a
// linked student and the user may open student profiles; plain text otherwise.
function StudentName({ invitation, user }) {
  const label = invitation.student_name || invitation.email;
  if (!invitation.student_id || !canOpenPage(user, '/students')) return label;
  return (
    <Link to={`/students/${invitation.student_id}`} className="hover:underline">
      {label}
    </Link>
  );
}

const invitedAt = (invitation) => (invitation.created_at ? dateTimeFormatter.format(new Date(invitation.created_at)) : 'N/A');
const invitedBy = (invitation) => {
  const inviter = invitation.invited_by_profile;
  return inviter ? inviter.full_name || inviter.email : null;
};
// When an administrator last gave the account a temporary password (regenerated
// while pending, or reset once activated); null when never.
const lastReset = (invitation) =>
  invitation.last_password_reset_at ? dateTimeFormatter.format(new Date(invitation.last_password_reset_at)) : null;
const Muted = ({ children }) => <span className="text-muted-foreground">{children}</span>;

// An activated account whose password an administrator reset stays Activated;
// until the student replaces the temporary password, the row says so.
function Status({ invitation }) {
  return (
    <div>
      <StatusBadge status={accountStatus(invitation)} />
      {invitation.status === 'ACCEPTED' && invitation.credentials_available ? (
        <p className="text-muted-foreground mt-1 text-xs">Must change password</p>
      ) : null}
    </div>
  );
}

function StudentStatus({ invitation }) {
  return invitation.student_status ? <StudentStatusBadge status={invitation.student_status} /> : <Muted>—</Muted>;
}

/**
 * The invitations, as the API lists them all: searched by name, EDP ID or
 * username and filtered by invitation status and by the student's account
 * status (all kept in the URL, applied here, each on its own or together),
 * then paged here. Each row shows where its invitation and the student's
 * account stand, when and by whom it was sent, and its actions (InvitationActionCell: Send
 * WhatsApp, and the credential actions); WhatsApp delivery is deliberately not
 * shown. `onChanged` reads the list again after a change. A table where it
 * fits, a card per invitation on a phone. The row checkboxes only select; no
 * action works on a selection.
 */
export function InvitationsTable({ data, user, onChanged }) {
  const { searchParams, update, clear } = useListParams();
  const q = (searchParams.get('q') ?? '').trim();
  const status = STATUSES.some((option) => option.value === searchParams.get('status')) ? searchParams.get('status') : '';
  const requestedStudentStatus = searchParams.get('student_status');
  const studentStatusFilter = STUDENT_STATUSES.some((option) => option.value === requestedStudentStatus) ? requestedStudentStatus : '';
  const filtered = Boolean(q || status || studentStatusFilter);
  const rows = data.filter(
    (invitation) =>
      (!q || [invitation.student_name, invitation.student_code, invitation.username, invitation.email].filter(Boolean).join(' ').toLowerCase().includes(q.toLowerCase())) &&
      (!status || accountStatus(invitation) === status) &&
      (!studentStatusFilter || studentStatusOf(invitation) === studentStatusFilter)
  );

  const [pageSize, setPageSize] = useState(PAGE_SIZES[0]);
  const [selected, setSelected] = useState(() => new Set());
  // The page is kept in the URL too; a new search or filter drops it (useListParams).
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  const page = Math.min(Math.max(1, Number.parseInt(searchParams.get('page'), 10) || 1), pages);
  const setPage = (next) => update({ page: next > 1 ? next : null });
  const pageRows = rows.slice((page - 1) * pageSize, page * pageSize);

  const pageSelected = pageRows.filter((invitation) => selected.has(invitation.id)).length;
  const toggle = (id, on) =>
    setSelected((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const togglePage = (on) =>
    setSelected((current) => {
      const next = new Set(current);
      pageRows.forEach((invitation) => (on ? next.add(invitation.id) : next.delete(invitation.id)));
      return next;
    });
  const name = (invitation) => invitation.student_name || invitation.email;
  const actions = (invitation) =>
    <InvitationActionCell invitation={invitation} user={user} onChanged={onChanged} />;

  const columns = [
    {
      key: 'select',
      header: (
        <SelectBox
          aria-label="Select all on this page"
          checked={pageRows.length > 0 && pageSelected === pageRows.length}
          indeterminate={pageSelected > 0 && pageSelected < pageRows.length}
          onChange={(event) => togglePage(event.target.checked)}
        />
      ),
      headerClassName: 'w-10',
      className: 'w-10',
      cell: (invitation) => (
        <SelectBox
          aria-label={`Select ${name(invitation)}`}
          checked={selected.has(invitation.id)}
          onChange={(event) => toggle(invitation.id, event.target.checked)}
        />
      ),
    },
    { key: 'student', header: 'Student', className: 'font-medium', cell: (invitation) => <StudentName invitation={invitation} user={user} /> },
    { key: 'code', header: 'EDP ID', cell: (invitation) => invitation.student_code || <Muted>Legacy invitation</Muted> },
    { key: 'username', header: 'Username', cell: (invitation) => invitation.username || 'Not issued' },
    { key: 'status', header: 'Invitation Status', cell: (invitation) => <Status invitation={invitation} /> },
    { key: 'student_status', header: 'Student Status', cell: (invitation) => <StudentStatus invitation={invitation} /> },
    {
      key: 'invited',
      header: 'Invited At',
      className: 'whitespace-nowrap',
      cell: (invitation) => (
        <div>
          {invitedAt(invitation)}
          {invitedBy(invitation) ? <p className="text-muted-foreground text-xs">by {invitedBy(invitation)}</p> : null}
        </div>
      ),
    },
    { key: 'actions', header: 'Actions', cell: actions },
  ];

  const renderCard = (invitation) => (
    <article className="bg-card flex h-full flex-col gap-3 rounded-xl border p-4">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 className="truncate font-medium"><StudentName invitation={invitation} user={user} /></h2><p className="text-muted-foreground text-sm">{invitation.student_code} · {invitation.username || 'Not issued'}</p>
          <div className="text-muted-foreground mt-1 text-sm">
            <Role role={invitation.role} />
          </div>
        </div>
        <div className="flex items-center gap-1 text-right">
          <Status invitation={invitation} />
        </div>
      </div>
      <p className="text-muted-foreground flex items-center gap-2 text-sm">
        Student status <StudentStatus invitation={invitation} />
      </p>
      {actions(invitation)}
      <p className="text-muted-foreground text-xs">
        {[`Invited ${invitedAt(invitation)}`, invitedBy(invitation) ? `by ${invitedBy(invitation)}` : null]
          .filter(Boolean)
          .join(' ')}
        {lastReset(invitation) ? ` · Credentials updated ${lastReset(invitation)}` : null}
      </p>
    </article>
  );

  let body;
  if (rows.length) {
    body = (
      <>
        <ResponsiveList label="Invitations" columns={columns} rows={pageRows} minTableWidth={1160} renderCard={renderCard} />
        <TablePager
          page={page}
          pageSize={pageSize}
          total={rows.length}
          onPageChange={setPage}
          onPageSizeChange={(size) => {
            setPageSize(size);
            setPage(1);
          }}
        />
      </>
    );
  } else if (filtered) {
    body = (
      <EmptyState
        icon={SearchXIcon}
        title="No invitations match these filters"
        description="Try another name, username or status, or clear the filters."
        action={
          <Button variant="outline" onClick={clear}>
            Clear all filters
          </Button>
        }
      />
    );
  } else {
    body = <EmptyState icon={MailIcon} title="No invitations yet" description="Students you invite to Eduport Plus appear here." />;
  }

  return (
    // A row keeps its hover shade while its ⋯ menu is open, so the menu reads as that row's.
    <div className="flex flex-col gap-4 [&_tbody_tr:has([aria-haspopup=menu][aria-expanded=true])]:bg-muted/50">
      <div className="flex flex-wrap items-center gap-2">
        <SearchField
          value={q}
          onSearch={(text) => update({ q: text || null })}
          label="Search invitations"
          placeholder="Search name, EDP ID or username…"
        />
        <FilterSelect
          label="Filter by invitation status"
          placeholder="All Invitation Statuses"
          value={status}
          onChange={(value) => update({ status: value || null })}
          options={STATUSES}
        />
        <FilterSelect
          label="Filter by student status"
          placeholder="All Student Statuses"
          value={studentStatusFilter}
          onChange={(value) => update({ student_status: value || null })}
          options={STUDENT_STATUSES}
        />
        {filtered ? (
          <Button variant="ghost" className="text-muted-foreground" onClick={clear}>
            <XIcon className="size-4" />
            Clear all filters
          </Button>
        ) : null}
      </div>
      {body}
    </div>
  );
}
