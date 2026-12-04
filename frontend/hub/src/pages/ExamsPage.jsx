import { useState, useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import { Loader2, Calendar, ClipboardList, Video, ExternalLink, ChevronDown, X, Plus, FileText, Check } from 'lucide-react';
import { format } from 'date-fns';

import api from '../lib/api';
import { PERMISSIONS, STUDENT_VIEW, can, canAny } from '../lib/access';
import { mentorZoneFormatter } from '../lib/timezone';
import StaffActionsDropdown from '../components/StaffActionsDropdown';
import { Badge } from '../components/ui/badge';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Calendar as CalendarPicker } from '../components/ui/calendar';
import { Popover, PopoverContent, PopoverTrigger } from '../components/ui/popover';
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '../components/ui/dropdown-menu';
import { StudentProfileBackLink, StudentSectionTabs } from '../components/students/section-tabs';
import { NewExamSheet } from '../components/exams/new-exam-sheet';
import { NewAdditionalExamSheet } from '../components/exams/new-additional-exam-sheet';
import { MarkResultDialog } from '../components/exams/mark-result-dialog';
import { ResultCell } from '../components/exams/result-cell';
import { RescheduleExamDialog } from '../components/exams/reschedule-exam-dialog';
import { CancelExamDialog } from '../components/exams/cancel-exam-dialog';
import { AdditionalExamGradeSheet } from '../components/exams/additional-exam-grade-sheet';
import { AdditionalExamsTable } from '../components/exams/additional-exams-table';
import { examAction, examChangeable, formatBytes, isHttpsUrl } from '../lib/exam-status';
import { ExamStatusBadge } from '../components/exams/exam-status-badge';
import { StartExamButton } from '../components/exams/start-exam-button';
import { CompleteExamDialog } from '../components/exams/complete-exam-dialog';
import { useClockTick } from '../hooks/use-clock-tick';
import { examMeetLink, examMeetMissing } from '../lib/meet-rooms';
import { startsInLabel } from '../lib/session-lifecycle';

// Same browser-local formats as the sessions table.
// Staff read every exam in IST (MENTOR_TIMEZONE), not the device's zone.
const DATE_FORMAT = mentorZoneFormatter({ month: 'short', day: 'numeric', year: 'numeric' });
const TIME_FORMAT = mentorZoneFormatter({ hour: 'numeric', minute: '2-digit', hour12: true });

const STATUS_OPTIONS = ['scheduled', 'attended', 'cancelled'];

// The status filter goes by the stored status: an attended exam is a completed one, scored or not.
const STATUS_OPTION_LABEL = { scheduled: 'Scheduled', attended: 'Completed', cancelled: 'Cancelled' };

/**
 * A chapter exam's lifecycle step for whoever runs it (lib/exam-status examAction, backend exams.lifecycle):
 * "Starts in ..." within a day, Start Exam from 5 minutes before it, Join Meet -- its mentor's room -- and Mark as
 * Completed once started (before or after its scheduled end), Record Result once completed, Edit Result once
 * scored; nothing otherwise.
 */
function ExamActionCell({ exam, action, now, onRefresh, onComplete, onResult }) {
  if (!action) return <span className="text-zinc-500">—</span>;
  if (action.kind === 'starts_in') {
    return <span className="text-xs text-zinc-500 whitespace-nowrap">{startsInLabel(action.at, now)}</span>;
  }
  if (action.kind === 'start') return <StartExamButton exam={exam} onStarted={onRefresh} onRefresh={onRefresh} />;
  if (action.kind === 'complete') {
    const link = examMeetLink(exam);
    return (
      <span className="flex flex-col items-start gap-1.5">
        {link ? (
          <a
            href={link}
            target="_blank"
            rel="noopener noreferrer"
            title={link}
            aria-label={`Join Meet: ${exam.chapter_name}`}
            className="inline-flex items-center gap-1.5 h-7 px-2.5 rounded-md border border-white/10 bg-zinc-800 hover:bg-zinc-700 text-xs font-medium text-zinc-200 hover:text-white whitespace-nowrap transition-colors"
          >
            <Video className="w-3.5 h-3.5 shrink-0" />
            Join Meet
            <ExternalLink className="w-3 h-3 text-zinc-400 shrink-0" />
          </a>
        ) : (
          <span className="text-xs text-zinc-500 italic whitespace-nowrap">{examMeetMissing(exam)}</span>
        )}
        <Button size="sm" onClick={() => onComplete(exam)} aria-label={`Mark as Completed: ${exam.chapter_name}`}>
          <Check className="size-4" />
          Mark as Completed
        </Button>
      </span>
    );
  }
  const editing = action.kind === 'edit_result';
  const label = editing ? 'Edit Result' : 'Record Result';
  return (
    <Button size="sm" variant={editing ? 'outline' : 'default'} onClick={() => onResult(exam)} aria-label={`${label}: ${exam.chapter_name}`}>
      {label}
    </Button>
  );
}

