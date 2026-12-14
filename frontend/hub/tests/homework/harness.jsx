// Mounts the Hub's homework grade sheet and /homework page, and the Learn
// views that show a homework score (homework detail, Library -> Homework,
// Scorecard recent scores), with only the API stood in for (api-stub.js);
// re-exports the helpers the tests check directly.
import { act, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import HomeworkPage from '@/pages/HomeworkPage';
import { HomeworkGradeSheet } from '@/components/homework/homework-grade-sheet';
import { StudentContext } from '../../../learn/src/components/student/student-context';
import LearnHomeworkDetailPage from '../../../learn/src/pages/HomeworkDetailPage';
import { LibraryTabs } from '../../../learn/src/components/library/library-tabs';
import { RecentScores } from '../../../learn/src/components/scorecard/recent-scores';

const STUDENT = { timezone: 'Asia/Kolkata', reloadStats() {} };

function SheetHost({ homeworkId, canScore, onSaved }) {
  const [open, setOpen] = useState(true);
  return <HomeworkGradeSheet homeworkId={homeworkId} open={open} onOpenChange={setOpen} onSaved={onSaved} canScore={canScore} />;
}

function learn(children, path = '/') {
  return (
    <StudentContext.Provider value={STUDENT}>
      <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>
    </StudentContext.Provider>
  );
}

export async function mount(kind, props = {}) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  let tree;
  if (kind === 'sheet') {
    tree = <SheetHost {...props} />;
  } else if (kind === 'page') {
    tree = (
      <MemoryRouter initialEntries={['/homework']}>
        <HomeworkPage user={props.user} />
      </MemoryRouter>
    );
  } else if (kind === 'learn-detail') {
    tree = learn(
      <Routes>
        <Route path="/homework/:id" element={<LearnHomeworkDetailPage />} />
      </Routes>,
      `/homework/${props.id}`
    );
  } else if (kind === 'learn-library') {
    tree = learn(<LibraryTabs sessions={props.sessions} />);
  } else if (kind === 'learn-scores') {
    tree = learn(<RecentScores entries={props.entries} range="month" totalCount={props.entries.length} />);
  } else {
    throw new Error(`unknown kind ${kind}`);
  }
  await act(async () => root.render(tree));
  return async () => {
    await act(async () => root.unmount());
    container.remove();
  };
}
export { act };
export { HOMEWORK_MAX_SCORE, homeworkScoreProblem } from '@/lib/homework-status';
export { actionLabel, describeActivity } from '@/lib/activity-format';
