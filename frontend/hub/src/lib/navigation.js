import {
  BadgePercent,
  BookMarked,
  BookOpen,
  CalendarCheck,
  CalendarCheck2,
  CalendarClock,
  ChartColumn,
  ClipboardCheck,
  ClipboardList,
  ClockPlus,
  GraduationCap,
  History,
  Inbox,
  LayoutDashboard,
  LayoutGrid,
  Mail,
  PhoneCall,
  ReceiptIndianRupee,
  ReceiptText,
  School,
  Users,
  UsersRound,
  Wallet,
} from 'lucide-react';

import { canOpenPage, isAdmin, isBde, isFinance, isTutor } from '@/lib/access';

// What the sidebar offers, workspace by workspace. Each workspace names itself
// under the logo and lists its sections: an optional `label`, and items of
// `title`, `url` and `icon`, plus `badge` (a note such as "Coming Soon"),
// `counter` (a live count shown beside it while above zero: `key`, which count
// the sidebar supplies, and `label`, what it counts, read out with it; a
// child item may carry one too) and
// `nested` (the item stays highlighted on the pages under its address, such as
// one enquiry under My Enquiries) and `alsoOn` (other pages it stays
// highlighted on, such as Global Pricing, opened from Syllabus & Plans and
// with no item of its own). An item may instead hold `children` (items
// of `title` and `url`), shown as a submenu that opens and closes under it,
// such as Bookings' Demo and Diagnostic. A `collapsible` workspace lets each
// labelled section fold away under its heading. The sidebar shows exactly the
// items whose pages the route guards open for the account (lib/access
// canOpenPage), an item with children while any child opens, and no section
// none of whose items open.

export const COMING_SOON = 'Coming Soon';
// The BDE's follow-ups due today (hooks/use-follow-ups-due-today), beside Follow-ups.
export const FOLLOW_UPS_DUE_TODAY = 'follow-ups-due-today';
// What still waits for an assignment (hooks/use-pending-assignment-counts), in
// the Admin Hub: the Demo and the Diagnostic bookings that need a tutor, beside
// Bookings' Demo and Diagnostic, and the students missing a mentor or a tutor,
// beside Enrolled Students.
export const DEMO_NEEDS_TUTOR = 'demo-needs-tutor';
export const DIAGNOSTIC_NEEDS_TUTOR = 'diagnostic-needs-tutor';
export const STUDENTS_PENDING_ASSIGNMENT = 'students-pending-assignment';
const NEEDS_TUTOR_LABEL = 'need a tutor';

// The BDE workspace: their own enquiries, the Demo and Diagnostic bookings
// made for them and what to follow up, then what is still being built and the
// BDE's activity.
const BDE_WORKSPACE = {
  name: 'BDE Hub',
  sections: [
    {
      items: [
        { title: 'Dashboard', url: '/dashboard', icon: LayoutDashboard },
        { title: 'My Enquiries', url: '/enquiries', icon: Inbox, nested: true },
        { title: 'Demo Bookings', url: '/demo-bookings', icon: CalendarCheck },
        { title: 'Diagnostic Bookings', url: '/diagnostic-bookings', icon: ClipboardCheck },
        {
          title: 'Follow-ups',
          url: '/follow-ups',
          icon: PhoneCall,
          counter: { key: FOLLOW_UPS_DUE_TODAY, label: 'due today' },
        },
      ],
    },
    {
      items: [
        { title: 'My Sales', url: '/sales', icon: ReceiptIndianRupee, badge: COMING_SOON },
        { title: 'Plans & Pricing', url: '/plans', icon: BadgePercent, nested: true },
        { title: 'My Quotes', url: '/quotes', icon: ReceiptText, nested: true },
        { title: 'Activity', url: '/activity', icon: History },
      ],
    },
  ],
};

