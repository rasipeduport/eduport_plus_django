import { Link } from 'react-router-dom';
import { ChevronRight, Clock, GraduationCap, Play, Video, ClipboardList } from 'lucide-react';
import { Card } from '../ui/card';
import { Button } from '../ui/button';
import { cn } from '../../lib/utils';
import { formatSessionDateTime, formatTime } from '../../lib/formatting';
import { useStudentZone } from '../student/student-context';
import { examJoinAhead, examJoinable, examStatusBadge } from '../../lib/exam-status';
import { examMeetLink, examMeetMissing } from '../../lib/meet-rooms';
import { useNow } from '../../hooks/useNow';

/**
 * One chapter exam in the Exams list (Learn ExamCard): a scheduled one joins its assigned mentor's Meet room from
 * `start_opens_at` (5 minutes before it, by the server's rule) until its scheduled end, and says when Join opens
 * before that; a completed or cancelled one is never joined.
 */
export function ExamCard({ exam }) {
  const zone = useStudentZone();
  const now = useNow();
  const meetLink = examMeetLink(exam);
  const status = (exam.status || '').toLowerCase();
  const attended = status === 'attended';
  const scheduled = status === 'scheduled';
  const { dateLabel, timeLabel } = formatSessionDateTime(exam.start_time, exam.end_time, zone, {
    relative: scheduled ? 'future' : 'past',
  });
  const badge = examStatusBadge(exam);

  const body = (
    <div className="flex items-start gap-3.5">
      <div className={cn('flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl', attended ? 'bg-primary-subtle' : 'bg-info-subtle')}>
        <ClipboardList className={cn('h-5 w-5', attended ? 'text-primary' : 'text-info')} />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="min-w-0 flex-1 basis-32">
            <p className="text-text-muted text-[11px] font-semibold uppercase tracking-wide">Chapter Exam</p>
            <p className="text-text-primary line-clamp-2 text-[15px] leading-snug font-semibold">{exam.chapter_name}</p>
            <div className="text-text-muted mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
              <span className="inline-flex items-center gap-1">
                <Clock className="h-3.5 w-3.5" />
                {dateLabel}, {timeLabel}
              </span>
              {exam.mentor_profile?.full_name && (
                <span className="inline-flex items-center gap-1">
                  <GraduationCap className="h-3.5 w-3.5" />
                  {exam.mentor_profile.full_name}
                </span>
              )}
            </div>
          </div>
          <div className="ml-auto flex shrink-0 items-center gap-2">
            <span className={cn('shrink-0 rounded-full border px-2 py-0.5 text-[11px] font-semibold whitespace-nowrap', badge.className)}>{badge.label}</span>
            {attended && <ChevronRight className="text-text-muted h-4 w-4" />}
          </div>
        </div>
      </div>
    </div>
  );

  if (attended) {
    return (
      <Link to={`/exams/${exam.id}`} className="block">
        <Card padding="md" interactive>
          {body}
        </Card>
      </Link>
    );
  }

  return (
    <Card padding="md">
      {body}
      {examJoinAhead(exam, now) && (
        <p className="text-text-muted mt-3 text-xs">Join opens at {formatTime(exam.start_opens_at, zone)}.</p>
      )}
      {examJoinable(exam, now) && (
        <div className="mt-4">
          {!meetLink && <p className="text-text-muted mb-2 text-xs italic">{examMeetMissing(exam)}</p>}
          <Button
            variant="primary"
            size="md"
            fullWidth
            icon={<Video className="h-4 w-4" />}
            disabled={!meetLink}
            onClick={() => meetLink && window.open(meetLink, '_blank')}
          >
            {meetLink ? 'Join Exam' : 'Meet link not available'}
          </Button>
        </div>
      )}
      {status === 'cancelled' && exam.recording_link && (
        <a
          href={exam.recording_link}
          target="_blank"
          rel="noopener noreferrer"
          className="text-primary-hover mt-3 inline-flex items-center gap-1.5 text-xs font-semibold"
        >
          <Play className="h-3.5 w-3.5" />
          Recording
        </a>
      )}
    </Card>
  );
}
