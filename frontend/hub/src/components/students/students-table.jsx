import { useMemo } from 'react';
import { useSearchParams } from 'react-router-dom';

import { DataTable } from '@/components/data-table';
import { FilterSelect } from '@/components/page/list-toolbar';
import { PERMISSIONS, can } from '@/lib/access';
import { studentSearchPlaceholder } from '@/lib/student-search';
import { STUDENT_STATUSES, studentStatus } from '@/lib/student-status';
import { createColumns } from './columns';
import { tutorColumns } from './tutor-columns';
import { StatusCards } from './status-cards';

export function StudentsTable({ students, user, onChanged }) {
  const [searchParams, setSearchParams] = useSearchParams();
  // Without the full record (tutors) the API serves the cut-down row, which
  // the narrow column set matches.
  const fullRecord = can(user, PERMISSIONS.viewFullStudentRecord);

  const tableColumns = useMemo(
    () => (fullRecord ? createColumns(user, onChanged) : tutorColumns),
    [fullRecord, user, onChanged]
  );

  // Tutors are never served expired students, so they are offered neither its card nor its filter.
  const statuses = fullRecord ? STUDENT_STATUSES : STUDENT_STATUSES.filter((s) => s.value !== 'expired');

  // ?status= keeps the filter across reloads and the Back button; anything
  // else in the URL is left alone. All includes expired students.
  const requested = searchParams.get('status');
  const status = statuses.some((s) => s.value === requested) ? requested : '';

  const counts = useMemo(() => {
    const byStatus = {};
    for (const student of students) {
      const key = studentStatus(student.status).value;
      byStatus[key] = (byStatus[key] ?? 0) + 1;
    }
    return byStatus;
  }, [students]);

  const shown = useMemo(
    () => (status ? students.filter((student) => studentStatus(student.status).value === status) : students),
    [students, status]
  );

  const setStatus = (next) => {
    const params = new URLSearchParams(searchParams);
    if (next) params.set('status', next);
    else params.delete('status');
    setSearchParams(params, { replace: true });
  };

  // The cards and the dropdown are two views of one filter: the same ?status=,
  // the same counts, the same rows.
  return (
    <div className="flex flex-col gap-6">
      <StatusCards statuses={statuses} counts={counts} selected={status} onSelect={setStatus} />
      {/* No "New Student" action: students are created by enrollment only. */}
      <DataTable
        columns={tableColumns}
        data={shown}
        // The box filters the Name column, whose filterFn also matches the
        // Student ID and (in the full record only) the mobile number.
        filterColumn="full_name"
        filterPlaceholder={studentSearchPlaceholder(fullRecord)}
        emptyMessage={status ? `No ${studentStatus(status).label.toLowerCase()} students found.` : 'No students found.'}
        initialSorting={[{ id: 'student_code', desc: false }]}
        initialColumnPinning={{ right: ['actions'] }}
        filters={
          <FilterSelect
            label="Filter by status"
            placeholder={`All (${students.length})`}
            value={status}
            onChange={setStatus}
            options={statuses.map((s) => ({ value: s.value, label: `${s.label} (${counts[s.value] ?? 0})` }))}
          />
        }
      />
    </div>
  );
}