// Everyone else's Hub, as it has been: the modules, then the Demo and
// Diagnostic bookings parents make -- each booking and its tutor, and the
// slots they are booked into -- for whoever may manage them.
const STAFF_WORKSPACE = {
  name: 'Hub',
  sections: [
    {
      items: [
        { title: 'Dashboard', url: '/dashboard', icon: LayoutDashboard },
        // Every lead, for administrators.
        { title: 'Leads', url: '/leads', icon: Users },
        { title: 'Students', url: '/students', icon: GraduationCap },
        { title: 'Sessions', url: '/sessions', icon: CalendarCheck },
        { title: 'Exams', url: '/exams', icon: ClipboardList },
        { title: 'Homework', url: '/homework', icon: BookOpen },
        // What is still owed for additional hours: a mentor's own students'.
        { title: 'Additional Hours', url: '/additional-hours', icon: ClockPlus },
        // The single staff-management entry, for managers and holders of view_team.
        { title: 'Team', url: '/team', icon: UsersRound },
        { title: 'Invitations', url: '/invitations', icon: Mail },
        { title: 'Activity', url: '/activity', icon: History },
      ],
    },
    {
      label: 'Demo & Diagnostic',
      items: [
        { title: 'Bookings', url: '/bookings', icon: CalendarCheck2 },
        { title: 'Booking slots', url: '/booking-slots', icon: CalendarClock },
      ],
    },
  ],
};

// The Admin Hub: its common Dashboard (still to come) on top, then the
// admissions pipeline (its dashboard, every lead, the Demo and Diagnostic
// bookings and their slots), Sales & Finance (the Sales Dashboard, the
// syllabuses and plans on offer, every quote, and Tutor Earnings -- every
// tutor's, each one's on its own page), the academic modules with their dashboard, the staff and
// invitations, and the activity log. Sales Module and Sales Punching keep
// their pages (lib/access, App.jsx) but have no item here.
const ADMIN_WORKSPACE = {
  name: 'Admin Hub',
  collapsible: true,
  sections: [
    {
      items: [{ title: 'Dashboard', url: '/dashboard', icon: LayoutDashboard }],
    },
    {
      label: 'Admissions',
      items: [
        { title: 'Admissions Dashboard', url: '/admissions', icon: LayoutGrid },
        { title: 'Leads', url: '/leads', icon: Users, nested: true },
        {
          title: 'Bookings',
          icon: CalendarCheck2,
          // Each stays highlighted on its bookings' own pages (/bookings/<type>/<id>).
          children: [
            {
              title: 'Demo',
              url: '/bookings/demo',
              nested: true,
              counter: { key: DEMO_NEEDS_TUTOR, label: NEEDS_TUTOR_LABEL },
            },
            {
              title: 'Diagnostic',
              url: '/bookings/diagnostic',
              nested: true,
              counter: { key: DIAGNOSTIC_NEEDS_TUTOR, label: NEEDS_TUTOR_LABEL },
            },
          ],
        },
        { title: 'Booking Slots', url: '/booking-slots', icon: CalendarClock },
      ],
    },
    {
      label: 'Sales & Finance',
      items: [
        { title: 'Sales Dashboard', url: '/sales-dashboard', icon: ChartColumn },
        { title: 'Syllabus & Plans', url: '/sales-syllabus', icon: BookMarked, nested: true, alsoOn: ['/sales-pricing'] },
        { title: 'Quotes', url: '/quotes', icon: ReceiptText, nested: true },
        { title: 'Tutor Earnings', url: '/tutor-earnings', icon: Wallet, nested: true },
        { title: 'Additional Hours', url: '/additional-hours', icon: ClockPlus },
      ],
    },
    {
      label: 'Academics & Learning',
      items: [
        { title: 'Academics Dashboard', url: '/academics-dashboard', icon: School },
        {
          title: 'Enrolled Students',
          url: '/students',
          icon: GraduationCap,
          nested: true,
          counter: { key: STUDENTS_PENDING_ASSIGNMENT, label: 'missing a mentor or tutor' },
        },
        { title: 'Sessions', url: '/sessions', icon: CalendarCheck },
        { title: 'Exams', url: '/exams', icon: ClipboardList },
        { title: 'Homework', url: '/homework', icon: BookOpen },
      ],
    },
    {
      label: 'Organization',
      items: [
        { title: 'Team', url: '/team', icon: UsersRound, nested: true },
        { title: 'Invitations', url: '/invitations', icon: Mail },
      ],
    },
    {
      label: 'Monitoring',
      items: [{ title: 'Activity Log', url: '/activity', icon: History }],
    },
  ],
};

