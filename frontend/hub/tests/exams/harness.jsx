// Mounts the Hub's Exams page (chapter exams with their lifecycle actions, and
// the additional exams beside them) and a student profile's Exams tab, with
// only the API stood in for (api-stub.js); re-exports the exam-status helpers
// the Hub derives an exam's state and actions with.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import ExamsPage from '@/pages/ExamsPage';
import { ExamsTab } from '@/components/students/profile/exams-tab';

export async function mount(kind, props = {}) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  let tree;
  if (kind === 'exams') {
    const router = createMemoryRouter([{ path: '/exams', element: <ExamsPage user={props.user} /> }], {
      initialEntries: [props.path || '/exams'],
    });
    tree = <RouterProvider router={router} />;
  } else if (kind === 'profile-exams') {
    const router = createMemoryRouter(
      [
        {
          path: '/students/:id',
          element: (
            <ExamsTab
              exams={props.exams}
              additionalExams={props.additionalExams || []}
              stats={props.stats || null}
              studentId="stu-1"
              onOpenAdditional={() => {}}
            />
          ),
        },
      ],
      { initialEntries: ['/students/stu-1'] }
    );
    tree = <RouterProvider router={router} />;
  } else {
    throw new Error(`unknown kind ${kind}`);
  }
  await act(async () => root.render(tree));
  return async () => { await act(async () => root.unmount()); container.remove(); };
}
export { act };
export { examAction, examState, examStatusLabel } from '@/lib/exam-status';
