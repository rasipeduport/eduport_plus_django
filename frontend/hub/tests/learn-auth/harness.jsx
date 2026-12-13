import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { MemoryRouter, Routes, Route, useParams } from 'react-router-dom';
import LoginPage from '../../../learn/src/pages/LoginPage';
import ChangePasswordPage from '../../../learn/src/pages/ChangePasswordPage';
import AuthProvider from '../../../learn/src/context/AuthProvider';
import { InvitationsTable } from '@/components/invitations/invitations-table';
import InvitationsPage from '@/pages/InvitationsPage';
import { StudentsTable } from '@/components/students/students-table';

// Stands in for the student profile page (App.jsx /students/:studentId).
function StudentProfileProbe() {
  return <p>Student profile {useParams().studentId}</p>;
}

// `url` is where the router starts: its query holds a list's search, filters and page.
export async function mount(kind, props = {}, url = '/dashboard') {
  const container = document.createElement('div'); document.body.appendChild(container);
  const root = createRoot(container);
  const content = kind === 'login' ? <LoginPage /> : kind === 'change' ? <ChangePasswordPage /> : kind === 'invitations' ? <InvitationsTable {...props} />
    : kind === 'invitations-routed' ? <Routes>
      <Route path="/invitations" element={<InvitationsTable {...props} />} />
      <Route path="/students/:studentId" element={<StudentProfileProbe />} />
    </Routes>
    : kind === 'invitations-page' ? <InvitationsPage {...props} /> : kind === 'students' ? <StudentsTable {...props} /> : <Routes>
    <Route path="/dashboard" element={<AuthProvider>{() => <p>Learning content</p>}</AuthProvider>} />
    <Route path="/change-password" element={<p>Password change required</p>} />
  </Routes>;
  await act(async () => root.render(<MemoryRouter initialEntries={[url]}>{content}</MemoryRouter>));
  return async () => { await act(async () => root.unmount()); container.remove(); };
}
export { act };
export { actionLabel, describeActivity } from '@/lib/activity-format';