// The Tutor Hub: its Main Dashboard on top, then the admissions work (its
// dashboard and the Demo and Diagnostic bookings they are assigned to teach),
// their regular teaching with its dashboard (Academics & Learning), their own
// earnings (My Earnings), and their own activity.
const TUTOR_WORKSPACE = {
  name: 'Tutor Hub',
  collapsible: true,
  sections: [
    {
      items: [{ title: 'Main Dashboard', url: '/dashboard', icon: LayoutDashboard }],
    },
    {
      label: 'Admissions',
      items: [
        { title: 'Admissions Dashboard', url: '/admissions-dashboard', icon: LayoutGrid },
        {
          title: 'Bookings',
          icon: CalendarCheck2,
          // Each stays highlighted on its bookings' own pages (/my-bookings/<type>/<id>, and its report).
          children: [
            { title: 'Demo', url: '/my-bookings/demo', nested: true },
            { title: 'Diagnostic', url: '/my-bookings/diagnostic', nested: true },
          ],
        },
      ],
    },
    {
      label: 'Academics & Learning',
      items: [
        { title: 'Academics Dashboard', url: '/academics-dashboard', icon: School },
        { title: 'My Students', url: '/students', icon: GraduationCap, nested: true },
        { title: 'Sessions', url: '/sessions', icon: CalendarCheck },
        { title: 'Homework', url: '/homework', icon: BookOpen },
        // Shown only to a tutor granted an exam permission: the TUTOR role holds none.
        { title: 'Exams', url: '/exams', icon: ClipboardList },
      ],
    },
    {
      label: 'Earnings',
      items: [{ title: 'My Earnings', url: '/my-earnings', icon: Wallet }],
    },
    {
      label: 'Monitoring',
      items: [{ title: 'Activity', url: '/activity', icon: History }],
    },
  ],
};

// Finance's Hub: what waits to be paid at a glance, and every tutor's earnings and payments.
const FINANCE_WORKSPACE = {
  name: 'Finance Hub',
  sections: [
    {
      items: [
        { title: 'Dashboard', url: '/dashboard', icon: LayoutDashboard },
        { title: 'Tutor Earnings', url: '/tutor-earnings', icon: Wallet, nested: true },
      ],
    },
  ],
};

function workspaceOf(user) {
  if (isBde(user)) return BDE_WORKSPACE;
  if (isFinance(user)) return FINANCE_WORKSPACE;
  if (isTutor(user)) return TUTOR_WORKSPACE;
  return isAdmin(user) ? ADMIN_WORKSPACE : STAFF_WORKSPACE;
}

/** `item` holding only what `user` may open, or null when that is nothing. */
function openable(user, item) {
  if (!item.children) return canOpenPage(user, item.url) ? item : null;
  const children = item.children.filter((child) => canOpenPage(user, child.url));
  return children.length > 0 ? { ...item, children } : null;
}

/** `{ name, collapsible, sections }`: the workspace `user` works in, holding only the items they may open. */
export function workspaceFor(user) {
  const workspace = workspaceOf(user);
  const sections = workspace.sections
    .map((section) => ({ ...section, items: section.items.map((item) => openable(user, item)).filter(Boolean) }))
    .filter((section) => section.items.length > 0);
  return { name: workspace.name, collapsible: Boolean(workspace.collapsible), sections };
}

/** The `key` of every counter `workspace` (as workspaceFor gives it) shows, its child items' included. */
export function counterKeys(workspace) {
  return workspace.sections
    .flatMap((section) => section.items.flatMap((item) => [item, ...(item.children ?? [])]))
    .map((item) => item.counter?.key)
    .filter(Boolean);
}

/**
 * Whether `item` is the page at `pathname` -- or, for a `nested` item, a page
 * under it, or one of its `alsoOn` pages; for an item with children, whether
 * one of them is. A page opened from another page (`fromPath`, the way back a
 * link passed: an enquiry opened from Demo Bookings, say, or a tutor's report
 * opened from its booking) keeps the item of that page current.
 */
export function isCurrentItem(item, pathname, fromPath = null) {
  if (item.children) return item.children.some((child) => isCurrentItem(child, pathname, fromPath));
  const origin = fromPath ? fromPath.split('?')[0] : null;
  const here = origin && origin !== pathname ? origin : pathname;
  return (
    here === item.url || Boolean(item.alsoOn?.includes(here)) || (Boolean(item.nested) && here.startsWith(`${item.url}/`))
  );
}