function RecordingLink({ href }) {
  const url = (href || '').trim();
  if (!url) return <span className="text-zinc-500">—</span>;
  if (!isHttpsUrl(url)) return <span className="block max-w-40 truncate text-xs text-zinc-400" title={url}>{url}</span>;
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      title={url}
      className="inline-flex items-center gap-1.5 h-7 px-2.5 rounded-md border border-white/10 bg-zinc-800 hover:bg-zinc-700 text-xs font-medium text-zinc-200 hover:text-white whitespace-nowrap transition-colors"
    >
      <Video className="w-3.5 h-3.5 shrink-0" />
      Open
      <ExternalLink className="w-3 h-3 text-zinc-400 shrink-0" />
    </a>
  );
}

/** Question paper files as chips matching RecordingLink; each opens the download in a new tab. */
function QuestionPaperFiles({ exam }) {
  const files = (exam.files || []).filter((f) => f?.url);
  if (files.length === 0) {
    if (exam.file_count > 0) {
      return (
        <span className="inline-flex items-center gap-1 text-zinc-300">
          <FileText className="w-3.5 h-3.5 text-zinc-400" />
          {exam.file_count} {exam.file_count === 1 ? 'file' : 'files'}
        </span>
      );
    }
    return <span className="text-zinc-500">—</span>;
  }
  return (
    <div className="flex flex-wrap gap-1">
      {files.map((file, index) => (
        <a
          key={file.id ?? index}
          href={file.url}
          target="_blank"
          rel="noopener noreferrer"
          title={file.file_name ? `${file.file_name} (${formatBytes(file.size_bytes)})` : undefined}
          className="inline-flex items-center gap-1.5 h-7 max-w-44 px-2.5 rounded-md border border-white/10 bg-zinc-800 hover:bg-zinc-700 text-xs font-medium text-zinc-200 hover:text-white transition-colors"
        >
          <FileText className="w-3.5 h-3.5 shrink-0" />
          <span className="truncate">{files.length === 1 ? '1 file' : file.file_name || `File ${index + 1}`}</span>
          <ExternalLink className="w-3 h-3 text-zinc-400 shrink-0" />
        </a>
      ))}
    </div>
  );
}

/**
 * Exams page (Hub parity). Without `?student_id=` it is the read-only global
 * list (admin: all, mentor: own students); with it, the student's exams page
 * with the New menu and row actions, reached from "Manage Exams".
 */
