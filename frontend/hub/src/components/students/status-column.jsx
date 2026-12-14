import { ArrowUpDownIcon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { studentStatus } from '@/lib/student-status';
import { StudentStatusBadge } from './profile/profile-primitives';

/**
 * The Students table's Status column, for every column set. It sorts in
 * lifecycle order (Pending, Activated, Inactive, Expired), descending reversed;
 * the header toggles between the two like Student ID's.
 */
export const statusColumn = {
  accessorKey: 'status',
  header: ({ column }) => (
    <Button
      variant="ghost"
      size="sm"
      className="-ml-3 h-8"
      onClick={() => column.toggleSorting(column.getIsSorted() === 'asc')}
    >
      Status
      <ArrowUpDownIcon className="ml-2 size-4" />
    </Button>
  ),
  sortingFn: (a, b) => studentStatus(a.original.status).rank - studentStatus(b.original.status).rank,
  cell: ({ row }) => <StudentStatusBadge status={row.original.status} note={row.original.status_note} />,
};
