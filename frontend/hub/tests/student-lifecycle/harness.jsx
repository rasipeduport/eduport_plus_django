import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter, Routes, Route, useLocation } from 'react-router-dom';

import { StudentsTable } from '@/components/students/students-table';
import StudentsPage from '@/pages/StudentsPage';
import { ProfileHeader } from '@/components/students/profile/profile-header';
import { OverviewTab } from '@/components/students/profile/overview-tab';
import { NotesTab } from '@/components/students/profile/notes-tab';
import { LeadNotes } from '@/components/notes/lead-notes';
import { KpiCards } from '@/components/dashboard/kpi-cards';
import { InvitationsTable } from '@/components/invitations/invitations-table';
import InvitationsPage from '@/pages/InvitationsPage';
import AuthProvider from '../../../learn/src/context/AuthProvider';
import StudentProvider from '../../../learn/src/context/StudentProvider';
import AccessEndedPage from '../../../learn/src/pages/AccessEndedPage';
import LoginPage from '../../../learn/src/pages/LoginPage';
import ChangePasswordPage from '../../../learn/src/pages/ChangePasswordPage';

// Where the router is now, for the tests to read (?status=, a redirect).
function LocationProbe() {
  const location = useLocation();
  globalThis.__lifecycleLocation = `${location.pathname}${location.search}`;
  return null;
}

// Learn's routes as App.jsx wires them, with stand-ins for the content pages.
function Learn() {
  return (
    <Routes>
      <Route path="/change-password" element={<p>Password change required</p>} />
      <Route
        path="/*"
        element={
          <AuthProvider>
            {({ user, students, studentProfile, stats, accessEnded, reloadStats, switchStudent, recheck, logout }) => (
              <StudentProvider user={user} students={students} studentProfile={studentProfile} stats={stats}
                accessEnded={accessEnded} reloadStats={reloadStats} switchStudent={switchStudent} recheck={recheck} logout={logout}>
                <Routes>
                  <Route path="/dashboard" element={<p>Learning content for {students.map((s) => s.full_name).join(', ')}</p>} />
                  <Route path="/select-profile" element={<p>Pick a student</p>} />
                  <Route path="/access-ended" element={<AccessEndedPage />} />
                </Routes>
              </StudentProvider>
            )}
          </AuthProvider>
        }
      />
    </Routes>
  );
}

export async function mount(kind, props = {}) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  const { path = '/', ...rest } = props;
  const content =
    kind === 'students' ? <StudentsTable {...rest} />
      : kind === 'students-page' ? <StudentsPage {...rest} />
      : kind === 'header' ? <ProfileHeader {...rest} />
      : kind === 'notes' ? <NotesTab {...rest} />
      : kind === 'lead-notes' ? <LeadNotes {...rest} />
      : kind === 'overview' ? <OverviewTab stats={{}} highlights={{}} onOpenTab={() => {}} {...rest} />
      : kind === 'kpi' ? <KpiCards {...rest} />
      : kind === 'invitations' ? <InvitationsTable {...rest} />
      : kind === 'invitations-page' ? <InvitationsPage {...rest} />
      : kind === 'learn-login' ? <LoginPage />
      : kind === 'learn-change' ? <ChangePasswordPage />
      : <Learn />;
  await act(async () => root.render(<MemoryRouter initialEntries={[path]}><LocationProbe />{content}</MemoryRouter>));
  return async () => {
    await act(async () => root.unmount());
    container.remove();
  };
}

export { act };
export { describeActivity } from '@/lib/activity-format';
// Learn's real API client (the '.js' path is not swapped for the stub), for its redirects.
export { default as learnApi } from '../../../learn/src/lib/api.js';