export default function ExamsPage({ user }) {
  const [searchParams, setSearchParams] = useSearchParams();
  const studentIdQuery = searchParams.get('student_id');

  const [exams, setExams] = useState([]);
  const [additionalExams, setAdditionalExams] = useState([]);
  const [students, setStudents] = useState([]);
  const [chapterNames, setChapterNames] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  // What the caller may do follows their permissions (App.jsx, from /me);
  // the API checks the same ones.
  const canCreate = can(user, PERMISSIONS.createExam);
  const canRecordResult = can(user, PERMISSIONS.recordExamResult);
  const canReschedule = can(user, PERMISSIONS.manageExam);
  const canCancel = can(user, PERMISSIONS.cancelExam);
  // The lifecycle moves with the clock: Start Exam appears at start_opens_at and "Starts in" counts down without a reload.
  const now = useClockTick(15_000);

  const [searchTerm, setSearchTerm] = useState('');
  const [dateRange, setDateRange] = useState(undefined);
  const [statusFilter, setStatusFilter] = useState([]);
  const [mentorFilter, setMentorFilter] = useState([]);
  const [columnVisibility, setColumnVisibility] = useState({});
  const [selectedStudentId, setSelectedStudentId] = useState(studentIdQuery || '');

  // Dialogs / drawers
  const [resultExam, setResultExam] = useState(null);
  const [rescheduleExam, setRescheduleExam] = useState(null);
  const [cancelExam, setCancelExam] = useState(null);
  const [completingExam, setCompletingExam] = useState(null);
  const [gradeExamId, setGradeExamId] = useState(null);
  const [createExamOpen, setCreateExamOpen] = useState(false);
  const [createAdditionalOpen, setCreateAdditionalOpen] = useState(false);

  useEffect(() => {
    fetchStudents();
    fetchExams();
  }, []);

  useEffect(() => {
    setSelectedStudentId(studentIdQuery || '');
  }, [studentIdQuery]);

  useEffect(() => {
    if (!selectedStudentId) {
      setChapterNames([]);
      return;
    }
    api
      .get('/api/exams/chapter-names/', { params: { student_id: selectedStudentId } })
      .then((res) => setChapterNames(res.data.chapter_names || []))
      .catch(() => setChapterNames([]));
  }, [selectedStudentId]);

  const fetchStudents = async () => {
    try {
      const res = await api.get('/api/students/');
      setStudents(res.data);
    } catch (err) {
      console.error('Failed to load students', err);
    }
  };

  const fetchExams = async () => {
    setLoading(true);
    setError('');
    try {
      const [ex, add] = await Promise.all([api.get('/api/exams/'), api.get('/api/additional-exams/')]);
      setExams(ex.data.exams || []);
      setAdditionalExams(add.data.additional_exams || []);
    } catch (err) {
      setError(err.response?.data?.error || err.response?.data?.message || 'Failed to load exams.');
    } finally {
      setLoading(false);
    }
  };

  const refresh = () => {
    fetchExams();
    if (selectedStudentId) {
      api
        .get('/api/exams/chapter-names/', { params: { student_id: selectedStudentId } })
        .then((res) => setChapterNames(res.data.chapter_names || []))
        .catch(() => {});
    }
  };

  const clearStudentFilter = () => {
    setSelectedStudentId('');
    setSearchParams({});
  };

  const isGlobal = !selectedStudentId;
  // The mentor filter is for whoever sees every student's exams.
  const isAdmin = can(user, PERMISSIONS.viewAllExams);

  const term = searchTerm.trim().toLowerCase();
  const filteredExams = exams.filter((e) => {
    const studentMatch = selectedStudentId ? e.student_id === selectedStudentId : true;
    const studentName = e.students?.full_name || '';
    const termMatch = !term || (e.chapter_name || '').toLowerCase().includes(term) || studentName.toLowerCase().includes(term);
    const startMs = new Date(e.start_time).getTime();
    const dateMatch =
      !dateRange ||
      ((!dateRange.from || startMs >= dateRange.from.getTime()) && (!dateRange.to || startMs <= dateRange.to.getTime()));
    const statusMatch = statusFilter.length === 0 || statusFilter.includes((e.status || '').toLowerCase());
    const mentorId = e.mentor_profile?.id ?? e.mentor ?? null;
    const mentorMatch = mentorFilter.length === 0 || (mentorId != null && mentorFilter.includes(mentorId));
    return studentMatch && termMatch && dateMatch && statusMatch && mentorMatch;
  });

  const filteredAdditional = additionalExams.filter((a) => {
    const studentMatch = selectedStudentId ? a.student_id === selectedStudentId : true;
    const studentName = a.students?.full_name || '';
    const termMatch = !term || (a.title || '').toLowerCase().includes(term) || studentName.toLowerCase().includes(term);
    return studentMatch && termMatch;
  });

  const mentorOptions = isAdmin
    ? Array.from(
        new Map(
          exams
            .filter((e) => e.mentor_profile)
            .map((e) => [e.mentor_profile.id, { id: e.mentor_profile.id, name: e.mentor_profile.full_name || e.mentor_profile.email }])
        ).values()
      ).sort((a, b) => a.name.localeCompare(b.name))
    : [];

  const hasActiveFilters = Boolean(searchTerm) || Boolean(dateRange?.from || dateRange?.to) || statusFilter.length > 0 || mentorFilter.length > 0;
  const clearFilters = () => {
    setSearchTerm('');
    setDateRange(undefined);
    setStatusFilter([]);
    setMentorFilter([]);
  };

  const dateLabel = (() => {
    if (!dateRange?.from && !dateRange?.to) return 'Date range';
    if (dateRange?.from && dateRange?.to) return `${format(dateRange.from, 'MMM d')} - ${format(dateRange.to, 'MMM d, yyyy')}`;
    if (dateRange?.from) return `From ${format(dateRange.from, 'MMM d, yyyy')}`;
    return `Until ${format(dateRange.to, 'MMM d, yyyy')}`;
  })();

  const applyDateRange = (range) => {
    if (!range || (!range.from && !range.to)) {
      setDateRange(undefined);
      return;
    }
    const to = range.to ? new Date(range.to.getFullYear(), range.to.getMonth(), range.to.getDate(), 23, 59, 59, 999) : undefined;
    setDateRange({ from: range.from, to });
  };

  const toggleIn = (setter) => (value, checked) =>
    setter((prev) => (checked ? Array.from(new Set([...prev, value])) : prev.filter((v) => v !== value)));

  const columns = [
    { id: 'chapter', label: 'Chapter', cell: (e) => <span className="font-semibold text-white text-sm block max-w-60 truncate" title={e.chapter_name}>{e.chapter_name}</span> },
    { id: 'date', label: 'Date', cellClass: 'text-sm text-zinc-300 whitespace-nowrap', cell: (e) => DATE_FORMAT.format(new Date(e.start_time)) },
    {
      id: 'time',
      label: 'Time',
      cellClass: 'text-sm text-zinc-300 whitespace-nowrap',
      cell: (e) => `${TIME_FORMAT.format(new Date(e.start_time))} - ${TIME_FORMAT.format(new Date(e.end_time))}`,
    },
    { id: 'status', label: 'Status', cell: (e) => <ExamStatusBadge exam={e} now={now} /> },
    // What the exam asks of its mentor or an administrator now. Every row here is one the API already scoped to
    // the caller, and each action is checked again there (record_exam_result, within the student's exam scope).
    {
      id: 'action',
      label: 'Action',
      cellClass: 'whitespace-nowrap',
      cell: (e) => (
        <ExamActionCell
          exam={e}
          action={examAction(e, user, now)}
          now={now}
          onRefresh={refresh}
          onComplete={setCompletingExam}
          onResult={setResultExam}
        />
      ),
    },
    ...(isGlobal
      ? [
          {
            id: 'student',
            label: 'Student',
            cell: (e) => (
              <div className="flex flex-col gap-0.5">
                <span className="font-medium text-white text-sm">{e.students?.full_name || '—'}</span>
                <span className="text-xs text-[#a1a1aa] font-mono">{e.students?.student_code || ''}</span>
              </div>
            ),
          },
          { id: 'mentor', label: 'Mentor', cellClass: 'text-sm text-[#e4e4e7]', cell: (e) => e.mentor_profile?.full_name || e.mentor_profile?.email || '—' },
        ]
      : []),
    {
      id: 'score',
      label: 'Score',
      cellClass: 'text-sm whitespace-nowrap tabular-nums',
      cell: (e) => <ResultCell score={e.score} maxScore={e.max_score} />,
    },
    {
      id: 'question_paper',
      label: 'Question Paper',
      cellClass: 'text-sm whitespace-nowrap',
      cell: (e) => <QuestionPaperFiles exam={e} />,
    },
    { id: 'recording', label: 'Recording', cell: (e) => <RecordingLink href={e.recording_link} /> },
  ];
  const visibleColumns = columns.filter((c) => columnVisibility[c.id] !== false);

  const getStudentName = (id) => students.find((x) => x.id === id)?.full_name || 'Unknown Student';
  const selectedStudent = students.find((s) => s.id === selectedStudentId) || null;

  // The result only once the exam is completed (Mark as Completed); rescheduling and cancelling only until it is
  // started (backend exams.lifecycle).
  const rowActions = (exam) => {
    const action = examAction(exam, user, now);
    const scored = action?.kind === 'edit_result';
    const resultReady = scored || action?.kind === 'record_result';
    const changeable = examChangeable(exam);
    return [
      ...(canRecordResult
        ? [{ label: scored ? 'Edit Result' : 'Record Result', disabled: !resultReady, onClick: () => setResultExam(exam) }]
        : []),
      ...(canReschedule ? [{ label: 'Reschedule', disabled: !changeable, onClick: () => setRescheduleExam(exam) }] : []),
      ...(canCancel ? [{ label: 'Cancel Exam', disabled: !changeable, danger: true, onClick: () => setCancelExam(exam) }] : []),
    ];
  };

  return (
    <div className="flex flex-col gap-6 w-full max-w-full box-border">
      {selectedStudentId && (
        <>
          <div className="flex flex-col gap-2">
            {canAny(user, STUDENT_VIEW) && <StudentProfileBackLink studentId={selectedStudentId} tab="exams" />}
            <StudentSectionTabs studentId={selectedStudentId} active="exams" />
          </div>
          <div className="bg-zinc-100 dark:bg-zinc-900 border border-zinc-200 dark:border-zinc-800 rounded-xl px-4 py-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm text-zinc-700 dark:text-zinc-300">
              <span className="font-semibold text-zinc-900 dark:text-white">Filtering:</span>
              <span>Exams for {getStudentName(selectedStudentId)}</span>
            </div>
            <button onClick={clearStudentFilter} className="text-xs text-zinc-400 hover:text-zinc-600 dark:hover:text-white underline cursor-pointer">
              Clear Filter
            </button>
          </div>
        </>
      )}

      {/* Filter bar (Hub parity): chapter/student search, date range, status, mentor, columns. */}
      <div className="flex flex-wrap items-center gap-2">
        <Input placeholder="Filter by chapter or student..." value={searchTerm} onChange={(e) => setSearchTerm(e.target.value)} className="max-w-xs" />

        <Popover>
          <PopoverTrigger asChild>
            <Button variant="outline" size="sm">
              <Calendar className="size-4" />
              {dateLabel}
            </Button>
          </PopoverTrigger>
          <PopoverContent className="w-auto p-0" align="start">
            <CalendarPicker
              mode="range"
              selected={dateRange?.from || dateRange?.to ? { from: dateRange?.from, to: dateRange?.to } : undefined}
              onSelect={applyDateRange}
              numberOfMonths={2}
            />
          </PopoverContent>
        </Popover>

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="sm">
              Status
              {statusFilter.length > 0 ? <span className="text-muted-foreground ml-1">({statusFilter.length})</span> : null}
              <ChevronDown className="ml-1 size-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            <DropdownMenuLabel>Status</DropdownMenuLabel>
            <DropdownMenuSeparator />
            {STATUS_OPTIONS.map((opt) => (
              <DropdownMenuCheckboxItem
                key={opt}
                className="capitalize"
                checked={statusFilter.includes(opt)}
                onCheckedChange={(checked) => toggleIn(setStatusFilter)(opt, Boolean(checked))}
                onSelect={(e) => e.preventDefault()}
              >
                {STATUS_OPTION_LABEL[opt]}
              </DropdownMenuCheckboxItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>

        {mentorOptions.length > 0 && (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm">
                Mentor
                {mentorFilter.length > 0 ? <span className="text-muted-foreground ml-1">({mentorFilter.length})</span> : null}
                <ChevronDown className="ml-1 size-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start" className="max-h-72 overflow-y-auto">
              <DropdownMenuLabel>Mentor</DropdownMenuLabel>
              <DropdownMenuSeparator />
              {mentorOptions.map((opt) => (
                <DropdownMenuCheckboxItem
                  key={opt.id}
                  checked={mentorFilter.includes(opt.id)}
                  onCheckedChange={(checked) => toggleIn(setMentorFilter)(opt.id, Boolean(checked))}
                  onSelect={(e) => e.preventDefault()}
                >
                  {opt.name}
                </DropdownMenuCheckboxItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        )}

        {hasActiveFilters && (
          <Button variant="ghost" size="sm" onClick={clearFilters} className="text-muted-foreground">
            <X className="size-4" />
            Clear
          </Button>
        )}

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="sm">
              Columns
              <ChevronDown className="ml-1 size-4" />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {columns.map((c) => (
              <DropdownMenuCheckboxItem
                key={c.id}
                className="capitalize"
                checked={columnVisibility[c.id] !== false}
                onCheckedChange={(value) => setColumnVisibility((prev) => ({ ...prev, [c.id]: Boolean(value) }))}
              >
                {c.id.replace(/_/g, ' ')}
              </DropdownMenuCheckboxItem>
            ))}
          </DropdownMenuContent>
        </DropdownMenu>

        {selectedStudentId && canCreate && (
          <div className="ml-auto">
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button className="h-10 px-4 bg-white hover:bg-zinc-200 text-zinc-950 rounded-xl text-sm font-semibold shadow-sm transition-all flex items-center gap-2 shrink-0 justify-center cursor-pointer">
                  <Plus className="w-4 h-4" />
                  New
                  <ChevronDown className="w-4 h-4" />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => setCreateExamOpen(true)}>Chapter Exam</DropdownMenuItem>
                <DropdownMenuItem onSelect={() => setCreateAdditionalOpen(true)}>Additional Exam</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        )}
      </div>

      {error && <div className="bg-red-950/40 text-red-400 text-xs p-3 rounded-lg border border-red-900/50">{error}</div>}

      {/* Chapter exams */}
      <div className="border border-[rgba(255,255,255,0.08)] bg-[#0a0a0a] rounded-xl shadow-xl overflow-x-auto w-full">
        {loading ? (
          <div className="flex items-center justify-center py-20">
            <Loader2 className="w-8 h-8 animate-spin text-white" />
          </div>
        ) : filteredExams.length === 0 ? (
          <div className="py-16 text-center">
            <ClipboardList className="w-8 h-8 mx-auto text-zinc-600 mb-3" />
            <p className="text-zinc-500 text-sm">{selectedStudentId ? 'No exams found for this student.' : 'No exams found.'}</p>
          </div>
        ) : (
          <table className="w-full text-left border-collapse text-sm">
            <thead>
              <tr className="border-b border-[rgba(255,255,255,0.08)] bg-[#0f0f0f]">
                {visibleColumns.map((c) => (
                  <th key={c.id} className="h-12 px-4 font-semibold text-xs text-zinc-400 align-middle">{c.label}</th>
                ))}
                {!isGlobal && <th className="h-12 px-4 w-10"></th>}
              </tr>
            </thead>
            <tbody>
              {filteredExams.map((exam) => (
                <tr key={exam.id} className="hover:bg-[rgba(255,255,255,0.02)] border-b border-[rgba(255,255,255,0.08)] h-[54px] transition-colors">
                  {visibleColumns.map((c) => (
                    <td key={c.id} className={`py-2 px-4 align-middle ${c.cellClass || ''}`}>{c.cell(exam)}</td>
                  ))}
                  {!isGlobal && (
                    <td className="py-2 px-4 align-middle text-right sticky right-0 bg-[#0a0a0a] border-l border-[rgba(255,255,255,0.08)] transition-colors z-10">
                      <StaffActionsDropdown items={rowActions(exam)} />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Additional exams */}
      <section className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1">
          <h2 className="text-sm font-semibold text-zinc-900 dark:text-white">Additional Exams</h2>
          <span className="text-xs text-zinc-500">Question paper from the mentor, answer sheet from the student, scored X/Y.</span>
        </div>
        {loading ? null : <AdditionalExamsTable rows={filteredAdditional} showStudent={isGlobal} onOpen={(r) => setGradeExamId(r.id)} />}
      </section>

      {/* Drawers and dialogs */}
      <NewExamSheet student={selectedStudent} chapterNames={chapterNames} open={createExamOpen} onOpenChange={setCreateExamOpen} onCreated={() => { refresh(); fetchStudents(); }} />
      <NewAdditionalExamSheet student={selectedStudent} open={createAdditionalOpen} onOpenChange={setCreateAdditionalOpen} onCreated={refresh} />
      <MarkResultDialog exam={resultExam} open={Boolean(resultExam)} onOpenChange={(v) => !v && setResultExam(null)} onSaved={refresh} />
      <RescheduleExamDialog
        exam={rescheduleExam}
        studentTimezone={students.find((s) => s.id === rescheduleExam?.student_id)?.timezone}
        open={Boolean(rescheduleExam)}
        onOpenChange={(v) => !v && setRescheduleExam(null)}
        onSaved={refresh}
      />
      <CancelExamDialog exam={cancelExam} open={Boolean(cancelExam)} onOpenChange={(v) => !v && setCancelExam(null)} onSaved={refresh} />
      <CompleteExamDialog exam={completingExam} onOpenChange={(v) => !v && setCompletingExam(null)} onCompleted={refresh} />
      <AdditionalExamGradeSheet examId={gradeExamId} open={Boolean(gradeExamId)} onOpenChange={(v) => !v && setGradeExamId(null)} onSaved={refresh} />
    </div>
  );
}
