// Mounts the Hub's Tutor Earnings pages -- the overview and one tutor's page,
// Finance's own for Finance as App.jsx routes them, the Finance dashboard, a
// tutor's My Earnings -- and where Team takes a tutor's
// bank details, with only the API stood in for (api-stub.js); re-exports the
// helpers they format, gate and navigate with.
import { act } from 'react';
import { createRoot } from 'react-dom/client';
import { RouterProvider, createMemoryRouter } from 'react-router-dom';
import TutorEarningsPage from '@/pages/TutorEarningsPage';
import TutorEarningsDetailPage from '@/pages/TutorEarningsDetailPage';
import MyEarningsPage from '@/pages/MyEarningsPage';
import FinanceDashboardPage from '@/pages/FinanceDashboardPage';
import FinanceTutorEarningsPage from '@/pages/FinanceTutorEarningsPage';
import FinanceTutorPage from '@/pages/FinanceTutorPage';
import TeamMemberPage from '@/pages/TeamMemberPage';
import { isFinance } from '@/lib/access';
import { CreateMemberDialog } from '@/components/team/create-member-dialog';

export async function mount(kind, props = {}) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  const Overview = isFinance(props.user) ? FinanceTutorEarningsPage : TutorEarningsPage;
  const Detail = isFinance(props.user) ? FinanceTutorPage : TutorEarningsDetailPage;
  const routes = {
    overview: [{ path: '/tutor-earnings', element: <Overview user={props.user} /> }, '/tutor-earnings'],
    detail: [{ path: '/tutor-earnings/:tutorId', element: <Detail user={props.user} /> }, `/tutor-earnings/${props.tutorId}`],
    mine: [{ path: '/my-earnings', element: <MyEarningsPage /> }, '/my-earnings'],
    finance: [{ path: '/dashboard', element: <FinanceDashboardPage user={props.user} /> }, '/dashboard'],
    member: [{ path: '/team/:memberId', element: <TeamMemberPage user={props.user} /> }, `/team/${props.memberId}`],
    create: [{ path: '/team', element: <CreateMemberDialog open onOpenChange={() => {}} onCreated={props.onCreated} /> }, '/team'],
  };
  const [route, path] = routes[kind];
  const router = createMemoryRouter([route], { initialEntries: [props.path || path] });
  await act(async () => root.render(<RouterProvider router={router} />));
  return async () => { await act(async () => root.unmount()); container.remove(); };
}
export { act };
export * as earnings from '@/lib/earnings';
export * as access from '@/lib/access';
export * as navigation from '@/lib/navigation';
export * as payments from '@/lib/tutor-payments';
export * as activity from '@/lib/activity-format';
export { TEAM_ROLES } from '@/lib/team';
export { usesRefreshedDesign } from '@/lib/design';
