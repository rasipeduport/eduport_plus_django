// Mounts the Hub's Sessions page and its outcome dialogs, a student profile's
// Sessions tab, and Learn's sessions list, with only the API stood in for (api-stub.js); re-exports the
// lifecycle helpers the Hub and Learn derive a class's state with.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import * as slots from '@/lib/future-slots';
import { SlotEditorHost } from './slot-editor-host';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import SessionsPage from '@/pages/SessionsPage';
import ExamsPage from '@/pages/ExamsPage';
import { SessionsTab } from '@/components/students/profile/sessions-tab';
import { SessionsList } from '../../../learn/src/components/sessions/sessions-list';
import { StudentContext } from '../../../learn/src/components/student/student-context';

export async function mount(kind, props = {}) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  let tree;
  if (kind === 'sessions') {
    const router = createMemoryRouter([{ path: '/sessions', element: <SessionsPage user={props.user} /> }], {
      initialEntries: [props.path || '/sessions'],
    });
    tree = <RouterProvider router={router} />;
  } else if (kind === 'profile-sessions') {
    // Its arrows lead to the Sessions page, mounted beside it so a click can be followed there.
    const router = createMemoryRouter(
      [
        { path: '/students/:id', element: <SessionsTab sessions={props.sessions} studentId="stu-1" user={props.user} onOpenHomework={() => {}} /> },
        { path: '/sessions', element: <SessionsPage user={props.user} /> },
      ],
      { initialEntries: ['/students/stu-1'] }
    );
    tree = <RouterProvider router={router} />;
  } else if (kind === 'student-pages') {
    // The Sessions and Exams list pages filtered on a student, and a stand-in for the profile, so the Sessions |
    // Exams switcher and the back link can be followed; `props.onRouter` gets the router to read where it went.
    const router = createMemoryRouter(
      [
        { path: '/sessions', element: <SessionsPage user={props.user} /> },
        { path: '/exams', element: <ExamsPage user={props.user} /> },
        { path: '/students/:id', element: <p data-testid="profile-stand-in">Student profile</p> },
      ],
      { initialEntries: [props.path] }
    );
    props.onRouter?.(router);
    tree = <RouterProvider router={router} />;
  } else if (kind === 'learn-sessions') {
    tree = (
      <StudentContext.Provider value={{ timezone: 'Asia/Kolkata' }}>
        <SessionsList sessions={props.sessions} />
      </StudentContext.Provider>
    );
  } else if (kind === 'slot-editor') {
    tree = <SlotEditorHost initial={props.slot} />;
  } else {
    throw new Error(`unknown kind ${kind}`);
  }
  await act(async () => root.render(tree));
  return async () => { await act(async () => root.unmount()); container.remove(); };
}
export { act, slots };
export * as hub from '@/lib/session-lifecycle';
export * as learn from '../../../learn/src/lib/session-state';
